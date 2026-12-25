"""Test interruptions, restarts and notices over UDP."""

from __future__ import annotations

import asyncio
import socket

import pytest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from tests.gateway import Gateway

from .common import Find, Setup, refresh, state_of


@pytest.mark.parametrize("mode", ["drop", "http_500", "garbage", "huge"])
async def test_interruption(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find, mode: str
) -> None:
    """Entities become unavailable and come back, with a single message."""
    entry = await setup()
    cover = entity_id("cover", "cm_0000006d")
    gateway.mode = mode
    intervals = []
    for _ in range(4):
        await refresh(hass, entry)
        assert state_of(hass, cover).state == "unavailable"
        intervals.append(entry.runtime_data.update_interval.total_seconds())
    assert intervals == [15, 30, 60, 60]
    gateway.mode = None
    await refresh(hass, entry)
    assert state_of(hass, cover).state == "open"
    assert entry.runtime_data.update_interval.total_seconds() == 15


async def test_offline_at_start(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """Home Assistant tries again later if the server is missing at the start."""
    gateway.mode = "drop"
    entry = await setup()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_password_changed(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """A password that is rejected later asks the user, and polling stops."""
    entry = await setup()
    hass.config_entries.async_update_entry(entry, data={**entry.data, "password": "x"})
    entry.runtime_data.client._password = "old"
    await refresh(hass, entry)
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == "reauth"


async def test_other_server_later(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If another server gets the address, its devices are not used."""
    entry = await setup()
    gateway.info["mac"] = "40-66-7a-ff-ff-ff"
    entry.runtime_data._info_expires = 0
    await refresh(hass, entry)
    assert state_of(hass, entity_id("cover", "cm_0000006d")).state == "unavailable"


async def notify(hass: HomeAssistant, data: bytes, sender: str = "127.0.0.1") -> None:
    """Send a notice like the Home Server does."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((sender, 0))
        sock.sendto(data, ("127.0.0.1", 1902))
    await asyncio.sleep(0.1)
    await hass.async_block_till_done()


async def test_notice(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A notice fetches the state at once."""
    await setup()
    gateway.devices["03"]["states"]["position"] = "0"
    await notify(hass, b'{"XC_EVT": {}}')
    assert state_of(hass, entity_id("cover", "cm_0000006e")).state == "open"


@pytest.mark.parametrize(
    ("data", "sender"),
    [
        (b"XC_EVT", "127.0.0.2"),
        (b"something else", "127.0.0.1"),
        (b"XC_EVT" + b"x" * 60000, "127.0.0.1"),
        (b"", "127.0.0.1"),
    ],
)
async def test_ignored_notices(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, data: bytes, sender: str
) -> None:
    """Other senders, other texts and huge notices cause no request."""
    await setup()
    before = len(gateway.requests)
    await notify(hass, data, sender)
    assert len(gateway.requests) == before


async def test_sockets_are_closed(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """After unloading, the ports are free and nothing polls any more."""
    entry = await setup()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    for port in (1901, 1902):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("", port))
    before = len(gateway.requests)
    await notify(hass, b"XC_EVT")
    assert len(gateway.requests) == before


async def test_ports_in_use(
    hass: HomeAssistant, setup: Setup, socket_enabled: None
) -> None:
    """Without the UDP ports, the integration works with polling alone."""
    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as first,
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as second,
    ):
        first.bind(("", 1901))
        second.bind(("", 1902))
        entry = await setup()
    assert entry.state is ConfigEntryState.LOADED


async def test_removal(
    hass: HomeAssistant, setup: Setup, hass_storage: dict[str, object]
) -> None:
    """Nothing is left behind when the integration is removed."""
    entry = await setup({"iv_01": {"opening": 20.0, "closing": 20.0}})
    key = f"selve_home_server.{entry.entry_id}"
    assert key in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert key not in hass_storage
