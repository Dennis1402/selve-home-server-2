"""Test what happens to waiting writes and movements when something is removed."""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import Any
from unittest.mock import patch

import pytest

from custom_components.selve_home_server.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import entity_registry as er
from tests.gateway import Gateway

from .common import Find, Setup, call, position_of, refresh, state_of

IVEO = "iv_01"


def travel(seconds: float = 20.0) -> dict[str, Any]:
    """Return travel times of an open cover, slow enough for most tests."""
    return {IVEO: {"opening": seconds, "closing": seconds, "position": 100}}


def names(gateway: Gateway) -> list[str]:
    """Return the commands without their details."""
    return [command for _, command, _ in gateway.commands]


async def wait_for(gateway: Gateway, commands: list[str]) -> None:
    """Wait until the server has these commands. The last answer may be missing."""
    for _ in range(200):
        if names(gateway) == commands:
            return
        await asyncio.sleep(0.01)
    pytest.fail(f"{names(gateway)} instead of {commands}")


async def write_all(hass: HomeAssistant) -> None:
    """Let every storage write what is still waiting."""
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()


async def test_removal_after_a_failed_unload_leaves_no_file(
    hass: HomeAssistant, setup: Setup, hass_storage: dict[str, Any]
) -> None:
    """The coordinator is still there, and its timer would bring back the file."""
    entry = await setup(travel())
    coordinator = entry.runtime_data
    key = f"{DOMAIN}.{entry.entry_id}"
    coordinator.async_store_travel(IVEO, position=50)
    with patch.object(
        hass.config_entries, "async_unload_platforms", return_value=False
    ):
        assert not await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.FAILED_UNLOAD
    await hass.config_entries.async_remove(entry.entry_id)
    assert key not in hass_storage
    # A command can still get its answer
    coordinator.async_store_travel(IVEO, position=60)
    assert coordinator._store._delay_handle is None
    await write_all(hass)
    assert key not in hass_storage


async def test_removal_waits_for_a_write_that_has_begun(
    hass: HomeAssistant, setup: Setup, hass_storage: dict[str, Any]
) -> None:
    """Otherwise, it would end after the file was deleted, and bring it back."""
    entry = await setup(travel())
    coordinator = entry.runtime_data
    started, release = asyncio.Event(), asyncio.Event()
    write = coordinator._store._async_write_data

    async def slow(data: Any) -> None:
        started.set()
        await release.wait()
        await write(data)

    with patch.object(coordinator._store, "_async_write_data", slow):
        coordinator.async_store_travel(IVEO, position=50)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
        await started.wait()
        removal = hass.async_create_task(coordinator.async_remove_storage())
        await asyncio.sleep(0.05)
        assert not removal.done()
        release.set()
        await removal
    await write_all(hass)
    assert f"{DOMAIN}.{entry.entry_id}" not in hass_storage


async def test_closing_cancels_a_timer_with_nothing_new(
    hass: HomeAssistant, setup: Setup, hass_storage: dict[str, Any]
) -> None:
    """It would write old values over those of the next coordinator."""
    entry = await setup(travel())
    coordinator = entry.runtime_data
    coordinator.async_store_travel(IVEO, position=50)
    # As after a write that has already saved the same values
    coordinator._saved_revision = coordinator._travel_revision
    assert coordinator._store._delay_handle is not None
    await coordinator.async_close_storage()
    assert coordinator._store._delay_handle is None
    # What the next coordinator has written
    newer = {IVEO: {"position": 70}}
    hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"] = newer
    await write_all(hass)
    assert hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"] == newer


def hold_up_write(coordinator: Any) -> tuple[Any, asyncio.Event, asyncio.Event]:
    """Return a slow write to the file, and events for its start and for its end."""
    started, release = asyncio.Event(), asyncio.Event()
    write = coordinator._store._async_write_data

    async def slow(data: Any) -> None:
        started.set()
        await release.wait()
        await write(data)

    patched = patch.object(coordinator._store, "_async_write_data", slow)
    return patched, started, release


