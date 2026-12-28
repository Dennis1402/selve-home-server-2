"""Test what happens when a command, a server or a device is not fully known."""

from __future__ import annotations

import asyncio
import socket

import aiohttp
import pytest

from custom_components.selve_home_server import push
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from tests.gateway import Gateway

from .common import Find, Setup, call, position_of, refresh, state_of
from .test_groups import FIRST, GROUP, SECOND, group, times

__all__ = ["group"]

IVEO = "iv_01"
PLUG = "cm_007fe604"
TRAVEL = {IVEO: {"opening": 2.0, "closing": 2.0, "position": 100}}


async def test_timed_move_without_an_answer_is_stopped(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The server may have started it, so it is stopped and the place is unknown."""
    entry = await setup(TRAVEL)
    cover = entity_id("cover", IVEO)
    entry.runtime_data.client._timeout = aiohttp.ClientTimeout(total=0.2)
    gateway.answer_delay = 0.5
    with pytest.raises(HomeAssistantError):
        await call(hass, "cover.set_cover_position", cover, position=50)
    gateway.answer_delay = 0
    # The stop waits until the late answer of the movement has arrived
    await asyncio.sleep(1.2)
    assert [command for _, command, _ in gateway.commands] == ["moveDown", "stop"]
    # The server reports the end it reached, which is then taken over
    assert position_of(hass, cover) in (None, 0)


async def test_move_that_never_left_keeps_the_position(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If the request was not sent, the motor is still where it was."""
    entry = await setup(TRAVEL)
    cover = entity_id("cover", IVEO)
    entry.runtime_data.client.host = "127.0.0.1:1"
    with pytest.raises(HomeAssistantError):
        await call(hass, "cover.set_cover_position", cover, position=50)
    assert gateway.commands == []
    assert position_of(hass, cover) == 100


async def test_identity_is_checked_after_an_outage(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another server at the same address is not used, even within five minutes."""
    monkeypatch.setattr("custom_components.selve_home_server.coordinator.MAX_GAP", 0)
    entry = await setup()
    cover = entity_id("cover", "cm_0000006d")
    gateway.mode = "http_500"
    await refresh(hass, entry)
    assert state_of(hass, cover).state == "unavailable"
    gateway.mode = None
    gateway.info["mac"] = "40-66-7a-ff-ff-ff"
    await refresh(hass, entry)
    assert state_of(hass, cover).state == "unavailable"
    assert entry.runtime_data.last_update_success is False


async def test_disabled_member_follows_its_group(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A cover that is disabled still ends where its group sends it."""
    entry = await setup({FIRST: times(100, 0.2), SECOND: times(100, 0.2)})
    second = entity_id("cover", SECOND)
    group_cover = entity_id("cover", GROUP)
    er.async_get(hass).async_update_entity(
        second, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    group_cover = entity_id("cover", GROUP)
    await call(hass, "cover.close_cover", group_cover)
    await asyncio.sleep(1.2)
    assert position_of(hass, group_cover) == 0
    assert state_of(hass, group_cover).state == "closed"


async def test_iveo_switch_keeps_its_state_after_an_outage(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The last command stays, even if the switch was unavailable when it was saved."""
    monkeypatch.setattr("custom_components.selve_home_server.coordinator.MAX_GAP", 0)
    entry = await setup(options={"iveo_switches": [IVEO]})
    switch = entity_id("switch", IVEO)
    await call(hass, "switch.turn_on", switch)
    gateway.mode = "http_500"
    await refresh(hass, entry)
    assert state_of(hass, switch).state == "unavailable"
    assert await hass.config_entries.async_unload(entry.entry_id)
    gateway.mode = None
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert state_of(hass, switch).state == "on"


async def test_ports_that_fail_at_the_start_are_opened_later(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A port that is busy at the start is tried again, and a notice then counts."""
    monkeypatch.setattr(push, "RECONNECT_DELAY", 0.05)
    busy = True
    create = push._create_socket

    def create_unless_busy(port: int, group: str | None) -> socket.socket:
        if busy:
            raise OSError("in use")
        return create(port, group)

    monkeypatch.setattr(push, "_create_socket", create_unless_busy)
    entry = await setup()
    assert entry.state is ConfigEntryState.LOADED
    busy = False
    noticed = False
    for _ in range(40):
        before = gateway.count("GetStates")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(b"XC_EVT", ("127.0.0.1", 1902))
        await asyncio.sleep(0.15)
        await hass.async_block_till_done()
        if gateway.count("GetStates") > before:
            noticed = True
            break
    assert noticed


async def test_inverted_switch_state(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """The option turns the reported state of a commeo switch around."""
    await setup(options={"invert_switch": True})
    assert state_of(hass, entity_id("switch", PLUG)).state == "on"


async def test_rejected_password_on_a_command_asks_again(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A command with the old password starts the password question."""
    await setup()
    gateway.password = "another"
    with pytest.raises(HomeAssistantError):
        await call(hass, "cover.close_cover", entity_id("cover", "cm_0000006d"))
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == "reauth"
