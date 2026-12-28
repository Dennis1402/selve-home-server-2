"""Test that no timed movement outlives Home Assistant.

An iveo motor goes on to its end unless it is stopped. The server holds back its answers
here until a test lets them go, so nothing depends on the speed of the computer.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web
import pytest

from custom_components.selve_home_server.const import DOMAIN
from homeassistant.const import (
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from tests.gateway import Gateway

from .common import Find, Setup, call

FIRST, SECOND, GROUP = "iv_01", "iv_02", "group_iv_0000000a"


def travel(*keys: str) -> dict[str, Any]:
    """Return travel times of open covers that are slow enough for every test."""
    return {key: {"opening": 200.0, "closing": 200.0, "position": 100} for key in keys}


class Hold:
    """Hold back the answers to one kind of request, which is carried out before."""

    def __init__(
        self, gateway: Gateway, monkeypatch: pytest.MonkeyPatch, held: str
    ) -> None:
        """Put this between the server and its answers."""
        self.received = asyncio.Event()
        self.release = asyncio.Event()
        self._held = held
        self._answer: Callable[..., Awaitable[Any]] = gateway._answer
        monkeypatch.setattr(gateway, "_answer", self.answer)

    async def answer(self, name: str, request: web.Request) -> web.StreamResponse:
        """Answer like the server, but not before the test wants it."""
        response: web.StreamResponse = await self._answer(name, request)
        if name == self._held:
            self.received.set()
            await self.release.wait()
        return response


async def until(is_true: Callable[[], bool]) -> None:
    """Let the other tasks go on until something has happened."""
    async with asyncio.timeout(5):
        while not is_true():  # noqa: ASYNC110
            await asyncio.sleep(0)


def begin_shutdown(hass: HomeAssistant) -> None:
    """Tell everyone that Home Assistant ends."""
    hass.set_state(CoreState.stopping)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)


async def stored_position(
    hass: HomeAssistant, entry_id: str, storage: dict[str, Any], key: str = FIRST
) -> float | None:
    """Return the position that the next start will find."""
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    position: float | None = storage[f"{DOMAIN}.{entry_id}"]["data"][key]["position"]
    return position


@pytest.mark.parametrize("is_moving", [False, True])
async def test_movement_on_its_way_is_stopped(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    is_moving: bool,
) -> None:
    """Its stop is only planned after the answer, so there is none yet."""
    entry = await setup(travel(FIRST))
    cover = entity_id("cover", FIRST)
    before = []
    if is_moving:
        await call(hass, "cover.set_cover_position", cover, position=70)
        before = [("04", "moveDown", None)]
    hold = Hold(gateway, monkeypatch, "command")
    move = hass.async_create_task(
        call(hass, "cover.set_cover_position", cover, position=40)
    )
    await hold.received.wait()
    begin_shutdown(hass)
    # A second event, or a second handler, must not lead to a second stop
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    hold.release.set()
    await hass.async_block_till_done()
    await move
    assert gateway.commands == [
        *before,
        ("04", "moveDown", None),
        ("04", "stop", None),
    ]
    assert entry.runtime_data._planned_stops == {}
    # The movement was followed from its start to its stop
    position = await stored_position(hass, entry.entry_id, hass_storage)
    assert position == pytest.approx(100, abs=3)


@pytest.mark.parametrize("is_unloading", [False, True])
async def test_movement_of_a_script_is_stopped(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    is_unloading: bool,
) -> None:
    """Home Assistant cancels scripts when it ends, but the motor has the command."""
    entry = await setup(travel(FIRST))
    action = {
        "action": "cover.set_cover_position",
        "target": {"entity_id": entity_id("cover", FIRST)},
        "data": {"position": 40},
    }
    config = {"script": {"move": {"sequence": [action]}}}
    assert await async_setup_component(hass, "script", config)
    hold = Hold(gateway, monkeypatch, "command")
    script = hass.async_create_task(
        hass.services.async_call("script", "move", blocking=True)
    )
    await hold.received.wait()
    if is_unloading:
        unload = hass.async_create_task(
            hass.config_entries.async_unload(entry.entry_id)
        )
        script.cancel()
        await until(lambda: len(gateway.commands) == 2)
        hold.release.set()
        assert await unload
    else:
        begin_shutdown(hass)
        await until(lambda: len(gateway.commands) == 2)
        hold.release.set()
    await hass.async_block_till_done()
    await asyncio.gather(script, return_exceptions=True)
    assert gateway.commands == [("04", "moveDown", None), ("04", "stop", None)]
    # Nobody knows when the motor has started
    assert await stored_position(hass, entry.entry_id, hass_storage) is None


@pytest.mark.parametrize("is_moving", [False, True])
async def test_waiting_movement_is_dropped(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    is_moving: bool,
) -> None:
    """A motor that stands still must not get a stop.

    It could take that for the command to go to its intermediate position.
    """
    entry = await setup(travel(FIRST))
    client = entry.runtime_data.client
    cover = entity_id("cover", FIRST)
    if is_moving:
        await call(hass, "cover.set_cover_position", cover, position=70)
    hold = Hold(gateway, monkeypatch, "GetStates")
    busy = hass.async_create_task(client.async_get_states())
    await hold.received.wait()
    move = hass.async_create_task(
        call(hass, "cover.set_cover_position", cover, position=40)
    )
    await until(lambda: len(client._lock._waiters) == 1)
    begin_shutdown(hass)
    hold.release.set()
    with pytest.raises(HomeAssistantError, match="replaced"):
        await move
    await busy
    await hass.async_block_till_done()
    moved = [("04", "moveDown", None), ("04", "stop", None)]
    assert gateway.commands == (moved if is_moving else [])
    position = await stored_position(hass, entry.entry_id, hass_storage)
    assert position == pytest.approx(100, abs=3)


async def test_group_is_stopped_and_the_rest_is_dropped(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One member is on its way, and the command for the other one still waits."""
    first = gateway.devices["04"]
    first["group"] = "11"
    gateway.devices["09"] = {**first, "sid": "09", "adr": "02"}
    gateway.devices["11"] = {
        "type": "SGROUP",
        "sid": "11",
        "adr": "0000000A",
        "sys": "IV",
        "deviceType": "02",
        "name": "QWxsZQ==",
    }
    entry = await setup(travel(FIRST, SECOND))
    client = entry.runtime_data.client
    hold = Hold(gateway, monkeypatch, "command")
    move = hass.async_create_task(
        call(hass, "cover.set_cover_position", entity_id("cover", GROUP), position=40)
    )
    await hold.received.wait()
    await until(lambda: len(client._lock._waiters) == 1)
    begin_shutdown(hass)
    hold.release.set()
    with pytest.raises(HomeAssistantError, match="replaced"):
        await move
    await hass.async_block_till_done()
    sid = gateway.commands[0][0]
    assert gateway.commands == [(sid, "moveDown", None), (sid, "stop", None)]


