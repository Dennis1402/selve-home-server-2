"""Test hostile answers, and commands that outlive their config entry."""

from __future__ import annotations

import asyncio
import json
import socket
from typing import Any
from unittest.mock import patch

from aiohttp import web
import pytest

from custom_components.selve_home_server import push
from custom_components.selve_home_server.api import (
    MAX_ENTRIES,
    SelveClient,
    SelveResponseError,
)
from custom_components.selve_home_server.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.json import json_bytes
from tests.gateway import PASSWORD, Gateway

from .common import Find, Setup, call, position_of, refresh, state_of

IVEO = "iv_01"
LEFT = "cm_0000006d"


def travel(key: str = IVEO, seconds: float = 1.0) -> dict[str, Any]:
    """Return travel times of an open cover."""
    return {key: {"opening": seconds, "closing": seconds, "position": 100}}


async def start_slow(
    hass: HomeAssistant, gateway: Gateway, service: str, entity: str, **data: Any
) -> asyncio.Task[None]:
    """Call a service, and return when the server has the command but is silent."""
    gateway.answer_delay = 0.5
    task = hass.async_create_task(call(hass, service, entity, **data))
    for _ in range(200):
        await asyncio.sleep(0.01)
        if gateway.commands:
            break
    assert gateway.commands
    gateway.answer_delay = 0
    return task


async def write_all(hass: HomeAssistant) -> None:
    """Let every storage write what is still waiting."""
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()