async def test_closing_twice_waits_for_the_same_write(
    hass: HomeAssistant, setup: Setup, hass_storage: dict[str, Any]
) -> None:
    """Otherwise, the next coordinator could read the file before it is written."""
    entry = await setup(travel())
    coordinator = entry.runtime_data
    patched, started, release = hold_up_write(coordinator)
    with patched:
        coordinator.async_store_travel(IVEO, position=50)
        first = hass.async_create_task(coordinator.async_close_storage())
        await started.wait()
        # Whoever wanted it first may give up, but the write goes on
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = hass.async_create_task(coordinator.async_close_storage())
        done, _ = await asyncio.wait({second}, timeout=0.05)
        assert not done
        # Too late, because the storage is already being closed
        store = hass.async_create_task(coordinator.async_store_now(IVEO, position=60))
        release.set()
        await second
        with pytest.raises(HomeAssistantError):
            await store
    coordinator.async_store_travel(IVEO, position=70)
    await coordinator.async_close_storage()
    assert coordinator._store._delay_handle is None
    await write_all(hass)
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]
    assert stored[IVEO]["position"] == 50


async def test_last_position_survives_a_reload_during_a_write(
    hass: HomeAssistant, setup: Setup
) -> None:
    """The delayed write has begun with an older position, and must not win."""
    entry = await setup(travel())
    coordinator = entry.runtime_data
    patched, started, release = hold_up_write(coordinator)
    with patched:
        coordinator.async_store_travel(IVEO, position=50)
        # As when the timer of the delayed write ends
        old = hass.async_create_task(coordinator._store._async_handle_write_data())
        await started.wait()
        coordinator.async_store_travel(IVEO, position=60)
        reload = hass.async_create_task(
            hass.config_entries.async_reload(entry.entry_id)
        )
        while not coordinator._is_storage_closed:  # noqa: ASYNC110
            await asyncio.sleep(0)
        assert not reload.done()
        release.set()
        await old
        assert await reload
    assert entry.runtime_data is not coordinator
    assert entry.runtime_data.estimator(IVEO).position(monotonic()) == 60


async def test_failed_setup_leaves_no_timer(
    hass: HomeAssistant, setup: Setup, hass_storage: dict[str, Any]
) -> None:
    """The next attempt has its own coordinator, and may have saved newer values."""
    found: list[Any] = []

    async def fail(_hass: HomeAssistant, coordinator: Any) -> Any:
        found.append(coordinator)
        coordinator.async_store_travel(IVEO, position=50)
        raise ConfigEntryNotReady

    with patch(f"custom_components.{DOMAIN}.async_listen_for_changes", fail):
        entry = await setup(travel())
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert found[0]._store._delay_handle is None
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]
    assert stored[IVEO]["position"] == 50


async def test_closing_while_home_assistant_ends(
    hass: HomeAssistant, setup: Setup, hass_storage: dict[str, Any]
) -> None:
    """Then a storage only writes at the very end, so this must not be cancelled."""
    entry = await setup(travel())
    coordinator = entry.runtime_data
    hass.set_state(CoreState.stopping)
    await coordinator.async_store_now(IVEO, saved_position_1=30)
    await coordinator.async_close_storage()
    await write_all(hass)
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"][IVEO]
    assert stored["saved_position_1"] == 30


@pytest.mark.parametrize("answer_delay", [0, 0.3])
async def test_renaming_does_not_stop_a_timed_movement(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    answer_delay: float,
) -> None:
    """The entity goes on under its new ID, even if the start has no answer yet."""
    entry = await setup(travel(2.0))
    cover = entity_id("cover", IVEO)
    gateway.answer_delay = answer_delay
    move = hass.async_create_task(
        call(hass, "cover.set_cover_position", cover, position=40)
    )
    if answer_delay:
        await wait_for(gateway, ["moveDown"])
    else:
        await move
    er.async_get(hass).async_update_entity(cover, new_entity_id="cover.renamed")
    await asyncio.sleep(0.1)
    await move
    assert names(gateway) == ["moveDown"]
    assert state_of(hass, "cover.renamed").state == "closing"
    assert entry.runtime_data.motors[IVEO].is_moving
    await asyncio.sleep(1.4)
    assert names(gateway) == ["moveDown", "stop"]
    assert position_of(hass, "cover.renamed") == pytest.approx(40, abs=5)


