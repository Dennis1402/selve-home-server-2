"""Test that known commeo devices do not have to wait for their names at the start."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.selve_home_server.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from tests.gateway import MAC, NAMES, Gateway

from .common import Find, Setup, state_of

LEFT, PLUG = "cm_0000006d", "cm_007fe604"
COORDINATOR = "custom_components.selve_home_server.coordinator"


def device_of(hass: HomeAssistant, key: str) -> dr.DeviceEntry:
    """Return a device, which has to exist."""
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, f"{MAC}_{key}"), entry.entry_id
    )
    assert device is not None
    return device


async def reload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Load the integration again, like a restart, but without the background."""
    assert await hass.config_entries.async_reload(entry.entry_id)


async def until(condition: Callable[[], bool]) -> None:
    """Wait for something in the background."""
    for _ in range(300):
        if condition():
            return
        await asyncio.sleep(0.01)
    pytest.fail("it did not happen")


class Names:
    """Hold up or refuse the questions for names, and note them."""

    def __init__(self, gateway: Gateway, monkeypatch: pytest.MonkeyPatch) -> None:
        """Put this between the server and its answers."""
        self.asked: list[str] = []
        self.is_open = asyncio.Event()
        self.failures: list[web.Response] = []
        self._answer: Callable[..., Awaitable[Any]] = gateway._answer
        monkeypatch.setattr(gateway, "_answer", self.answer)

    async def answer(self, name: str, request: web.Request) -> web.StreamResponse:
        """Answer like the server, but names only when they may pass."""
        if name == "GetConfig":
            self.asked.append(request.query["adr"])
            await self.is_open.wait()
            if self.failures:
                return self.failures.pop()
        response: web.StreamResponse = await self._answer(name, request)
        return response