async def test_rejected_movement_needs_no_stop(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The motor has never started."""
    await setup(travel(FIRST))
    gateway.reject_next = 1
    hold = Hold(gateway, monkeypatch, "command")
    move = hass.async_create_task(
        call(hass, "cover.set_cover_position", entity_id("cover", FIRST), position=40)
    )
    await hold.received.wait()
    begin_shutdown(hass)
    hold.release.set()
    with pytest.raises(HomeAssistantError):
        await move
    await hass.async_block_till_done()
    assert gateway.commands == []


@pytest.mark.parametrize("is_shutdown_first", [False, True])
@pytest.mark.parametrize("is_on_its_way", [False, True])
async def test_unloading_and_shutdown_send_one_stop(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    is_on_its_way: bool,
    is_shutdown_first: bool,
) -> None:
    """The second stop could move the motor again."""
    entry = await setup(travel(FIRST))
    cover = entity_id("cover", FIRST)
    if not is_on_its_way:
        await call(hass, "cover.set_cover_position", cover, position=40)
    hold = Hold(gateway, monkeypatch, "command" if is_on_its_way else "GetStates")
    other = hass.async_create_task(
        call(hass, "cover.set_cover_position", cover, position=40)
        if is_on_its_way
        else entry.runtime_data.client.async_get_states()
    )
    await hold.received.wait()
    if is_shutdown_first:
        begin_shutdown(hass)
    unload = hass.async_create_task(hass.config_entries.async_unload(entry.entry_id))
    await until(lambda: bool(entry.runtime_data.client._lock._waiters))
    if not is_shutdown_first:
        begin_shutdown(hass)
    hold.release.set()
    assert await unload
    await other
    await hass.async_block_till_done()
    assert gateway.commands == [("04", "moveDown", None), ("04", "stop", None)]
    assert "Traceback" not in caplog.text


async def test_no_timed_movement_begins_during_the_shutdown(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Nobody would stop it. But an automation may still close a cover completely."""
    await setup(travel(FIRST))
    cover = entity_id("cover", FIRST)
    begin_shutdown(hass)
    with pytest.raises(HomeAssistantError) as error:
        await call(hass, "cover.set_cover_position", cover, position=40)
    assert error.value.translation_key == "shutting_down"
    assert gateway.commands == []
    await call(hass, "cover.close_cover", cover)
    assert gateway.commands == [("04", "moveDown", None)]
