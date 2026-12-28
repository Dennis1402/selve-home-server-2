"""Test unloading, cancelled commands and writes, and what is left behind."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
from time import monotonic
from typing import Any
from unittest.mock import patch

import pytest

from custom_components.selve_home_server import push
from custom_components.selve_home_server.const import DOMAIN, MAX_TRAVEL_TIME
from custom_components.selve_home_server.diagnostics import (
    async_get_config_entry_diagnostics,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import CoreState, HomeAssistant
from tests.gateway import PASSWORD, Gateway

from .common import Find, Setup, call, refresh

COVER = "custom_components.selve_home_server.cover"
IVEO = "iv_01"
RIGHT = "cm_0000006e"


def travel(key: str = IVEO) -> dict[str, Any]:
    """Return travel times of an open cover that is slow enough for every test."""
    return {key: {"opening": 20.0, "closing": 20.0, "position": 100}}


def names(gateway: Gateway) -> list[str]:
    """Return the commands without their details."""
    return [command for _, command, _ in gateway.commands]


async def write_all(hass: HomeAssistant) -> None:
    """Let every storage write what is still waiting."""
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()


async def test_unloading_stops_a_timed_movement(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    hass_storage: dict[str, Any],
) -> None:
    """Nobody would stop the motor at its target, so it would go on to its end."""
    entry = await setup(travel())
    coordinator = entry.runtime_data
    cover = entity_id("cover", IVEO)
    await call(hass, "cover.set_cover_position", cover, position=40)
    motor = coordinator.motors[IVEO]
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert gateway.commands == [("04", "moveDown", None), ("04", "stop", None)]
    assert coordinator.estimator(IVEO).position(monotonic()) is None
    assert coordinator._planned_stops == {}
    assert motor._cancel_timed_stop is None
    assert motor._cancel_tick is None
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"][IVEO]
    assert stored["position"] is None


@pytest.mark.parametrize(
    ("service", "commands", "position"),
    [(None, [], 100), ("cover.close_cover", ["moveDown"], 0)],
)
async def test_unloading_stops_nothing_else(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    service: str | None,
    commands: list[str],
    position: int,
) -> None:
    """Neither a motor that stands still, nor one that stops at its end by itself."""
    entry = await setup(travel())
    coordinator = entry.runtime_data
    if service is not None:
        await call(hass, service, entity_id("cover", IVEO))
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert names(gateway) == commands
    assert coordinator.estimator(IVEO).position(monotonic()) == position


@pytest.mark.parametrize("mode", ["http_500", "drop", "slow"])
async def test_unloading_although_the_stop_fails(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    caplog: pytest.LogCaptureFixture,
    mode: str,
) -> None:
    """The position is unknown, and the unloading does not wait for long."""
    entry = await setup(travel())
    coordinator = entry.runtime_data
    cover = entity_id("cover", IVEO)
    await call(hass, "cover.set_cover_position", cover, position=40)
    if mode == "slow":
        gateway.delay = 1.5
    else:
        gateway.mode = mode
    started = monotonic()
    with patch(f"{COVER}.UNLOAD_STOP_TIMEOUT", 0.2):
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert monotonic() - started < 1
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert coordinator.estimator(IVEO).position(monotonic()) is None
    assert f"{cover} was not stopped before it was removed" in caplog.text
    assert "Traceback" not in caplog.text


async def test_cancelled_command_does_not_replace_a_planned_stop(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """Otherwise, the stop would be dropped, and the motor would go on to its end."""
    coordinator = (await setup(travel())).runtime_data
    device = coordinator.data.devices[IVEO]
    await coordinator.async_send_command(device, "moveDown")
    sent = coordinator._latest_sent[IVEO]
    plan_id = coordinator.async_plan_stop(IVEO, 60)
    gateway.answer_delay = 0.5
    move = hass.async_create_task(coordinator.async_send_command(device, "moveUp"))
    for _ in range(100):
        await asyncio.sleep(0.01)
        if len(gateway.commands) == 2:
            break
    before = coordinator.last_movement(IVEO)
    move.cancel()
    with pytest.raises(asyncio.CancelledError):
        await move
    gateway.answer_delay = 0
    assert coordinator._latest_sent[IVEO] == sent
    # A button that saves a position still has to know that the motor may have moved
    assert coordinator.last_movement(IVEO) == before > sent
    assert not coordinator.has_open_movement(IVEO)

    await coordinator.async_send_command(device, "stop", plan_id=plan_id)
    coordinator.async_forget_stop(IVEO, plan_id)
    assert names(gateway) == ["moveDown", "moveUp", "stop"]


type Write = Callable[[Any], Awaitable[None]]


def hold_up(write: Write) -> tuple[Write, asyncio.Event, asyncio.Event]:
    """Return a slow write, and events for its start and for its end."""
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(data: Any) -> None:
        started.set()
        await release.wait()
        await write(data)

    return slow, started, release


async def test_cancelled_caller_does_not_bring_back_old_values(
    hass: HomeAssistant, setup: Setup, hass_storage: dict[str, Any]
) -> None:
    """The write goes on, so the file and the values in memory are the same."""
    entry = await setup({IVEO: {**travel()[IVEO], "saved_position_1": 40}})
    coordinator = entry.runtime_data
    slow, started, release = hold_up(coordinator._store.async_save)
    with patch.object(coordinator._store, "async_save", slow):
        save = hass.async_create_task(coordinator.async_save_position(IVEO, 1, 70))
        await started.wait()
        save.cancel()
        with pytest.raises(asyncio.CancelledError):
            await save
        release.set()
        await hass.async_block_till_done()
    assert coordinator.saved_position(IVEO, 1) == 70
    await write_all(hass)
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"][IVEO]
    assert stored["saved_position_1"] == 70


@pytest.mark.parametrize("is_cancelled", [False, True])
async def test_closing_waits_for_a_write(
    hass: HomeAssistant,
    setup: Setup,
    hass_storage: dict[str, Any],
    is_cancelled: bool,
) -> None:
    """An older write cannot end after the last one, even if nobody waits for it."""
    entry = await setup(travel())
    coordinator = entry.runtime_data
    slow, started, release = hold_up(coordinator._store.async_save)
    with patch.object(coordinator._store, "async_save", slow):
        save = hass.async_create_task(coordinator.async_save_position(IVEO, 1, 70))
        await started.wait()
        coordinator.async_store_travel(IVEO, position=10)
        if is_cancelled:
            save.cancel()
        closing = hass.async_create_task(coordinator.async_close_storage())
        await asyncio.sleep(0.05)
        assert not closing.done()
        release.set()
        await closing
        await asyncio.gather(save, return_exceptions=True)
    coordinator.async_store_travel(IVEO, position=20)
    await coordinator.async_save_now()
    await coordinator.async_close_storage()
    await write_all(hass)
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"][IVEO]
    assert (stored["saved_position_1"], stored["position"]) == (70, 10)


async def test_vanished_device_leaves_only_its_travel_times(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Otherwise, the notes would grow as long as Home Assistant runs."""
    entry = await setup(travel(RIGHT))
    coordinator = entry.runtime_data
    await call(hass, "cover.close_cover", entity_id("cover", RIGHT))
    assert coordinator._open_movements == {}
    coordinator._delay_details(RIGHT)
    coordinator._delay_details(RIGHT)
    coordinator._position_gaps[RIGHT] = monotonic()
    coordinator._group_names[RIGHT] = "old"
    notes = {
        name: getattr(coordinator, name)
        for name in (
            *("_details", "_attempts", "_next_attempts", "_group_names"),
            *("_latest_commands", "_latest_movements", "_latest_replacing"),
            *("_latest_sent", "_latest_attempts", "_position_gaps"),
        )
    }
    assert [name for name, note in notes.items() if RIGHT not in note] == []

    missing = gateway.devices.pop("03")
    device = coordinator.data.devices[RIGHT]
    with coordinator._open_movement(device, "moveUp"):
        await refresh(hass, entry)
        # The command still needs them
        assert RIGHT in coordinator._latest_movements
    await refresh(hass, entry)
    assert [name for name, note in notes.items() if RIGHT in note] == []
    assert coordinator._open_movements == {}
    assert coordinator.failed_details == 0
    assert coordinator.travel_times(RIGHT).configured
    # The others are still known
    assert "cm_0000006d" in coordinator._details

    gateway.devices["03"] = missing
    await refresh(hass, entry)
    assert coordinator.data.devices[RIGHT].name == "Schlafzimmer rechts"