async def test_known_motors_do_not_wait_for_their_names(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each question takes about a second, and nothing works until the start is over."""
    # A switch still has to wait, because only the answer tells if it is a plug
    for sid in ("02", "08"):
        del gateway.devices[sid]
    entry = await setup()
    names = Names(gateway, monkeypatch)
    async with asyncio.timeout(3):
        await reload(hass, entry)
    cover = entity_id("cover", LEFT)
    assert state_of(hass, cover).state == "open"
    assert state_of(hass, cover).name == "Schlafzimmer links"
    assert device_of(hass, LEFT).sw_version == "17.12.04.01"

    # All of them are asked afterwards, one at a time
    names.is_open.set()
    await until(lambda: len(names.asked) == 5)
    assert len(set(names.asked)) == 5


async def test_new_name_arrives_after_the_start(
    hass: HomeAssistant,
    setup: Setup,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The README says to reload after a device was renamed on the server."""
    entry = await setup()
    monkeypatch.setitem(NAMES, "0000006D", ("Gästezimmer", "5", "11"))
    await reload(hass, entry)
    await until(lambda: device_of(hass, LEFT).name == "Gästezimmer")


async def test_name_that_is_gone_stays(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An entity that is added later must not bring back the substitute."""
    entry = await setup()
    monkeypatch.setitem(NAMES, "0000006D", ("", "5", "11"))
    before = gateway.count("GetConfig")
    await reload(hass, entry)
    await until(lambda: gateway.count("GetConfig") == before + 7)
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.data.devices[LEFT].name == "Schlafzimmer links"
    assert device_of(hass, LEFT).name == "Schlafzimmer links"


async def test_plugs_and_new_devices_wait(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
) -> None:
    """The entity ID comes from the name, and the type of a plug from its hardware."""
    left = gateway.devices.pop("01")
    entry = await setup()
    gateway.devices["01"] = left
    await reload(hass, entry)
    assert entity_id("cover", LEFT) == "cover.schlafzimmer_links"
    plug = entity_id("switch", PLUG)
    assert state_of(hass, plug).attributes["device_class"] == "outlet"
    assert device_of(hass, PLUG).model == "commeo Plug"


async def test_substitute_is_no_known_name(
    hass: HomeAssistant,
    setup: Setup,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It depends on the language, so it must not become a real name."""
    monkeypatch.delitem(NAMES, "0000006D")
    entry = await setup()
    assert device_of(hass, LEFT).name == "commeo Roller shutter 01"
    await reload(hass, entry)
    assert entry.runtime_data.data.devices[LEFT].name is None


async def test_name_of_the_user_is_not_taken_for_that_of_the_server(
    hass: HomeAssistant, setup: Setup
) -> None:
    """Otherwise, it would stay after the user has removed it."""
    entry = await setup()
    dr.async_get(hass).async_update_device(
        device_of(hass, LEFT).id, name_by_user="Mein Zimmer"
    )
    await reload(hass, entry)
    assert entry.runtime_data.data.devices[LEFT].name == "Schlafzimmer links"
    assert device_of(hass, LEFT).name_by_user == "Mein Zimmer"


async def test_questions_go_on_after_an_interruption(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A server that is offline for a moment is asked again after a pause."""
    entry = await setup()
    monkeypatch.setitem(NAMES, "0000006D", ("Gästezimmer", "5", "11"))
    monkeypatch.setattr(f"{COORDINATOR}.DETAILS_PAUSE", 0.05)
    # These would hold up the start
    for sid in ("02", "08"):
        del gateway.devices[sid]
    names = Names(gateway, monkeypatch)
    await reload(hass, entry)
    gateway.mode = "drop"
    names.is_open.set()
    await asyncio.sleep(0.2)
    assert device_of(hass, LEFT).name == "Schlafzimmer links"
    gateway.mode = None
    await until(lambda: device_of(hass, LEFT).name == "Gästezimmer")


async def test_unloading_ends_the_questions(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nobody needs the answers anymore."""
    for sid in ("02", "08"):
        del gateway.devices[sid]
    entry = await setup()
    names = Names(gateway, monkeypatch)
    await reload(hass, entry)
    await until(lambda: len(names.asked) == 1)
    assert await hass.config_entries.async_unload(entry.entry_id)
    names.is_open.set()
    await asyncio.sleep(0.1)
    assert len(names.asked) == 1


async def test_unloading_waits_for_the_end_of_the_questions(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An answer that is on its way changes nothing anymore."""
    for sid in ("02", "08"):
        del gateway.devices[sid]
    entry = await setup()
    monkeypatch.setitem(NAMES, "0000006D", ("Gästezimmer", "5", "11"))
    names = Names(gateway, monkeypatch)
    await reload(hass, entry)
    coordinator = entry.runtime_data
    await until(lambda: len(names.asked) == 1)
    tasks = [t for t in asyncio.all_tasks() if t.get_name() == f"{DOMAIN} details"]
    assert len(tasks) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert tasks[0].cancelled()
    names.is_open.set()
    await hass.async_block_till_done()
    assert coordinator._details[LEFT].name == "Schlafzimmer links"
    assert device_of(hass, LEFT).name == "Schlafzimmer links"
    # Even if somebody starts them again
    await coordinator.async_check_remembered()
    assert len(names.asked) == 1


async def test_update_that_ends_after_the_unloading(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The devices belong to the next coordinator, which may know something newer.

    An update after a notice of the server does not belong to the entry, so it is not
    cancelled.
    """
    entry = await setup()
    coordinator = entry.runtime_data
    gateway.devices["0B"] = {**gateway.devices["01"], "sid": "0B", "adr": "000000AB"}
    monkeypatch.setitem(NAMES, "000000AB", ("Neu", "5", "11"))
    group = gateway.devices["10"]
    gateway.devices["10"] = {**group, "name": base64.b64encode(b"Alt").decode()}
    gateway.info["name"] = "Old server"
    coordinator._info_expires = 0.0

    held, release = asyncio.Event(), asyncio.Event()
    get_info = coordinator.client.async_get_info

    async def slow() -> Any:
        info = await get_info()
        held.set()
        await release.wait()
        return info

    monkeypatch.setattr(coordinator.client, "async_get_info", slow)
    update = hass.async_create_task(coordinator.async_refresh())
    await held.wait()
    assert await hass.config_entries.async_unload(entry.entry_id)
    before = gateway.count("GetConfig")
    release.set()
    await update
    assert device_of(hass, "group_cm_00000002").name == "Alle Rollläden"
    hub = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, MAC), entry.entry_id
    )
    assert hub is not None
    assert hub.name == "SELVE-Home"
    assert gateway.count("GetConfig") == before


async def test_entities_stay_the_same(hass: HomeAssistant, setup: Setup) -> None:
    """The faster start changes no ID and no name."""

    def snapshot() -> dict[str, tuple[Any, ...]]:
        registry = er.async_get(hass)
        found = er.async_entries_for_config_entry(registry, entry.entry_id)
        return {e.unique_id: (e.entity_id, e.disabled_by, e.device_id) for e in found}

    def devices() -> dict[str, tuple[Any, ...]]:
        found = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        return {d.id: (d.name, d.model, d.sw_version, d.serial_number) for d in found}

    entry = await setup()
    before = snapshot(), devices()
    await reload(hass, entry)
    assert (snapshot(), devices()) == before


async def test_known_name_stays_after_an_error(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The others are asked all the same, and the address stays out of the log."""
    entry = await setup()
    monkeypatch.delitem(NAMES, "0000006D")
    monkeypatch.setitem(NAMES, "0000006E", ("Gästezimmer", "5", "11"))
    caplog.clear()
    await reload(hass, entry)
    await until(lambda: device_of(hass, "cm_0000006e").name == "Gästezimmer")
    assert device_of(hass, LEFT).name == "Schlafzimmer links"
    assert "details of a known device are missing" in caplog.text
    messages = [r.getMessage() for r in caplog.records if DOMAIN in r.name]
    assert not any("0000006D" in message.upper() for message in messages)


async def test_answer_for_a_removed_device(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It must not bring back what was forgotten."""
    entry = await setup()
    for sid in ("02", "08"):
        del gateway.devices[sid]
    names = Names(gateway, monkeypatch)
    await reload(hass, entry)
    coordinator = entry.runtime_data
    await until(lambda: len(names.asked) == 1)
    coordinator.async_forget_device(LEFT)
    names.is_open.set()
    await until(lambda: not coordinator._remembered)
    assert LEFT not in coordinator._details
