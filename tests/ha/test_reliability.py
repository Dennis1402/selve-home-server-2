"""Test what happens when a command, a server or a device is not fully known."""

from __future__ import annotations

import asyncio
import logging
import socket
from typing import Any
from unittest.mock import patch

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.selve_home_server import push
from custom_components.selve_home_server.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from tests.gateway import MAC, PASSWORD, Gateway

from .common import Find, Setup, call, position_of, refresh, state_of
from .test_groups import FIRST, GROUP, SECOND, group, times

__all__ = ["group"]

IVEO = "iv_01"
PLUG = "cm_007fe604"
LEFT = "cm_0000006d"
RIGHT = "cm_0000006e"
BOTH = "group_cm_00000002"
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


@pytest.mark.parametrize(
    ("unique_id", "answer"),
    [
        # The entry is known by its MAC address, and the answer has none for a moment
        (None, {"mac": ""}),
        # The entry is known by the sid, and the server later also reports its MAC
        ("CLOUD-ID", {"mac": ""}),
        ("CLOUD-ID", {"mac": MAC.replace(":", "-")}),
    ],
)
async def test_server_without_its_mac_is_still_the_same(
    hass: HomeAssistant,
    gateway: Gateway,
    entity_id: Find,
    unique_id: str | None,
    answer: dict[str, str],
) -> None:
    """An answer that lacks the known value is no proof of another server."""
    if unique_id is not None:
        gateway.info["mac"] = ""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=unique_id or MAC,
        title="SELVE-Home",
        data={"host": gateway.host, "password": PASSWORD},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    gateway.info.update(answer)
    entry.runtime_data._info_expires = 0
    await refresh(hass, entry)
    assert entry.runtime_data.last_update_success
    cover = er.async_get(hass).async_get_entity_id(
        "cover", DOMAIN, f"{entry.unique_id}_cm_0000006d"
    )
    assert cover is not None
    assert state_of(hass, cover).state == "open"


async def test_other_sid_is_another_server(
    hass: HomeAssistant, gateway: Gateway
) -> None:
    """An entry known by the sid refuses a server with another sid."""
    gateway.info["mac"] = ""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="CLOUD-ID",
        title="SELVE-Home",
        data={"host": gateway.host, "password": PASSWORD},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    gateway.info["sid"] = "OTHER"
    entry.runtime_data._info_expires = 0
    await refresh(hass, entry)
    assert not entry.runtime_data.last_update_success