async def test_learning_run_is_no_longer_than_allowed(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """The storage would drop a longer time at the next start."""
    entry = await setup(travel())
    coordinator = entry.runtime_data
    await call(hass, "button.press", entity_id("button", f"{IVEO}_learn_start"))
    coordinator.motors[IVEO]._learning_started -= MAX_TRAVEL_TIME + 5
    await call(hass, "button.press", entity_id("button", f"{IVEO}_learn_finish"))
    assert coordinator.travel_times(IVEO).closing == MAX_TRAVEL_TIME
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.runtime_data.travel_times(IVEO).closing == MAX_TRAVEL_TIME


async def test_diagnostics_hide_unknown_device_fields(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """Nobody knows what a new firmware adds, also inside of the known fields."""
    gateway.devices["01"]["owner"] = "secret-1"
    gateway.devices["01"]["states"]["location"] = "secret-2"
    gateway.devices["01"]["states"]["flags"] = {"nested": "secret-3"}
    gateway.devices["02"]["cid"] = ["secret-4"]
    gateway.devices["event"]["states"] = ["secret-5"]
    entry = await setup()
    entry.runtime_data.raw_states.append("secret-6")
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert "secret-" not in str(result)
    raw = {item["sid"]: item for item in result["raw_states"] if "sid" in item}
    # The name of a field is still a hint
    assert raw["01"]["owner"] == "**REDACTED**"
    assert raw["01"]["states"]["position"] == "0"
    assert raw["05"]["states"]["illumination"] == "816.00"
    assert raw["04"]["state"] == "open"
    assert raw["04"]["config"] == "103,202"


async def test_diagnostics_without_a_setup(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """This is when people need the file most."""
    gateway.mode = "http_500"
    entry = await setup(options={"iveo_switches": ["iv_ab"]})
    assert entry.state is ConfigEntryState.SETUP_RETRY
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["state"] == "setup_retry"
    assert result["gateway"] == {}
    assert result["raw_states"] == []
    assert result["options"]["iveo_switches"] == ["iv_address1"]
    for secret in (PASSWORD, gateway.host):
        assert secret not in str(result)


async def test_diagnostics_without_data(hass: HomeAssistant, setup: Setup) -> None:
    """The coordinator exists, but has not received anything yet."""
    entry = await setup()
    with patch.object(entry.runtime_data, "data", None):
        result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["gateway"] == {}
    assert result["recognized"] == {}
    assert result["coordinator"]["consecutive_failures"] == 0


async def test_errors_of_the_change_notices(
    hass: HomeAssistant, setup: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    """A port that fails is forgotten, and the other one goes on."""
    coordinator = (await setup()).runtime_data
    caplog.set_level(logging.DEBUG, push.__name__)
    protocols: list[Any] = []
    create = push._ChangeProtocol

    def remember(*args: Any) -> Any:
        protocols.append(create(*args))
        return protocols[-1]

    with patch.object(push, "_ChangeProtocol", remember):
        stop = await push.async_listen_for_changes(hass, coordinator)
    first, second = protocols
    transports = first._transports
    lost, kept = first._transport, second._transport
    assert transports == {lost, kept}

    for _ in range(3):
        first.error_received(OSError("network is down"))
    assert caplog.text.count("network is down") == 1
    assert not lost.is_closing()

    lost.abort()
    await asyncio.sleep(0)
    assert transports == {kept}
    assert not kept.is_closing()
    # Nobody binds the port again
    assert len(protocols) == 2

    stop()
    await asyncio.sleep(0)
    assert kept.is_closing()
    assert transports == set()


async def test_lost_connection_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    """A normal end is not worth a line, but an error is."""
    caplog.set_level(logging.DEBUG, push.__name__)
    refresh_later: Any = None
    protocol = push._ChangeProtocol("192.0.2.1", refresh_later, set())
    protocol.connection_lost(None)
    assert "ended" not in caplog.text
    protocol.connection_lost(OSError("gone"))
    assert "ended: gone" in caplog.text


async def shut_down(hass: HomeAssistant) -> None:
    """End Home Assistant as far as an integration notices it."""
    hass.set_state(CoreState.stopping)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    await write_all(hass)


async def test_restart_stops_a_timed_movement(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    hass_storage: dict[str, Any],
) -> None:
    """Home Assistant does not unload anything when it ends, so nobody else would."""
    entry = await setup(travel())
    cover = entity_id("cover", IVEO)
    await call(hass, "cover.set_cover_position", cover, position=40)
    await asyncio.sleep(1)
    await shut_down(hass)
    assert names(gateway) == ["moveDown", "stop"]
    # The stop was in time, so the position is still known after the restart
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"][IVEO]
    assert stored["position"] == pytest.approx(95, abs=2)


@pytest.mark.parametrize(
    ("service", "commands", "position"),
    [(None, [], 100), ("cover.close_cover", ["moveDown"], 0)],
)
async def test_restart_stops_nothing_else(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    hass_storage: dict[str, Any],
    service: str | None,
    commands: list[str],
    position: int,
) -> None:
    """A stop could move a motor that stands still to its intermediate position."""
    entry = await setup(travel())
    if service is not None:
        await call(hass, service, entity_id("cover", IVEO))
    await shut_down(hass)
    assert names(gateway) == commands
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"][IVEO]
    assert stored["position"] == position


@pytest.mark.parametrize(("mode", "position"), [("http_500", 0), ("slow", None)])
async def test_restart_although_the_stop_fails(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    mode: str,
    position: int | None,
) -> None:
    """The end of Home Assistant does not wait for long.

    Without a stop, the motor goes on to its end. If there was no answer in time, nobody
    knows if it has got the stop.
    """
    entry = await setup(travel())
    cover = entity_id("cover", IVEO)
    await call(hass, "cover.set_cover_position", cover, position=40)
    if mode == "slow":
        gateway.delay = 1.5
    else:
        gateway.mode = mode
    started = monotonic()
    with patch(f"{COVER}.SHUTDOWN_STOP_TIMEOUT", 0.2):
        await shut_down(hass)
    assert monotonic() - started < 1
    assert f"{cover} was not stopped before Home Assistant ended" in caplog.text
    assert "Traceback" not in caplog.text
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"][IVEO]
    assert stored["position"] == position