async def test_bad_address_does_not_break_the_registries(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Otherwise, Home Assistant could not save any device or entity anymore."""
    gateway.devices["04"]["adr"] = json.loads(r'"a\ud800"')
    gateway.devices["06"]["sid"] = json.loads(r'"\ud800"')
    entry = await setup()
    assert entry.state is ConfigEntryState.LOADED
    assert entity_id("cover", LEFT)
    for registry in (dr.async_get(hass), er.async_get(hass)):
        assert json_bytes(registry._data_to_save())


@pytest.mark.usefixtures("no_gap")
async def test_endless_list_of_devices(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """No server has this many, and each would leave a dozen entities behind."""
    entry = await setup()
    before = len(er.async_get(hass).entities)
    for number in range(MAX_ENTRIES):
        name = f"x{number}"
        gateway.devices[name] = {"type": "IV", "sid": name, "adr": name}
    await refresh(hass, entry)
    assert not entry.runtime_data.last_update_success
    assert len(er.async_get(hass).entities) == before


async def test_longest_list_of_devices(hass: HomeAssistant, gateway: Gateway) -> None:
    """The limit itself is still allowed."""
    client = SelveClient(async_get_clientsession(hass), gateway.host, PASSWORD)
    task = {"type": "TASK"}
    gateway.devices = {str(number): task for number in range(MAX_ENTRIES)}
    assert len(await client.async_get_states()) == MAX_ENTRIES
    gateway.devices["one more"] = task
    with pytest.raises(SelveResponseError, match="too long"):
        await client.async_get_states()


@pytest.mark.parametrize(
    ("charset", "encoding"),
    [
        # Decoding this takes half a minute for an answer of the maximum size
        ("punycode", "utf-8"),
        ("undefined", "utf-8"),
        ("no-such-charset", "utf-8"),
        ('"punycode"', "utf-8"),
        ("UTF-8", "utf-8"),
        ("utf-8", "utf-8"),
        ('"UTF-8"', "utf-8"),
        ("iso-8859-1", "iso-8859-1"),
        ('"ISO-8859-1"', "iso-8859-1"),
    ],
)
async def test_charset_of_the_answer(
    hass: HomeAssistant, gateway: Gateway, charset: str, encoding: str
) -> None:
    """The server cannot choose a codec that blocks Home Assistant."""

    async def answer(name: str, request: web.Request) -> web.Response:
        text = json.dumps({"XC_SUC": [{"name": "Küche"}]}, ensure_ascii=False)
        return web.Response(
            body=text.encode(encoding),
            headers={"Content-Type": f"application/json; charset={charset}"},
        )

    gateway._result = answer  # type: ignore[method-assign]
    client = SelveClient(async_get_clientsession(hass), gateway.host, PASSWORD)
    assert await client.async_get_states() == [{"name": "Küche"}]


@pytest.mark.parametrize("key", ["opening_time", "position_1"])
async def test_nan_is_no_value(
    hass: HomeAssistant, setup: Setup, entity_id: Find, key: str
) -> None:
    """Home Assistant lets it pass, because it is neither too low nor too high."""
    entry = await setup({IVEO: {**travel()[IVEO], "saved_position_1": 30}})
    number = entity_id("number", f"{IVEO}_{key}")
    before = state_of(hass, number).state
    with pytest.raises(ServiceValidationError):
        await call(hass, "number.set_value", number, value="nan")
    await refresh(hass, entry)
    assert state_of(hass, number).state == before


@pytest.mark.parametrize(
    ("service", "data", "commands"),
    [
        # Only this one would not end by itself where it should
        ("cover.set_cover_position", {"position": 40}, ["moveDown", "stop"]),
        ("cover.close_cover", {}, ["moveDown"]),
        ("cover.stop_cover", {}, ["stop"]),
    ],
)
async def test_reload_while_a_command_is_on_its_way(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    service: str,
    data: dict[str, Any],
    commands: list[str],
) -> None:
    """Nobody follows the motor, so its position is unknown and not the old one."""
    entry = await setup(travel())
    old = entry.runtime_data
    cover = entity_id("cover", IVEO)
    task = await start_slow(hass, gateway, service, cover, **data)
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert position_of(hass, cover) is None
    await task
    assert old._planned_stops == {}
    # Enough for another stop that the old cover would have planned
    await asyncio.sleep(0.8)
    assert gateway.commands == [("04", command, None) for command in commands]
    assert position_of(hass, cover) is None


async def test_reload_while_a_calculated_commeo_motor_starts(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The same for a motor that stops at its target by itself."""
    entry = await setup(travel(LEFT), {"ignore_position": True})
    cover = entity_id("cover", LEFT)
    task = await start_slow(
        hass, gateway, "cover.set_cover_position", cover, position=40
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await task
    assert gateway.commands == [("01", "moveTo", 60)]
    assert position_of(hass, cover) is None


async def test_reload_keeps_a_reported_position(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If the server knows the position, a reload changes nothing."""
    entry = await setup()
    cover = entity_id("cover", LEFT)
    task = await start_slow(hass, gateway, "cover.close_cover", cover)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await task
    assert position_of(hass, cover) == 100
    assert LEFT not in entry.runtime_data._travel


async def test_reload_while_a_learning_run_starts(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The old cover leaves no timer behind, which the test helpers would find."""
    entry = await setup(travel())
    task = await start_slow(
        hass, gateway, "button.press", entity_id("button", f"{IVEO}_learn_start")
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await task
    finish = entity_id("button", f"{IVEO}_learn_finish")
    assert state_of(hass, finish).state == "unavailable"
    assert position_of(hass, entity_id("cover", IVEO)) is None


async def test_old_coordinator_does_not_overwrite_the_storage(
    hass: HomeAssistant,
    setup: Setup,
    entity_id: Find,
    hass_storage: dict[str, Any],
) -> None:
    """After a reload, only the new one knows what is right."""
    entry = await setup(travel())
    old = entry.runtime_data
    assert await hass.config_entries.async_reload(entry.entry_id)
    number = entity_id("number", f"{IVEO}_opening_time")
    await call(hass, "number.set_value", number, value=25)
    old.async_store_travel(IVEO, position=0)
    with pytest.raises(HomeAssistantError):
        await old.async_store_now(IVEO, closing=9.0)
    await old.async_save_now()
    await write_all(hass)
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"][IVEO]
    assert (stored["opening"], stored["closing"]) == (25, 1.0)
    assert stored["position"] == 100


async def test_removed_entry_stays_removed(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    hass_storage: dict[str, Any],
) -> None:
    """A late answer does not bring the deleted file back."""
    entry = await setup(travel())
    key = f"{DOMAIN}.{entry.entry_id}"
    assert key in hass_storage
    task = await start_slow(
        hass, gateway, "cover.close_cover", entity_id("cover", IVEO)
    )
    await hass.config_entries.async_remove(entry.entry_id)
    await task
    await write_all(hass)
    assert key not in hass_storage


async def test_change_during_the_last_write_schedules_nothing(
    hass: HomeAssistant, setup: Setup, hass_storage: dict[str, Any]
) -> None:
    """It would be written after the reload, over the values of the next one."""
    entry = await setup(travel())
    coordinator = entry.runtime_data
    coordinator.async_store_travel(IVEO, position=10)
    write = coordinator._async_write

    async def write_slowly(data: dict[str, Any]) -> None:
        await write(data)
        coordinator.async_store_travel(IVEO, position=20)

    with patch.object(coordinator, "_async_write", write_slowly):
        await coordinator.async_close_storage()
    await write_all(hass)
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"][IVEO]
    assert stored["position"] == 10


@pytest.mark.parametrize("target", [IVEO, "group_iv_00000009"])
async def test_cancelled_command_that_the_server_has(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    target: str,
) -> None:
    """For example by a script that starts again. The motor moves all the same."""
    gateway.devices["04"]["group"] = "09"
    gateway.devices["09"] = {
        "type": "SGROUP",
        "sid": "09",
        "adr": "00000009",
        "sys": "IV",
        "deviceType": "02",
        "name": "iveo",
    }
    await setup(travel())
    cover = entity_id("cover", IVEO)
    task = await start_slow(
        hass, gateway, "cover.close_cover", entity_id("cover", target)
    )
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert [command for _, command, _ in gateway.commands] == ["moveDown"]
    assert position_of(hass, cover) is None


async def test_cancelled_save_does_not_take_the_entities_offline(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The button fetches the state first, and this has nothing to do with others."""
    entry = await setup()
    button = entity_id("button", f"{LEFT}_go_position_1")
    gateway.delay = 0.2
    task = hass.async_create_task(entry.runtime_data.async_fetch_now())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert entry.runtime_data.last_update_success
    gateway.delay = 0
    await hass.async_block_till_done()
    assert entry.runtime_data.last_update_success
    assert state_of(hass, button).state != "unavailable"


async def test_huge_sensor_value(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A single senseless value does not keep the other entities from updating."""
    entry = await setup()
    sun = entity_id("sensor", "cm_00d88019_sun_2")
    gateway.devices["05"]["states"]["s2"] = "1e306"
    gateway.devices["01"]["states"]["position"] = "40"
    await refresh(hass, entry)
    assert state_of(hass, sun).state == "unknown"
    assert position_of(hass, entity_id("cover", LEFT)) == 60


@pytest.mark.parametrize("cancelled", [1, 2])
async def test_cancelled_setup_closes_the_sockets(
    hass: HomeAssistant, setup: Setup, cancelled: int
) -> None:
    """Nobody else could close them, because the setup returns nothing."""
    coordinator = (await setup()).runtime_data
    sockets: list[socket.socket] = []
    create = push._create_socket
    connect = hass.loop.create_datagram_endpoint

    def remember(port: int, group: str | None) -> socket.socket:
        sockets.append(create(port, group))
        return sockets[-1]

    async def cancel(*args: Any, **kwargs: Any) -> Any:
        if len(sockets) == cancelled:
            raise asyncio.CancelledError
        return await connect(*args, **kwargs)

    with (
        patch.object(push, "_create_socket", remember),
        patch.object(hass.loop, "create_datagram_endpoint", cancel),
        pytest.raises(asyncio.CancelledError),
    ):
        await push.async_listen_for_changes(hass, coordinator)
    await asyncio.sleep(0)
    assert [sock.fileno() for sock in sockets] == [-1] * cancelled


async def test_renamed_cover_still_stops(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Some versions remove a renamed entity and add the same object again."""
    await setup(travel())
    er.async_get(hass).async_update_entity(
        entity_id("cover", IVEO), new_entity_id="cover.renamed"
    )
    await hass.async_block_till_done()
    await call(hass, "cover.set_cover_position", "cover.renamed", position=40)
    await asyncio.sleep(0.8)
    assert [command for _, command, _ in gateway.commands] == ["moveDown", "stop"]
    assert position_of(hass, "cover.renamed") == 40