async def test_connect_timeout_keeps_the_position(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A connection that is not built in time has sent nothing."""
    entry = await setup(TRAVEL)
    cover = entity_id("cover", IVEO)
    client = entry.runtime_data.client
    client._timeout = aiohttp.ClientTimeout(total=2, connect=0.2)
    # Another address, so that no open connection is reused
    client.host = "127.0.0.1:9"

    async def hang(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(30)

    # The connection is never built, so the command does not leave Home Assistant
    with (
        patch.object(client._session.connector, "_wrap_create_connection", hang),
        pytest.raises(HomeAssistantError),
    ):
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


def limit_answers(entry: Any, seconds: float = 0.2) -> None:
    """Let commands and queries time out sooner."""
    entry.runtime_data.client._timeout = aiohttp.ClientTimeout(total=seconds)


@pytest.mark.parametrize(
    ("platform", "key", "service", "data", "sent"),
    [
        ("cover", LEFT, "cover.close_cover", {}, ("01", "moveDown", None)),
        ("cover", LEFT, "cover.stop_cover", {}, ("01", "stop", None)),
        (
            *("cover", LEFT, "cover.set_cover_position"),
            *({"position": 40}, ("01", "moveTo", 60)),
        ),
        ("cover", BOTH, "cover.close_cover", {}, ("10", "moveDown", None)),
        (
            "button",
            f"{LEFT}_go_position_1",
            "button.press",
            {},
            ("01", "movetoP1", None),
        ),
    ],
)
async def test_lost_command_is_repeated(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    caplog: pytest.LogCaptureFixture,
    platform: str,
    key: str,
    service: str,
    data: dict[str, Any],
    sent: tuple[str, str, int | None],
) -> None:
    """A commeo motor gets a movement or a stop again if there was no answer."""
    caplog.set_level(logging.DEBUG, "custom_components.selve_home_server")
    limit_answers(await setup())
    gateway.lose_next = 1
    await call(hass, service, entity_id(platform, key), **data)
    assert gateway.commands == [sent]
    assert gateway.count("command") == 2
    assert (
        f"The server did not answer {sent[1]} for device '{sent[0]}' in time, so it is "
        "sent once more"
    ) in caplog.text


async def test_late_answer_does_not_harm(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If the motor got the command after all, it only gets the same one again."""
    entry = await setup()
    cover = entity_id("cover", LEFT)
    limit_answers(entry)
    gateway.answer_delay = 0.3
    task = hass.async_create_task(
        call(hass, "cover.set_cover_position", cover, position=40)
    )
    await asyncio.sleep(0.1)
    gateway.answer_delay = 0
    await task
    assert gateway.commands == [("01", "moveTo", 60)] * 2
    assert state_of(hass, cover).state == "closing"


async def test_command_that_is_lost_twice(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """There is only one repetition, and then an error."""
    limit_answers(await setup())
    gateway.lose_next = 5
    with pytest.raises(HomeAssistantError) as error:
        await call(hass, "cover.close_cover", entity_id("cover", LEFT))
    assert error.value.translation_key == "cannot_connect"
    assert gateway.count("command") == 2


@pytest.mark.parametrize(
    ("platform", "key", "service"),
    [
        # The position of an iveo motor depends on the moment of the command
        ("cover", IVEO, "cover.close_cover"),
        ("cover", IVEO, "cover.stop_cover"),
        # A second step would turn the slats twice
        ("cover", "cm_00000070", "cover.open_cover_tilt"),
        # The motor may be somewhere else by then
        ("button", f"{LEFT}_save_position_1", "button.press"),
        ("switch", PLUG, "switch.turn_on"),
    ],
)
async def test_lost_command_is_not_repeated(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    platform: str,
    key: str,
    service: str,
) -> None:
    """Everything else is sent once, like before."""
    limit_answers(await setup())
    gateway.lose_next = 1
    with pytest.raises(HomeAssistantError):
        await call(hass, service, entity_id(platform, key))
    assert gateway.commands == []
    assert gateway.count("command") == 1


@pytest.mark.parametrize("newer", [LEFT, RIGHT])
async def test_lost_command_does_not_undo_a_newer_one(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find, newer: str
) -> None:
    """Also if the newer one is only for a member of the group."""
    limit_answers(await setup())
    gateway.lose_next = 1
    lost = hass.async_create_task(
        call(hass, "cover.close_cover", entity_id("cover", BOTH))
    )
    await asyncio.sleep(0.05)
    await call(hass, "cover.open_cover", entity_id("cover", newer))
    with pytest.raises(HomeAssistantError) as error:
        await lost
    assert error.value.translation_key == "cannot_connect"
    assert [command for _, command, _ in gateway.commands] == ["moveUp"]


async def test_dropped_connections_cause_no_third_attempt(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The client has already repeated the command by itself."""
    await setup()
    gateway.drop_next = 2
    with pytest.raises(HomeAssistantError):
        await call(hass, "cover.close_cover", entity_id("cover", LEFT))
    assert gateway.commands == []
    assert gateway.count("command") == 2


async def test_command_that_never_left_is_not_repeated(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The server is offline, so a second attempt would only delay the error."""
    coordinator = (await setup()).runtime_data
    client = coordinator.client
    client._timeout = aiohttp.ClientTimeout(total=2, connect=0.1)
    client.host = "127.0.0.1:9"
    attempts = 0

    async def hang(*args: Any, **kwargs: Any) -> Any:
        nonlocal attempts
        attempts += 1
        await asyncio.sleep(30)

    cover = entity_id("cover", LEFT)
    with (
        patch.object(client._session.connector, "_wrap_create_connection", hang),
        patch.object(coordinator, "async_request_refresh"),
        pytest.raises(HomeAssistantError),
    ):
        await call(hass, "cover.close_cover", cover)
    assert attempts == 1


COORDINATOR = "custom_components.selve_home_server.coordinator"


async def test_jump_without_a_movement_is_logged(
    gateway: Gateway, setup: Setup, hass: HomeAssistant, caplog: Any
) -> None:
    """The log shows what the server sent before and after it (issue 4)."""
    gateway.new_format = True
    entry = await setup()
    caplog.set_level(logging.DEBUG, COORDINATOR)
    await refresh(hass, entry)
    assert "without a reported movement" not in caplog.text
    gateway.devices["03"]["states"].update(position="0", flags="0001")
    await refresh(hass, entry)
    await refresh(hass, entry)
    lines = [r.message for r in caplog.records if "reported movement" in r.message]
    assert lines == [
        "The position of device '03' (groups 10) changed without a reported movement, "
        "from position=100 run_state=0 current=0 target=0 flags=0000 timeout=0 "
        "to position=0 run_state=0 current=100 target=100 flags=0001 timeout=0"
    ]


async def test_reported_movement_is_no_jump(
    gateway: Gateway, setup: Setup, hass: HomeAssistant, caplog: Any
) -> None:
    """A cover that was seen moving has a reason for its new position."""
    entry = await setup()
    caplog.set_level(logging.DEBUG, COORDINATOR)
    states = gateway.devices["03"]["states"]
    states.update(position="60", run_state="1")
    await refresh(hass, entry)
    states.update(position="0", run_state="0")
    await refresh(hass, entry)
    assert "without a reported movement" not in caplog.text