@pytest.mark.parametrize("is_disabled", [False, True])
async def test_removed_cover_is_stopped(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    is_disabled: bool,
) -> None:
    """Unlike a renamed one, it does not come back, even if it has a new ID as well."""
    entry = await setup(travel())
    cover = entity_id("cover", IVEO)
    await call(hass, "cover.set_cover_position", cover, position=40)
    registry = er.async_get(hass)
    if is_disabled:
        registry.async_update_entity(
            cover,
            new_entity_id="cover.renamed",
            disabled_by=er.RegistryEntryDisabler.USER,
        )
    else:
        registry.async_remove(cover)
    await asyncio.sleep(0.1)
    assert names(gateway) == ["moveDown", "stop"]
    assert entry.runtime_data.estimator(IVEO).position(monotonic()) is None


@pytest.mark.parametrize("is_moving", [False, True])
async def test_unloading_during_the_start_of_a_timed_movement(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    is_moving: bool,
) -> None:
    """The server has got the command, but no stop is planned before its answer."""
    entry = await setup(travel())
    coordinator = entry.runtime_data
    cover = entity_id("cover", IVEO)
    before = []
    if is_moving:
        await call(hass, "cover.set_cover_position", cover, position=70)
        before = ["moveDown"]
    gateway.answer_delay = 0.3
    move = hass.async_create_task(
        call(hass, "cover.set_cover_position", cover, position=40)
    )
    await wait_for(gateway, [*before, "moveDown"])
    assert await hass.config_entries.async_unload(entry.entry_id)
    await move
    assert names(gateway) == [*before, "moveDown", "stop"]
    assert coordinator.estimator(IVEO).position(monotonic()) is None
    assert coordinator._planned_stops == {}


@pytest.mark.parametrize(
    ("is_moving", "service", "data"),
    [
        (False, "cover.set_cover_position", {"position": 40}),
        (True, "cover.set_cover_position", {"position": 40}),
        (True, "cover.open_cover", {}),
    ],
)
async def test_unloading_drops_a_movement_that_waits(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    is_moving: bool,
    service: str,
    data: dict[str, Any],
) -> None:
    """The stop overtakes it. Afterwards, nothing would stop the motor anymore."""
    entry = await setup(travel())
    coordinator = entry.runtime_data
    cover = entity_id("cover", IVEO)
    if is_moving:
        await call(hass, "cover.set_cover_position", cover, position=70)
    gateway.delay = 0.2
    busy = hass.async_create_task(coordinator.client.async_get_states())
    await asyncio.sleep(0.02)
    move = hass.async_create_task(call(hass, service, cover, **data))
    await asyncio.sleep(0.02)
    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(HomeAssistantError, match="replaced"):
        await move
    await busy
    await asyncio.sleep(0.3)
    # A motor that stands still could take a stop for its intermediate position
    assert names(gateway) == (["moveDown", "stop"] if is_moving else [])
    assert coordinator._planned_stops == {}


@pytest.mark.parametrize(
    ("service", "data", "rejected", "commands"),
    [
        ("cover.set_cover_position", {"position": 40}, 1, []),
        ("cover.close_cover", {}, 0, ["moveDown"]),
    ],
)
async def test_unloading_sends_no_needless_stop(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    service: str,
    data: dict[str, Any],
    rejected: int,
    commands: list[str],
) -> None:
    """The motor has not started, or goes to its end anyway."""
    entry = await setup(travel())
    gateway.delay, gateway.reject_next = 0.2, rejected
    move = hass.async_create_task(call(hass, service, entity_id("cover", IVEO), **data))
    await asyncio.sleep(0.05)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await asyncio.gather(move, return_exceptions=True)
    await asyncio.sleep(0.3)
    assert names(gateway) == commands


async def test_full_run_replaces_the_stop_during_unloading(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """It is already on its way, and the user wants the motor to go to its end."""
    entry = await setup(travel())
    cover = entity_id("cover", IVEO)
    await call(hass, "cover.set_cover_position", cover, position=40)
    gateway.answer_delay = 0.3
    move = hass.async_create_task(call(hass, "cover.open_cover", cover))
    await wait_for(gateway, ["moveDown", "moveUp"])
    assert await hass.config_entries.async_unload(entry.entry_id)
    await move
    await asyncio.sleep(0.1)
    assert names(gateway) == ["moveDown", "moveUp"]


async def test_timed_movement_after_the_removal_is_not_sent(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """Such as one of a group, whose turn comes only after the cover was unloaded."""
    entry = await setup(travel())
    motor = entry.runtime_data.motors[IVEO]
    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(HomeAssistantError):
        await motor.async_set_cover_position(position=40)
    assert names(gateway) == []


async def test_vanished_switch_is_forgotten(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """But not if the whole list is empty, as after a restart of the server."""
    entry = await setup(options={"iveo_switches": [IVEO]})
    coordinator = entry.runtime_data
    await call(hass, "switch.turn_on", entity_id("switch", IVEO))
    assert coordinator.assumed_switches == {IVEO: True}
    devices = dict(gateway.devices)
    gateway.devices.clear()
    await refresh(hass, entry)
    coordinator.raw_states = []
    coordinator._prune()
    assert coordinator.assumed_switches == {IVEO: True}
    gateway.devices.update(devices)
    del gateway.devices["04"]
    await refresh(hass, entry)
    assert coordinator.assumed_switches == {}


async def test_vanished_estimate_is_forgotten(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """But not as long as a cover still uses it, because the device can come back."""
    entry = await setup(travel())
    coordinator = entry.runtime_data
    used = coordinator.estimator(IVEO)
    coordinator.estimator("iv_gone")
    del gateway.devices["04"]
    await refresh(hass, entry)
    assert "iv_gone" not in coordinator._estimators
    assert coordinator.estimator(IVEO) is used
    coordinator.motors.pop(IVEO)
    await refresh(hass, entry)
    assert IVEO not in coordinator._estimators
    # The saved position is still there
    assert coordinator.estimator(IVEO).position(monotonic()) == 100


async def test_failed_update_without_a_reason(
    hass: HomeAssistant, setup: Setup
) -> None:
    """The message must not say "None"."""
    coordinator = (await setup()).runtime_data

    async def fail() -> None:
        coordinator.last_update_success = False
        coordinator.last_exception = None

    with (
        patch.object(coordinator, "async_refresh", fail),
        pytest.raises(HomeAssistantError) as error,
    ):
        await coordinator.async_fetch_now()
    assert "None" not in str(error.value)
    assert error.value.translation_key == "refresh_failed"


@pytest.mark.parametrize(
    ("service", "platform", "key", "name"),
    [
        ("cover.close_cover", "cover", "cm_0000006d", '"Down"'),
        ("button.press", "button", "cm_0000006d_go_position_2", '"Go to position 2"'),
        ("switch.turn_off", "switch", "cm_0000006d_automatic", "mode off"),
    ],
)
async def test_error_names_the_command_in_plain_words(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    service: str,
    platform: str,
    key: str,
    name: str,
) -> None:
    """Nobody knows "movetoP2" or "manu"."""
    await setup()
    gateway.reject_code, gateway.reject_next = "010002", 1
    with pytest.raises(HomeAssistantError, match="010002") as error:
        await call(hass, service, entity_id(platform, key))
    message = str(error.value)
    assert name in message
    for raw in ("moveDown", "movetoP2", "manu"):
        assert raw not in message
