"""Test interruptions, restarts and notices over UDP."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
import socket
from time import monotonic
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.selve_home_server.api import SelveRejectedError
from custom_components.selve_home_server.const import CONF_IGNORE_POSITION
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from tests.gateway import Gateway

from .common import Find, Setup, call, position_of, refresh, state_of

COORDINATOR = "custom_components.selve_home_server.coordinator"


@pytest.mark.usefixtures("no_gap")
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


@pytest.mark.parametrize("mode", ["drop", "http_500", "busy"])
async def test_short_interruption(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    caplog: pytest.LogCaptureFixture,
    mode: str,
) -> None:
    """A server that is back within seconds keeps the last state (issue 4)."""
    entry = await setup({"iv_01": {"opening": 20.0, "closing": 20.0, "position": 60}})
    covers = [entity_id("cover", key) for key in ("cm_0000006d", "iv_01")]
    before = [state_of(hass, cover) for cover in covers]
    assert [state.attributes["current_position"] for state in before] == [100, 60]
    gateway.mode = mode
    for _ in range(3):
        await refresh(hass, entry)
        assert [state_of(hass, cover) for cover in covers] == before
        assert entry.runtime_data.update_interval.total_seconds() == 10
    gateway.mode = None
    gateway.devices["01"]["states"]["position"] = "100"
    await refresh(hass, entry)
    assert state_of(hass, covers[0]).state == "closed"
    assert state_of(hass, covers[1]) == before[1]
    assert entry.runtime_data.update_interval.total_seconds() == 15
    assert "ERROR" not in caplog.text


async def test_interruption_gets_too_long(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The last state stays for a minute, and every interruption counts anew."""
    entry = await setup()
    cover = entity_id("cover", "cm_0000006d")
    clock = f"{COORDINATOR}.monotonic"
    now = monotonic()
    for start in (now, now + 100):
        states = []
        gateway.mode = "busy"
        for seconds in (0, 59, 61):
            with patch(clock, return_value=start + seconds):
                await refresh(hass, entry)
            states.append(state_of(hass, cover).state)
        assert states == ["open", "open", "unavailable"]
        gateway.mode = None
        with patch(clock, return_value=start + 90):
            await refresh(hass, entry)
        assert state_of(hass, cover).state == "open"


async def test_empty_list_of_devices(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A server that has forgotten all devices for a moment is not believed."""
    entry = await setup()
    cover = entity_id("cover", "cm_0000006d")
    devices, gateway.devices = gateway.devices, {}
    await refresh(hass, entry)
    assert state_of(hass, cover).state == "open"
    gateway.devices = devices
    await refresh(hass, entry)
    assert state_of(hass, cover).state == "open"


@pytest.mark.usefixtures("no_gap")
async def test_list_of_devices_stays_empty(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If it takes longer, the devices are unavailable, and come back later."""
    entry = await setup()
    cover = entity_id("cover", "cm_0000006d")
    devices, gateway.devices = gateway.devices, {}
    await refresh(hass, entry)
    assert state_of(hass, cover).state == "unavailable"
    # A reload is possible, also without any device
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    gateway.devices = devices
    await refresh(hass, entry)
    assert state_of(hass, cover).state == "open"


async def test_command_during_short_interruption(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A command is not skipped. If it cannot be sent, there is an error."""
    entry = await setup()
    cover = entity_id("cover", "cm_0000006d")
    gateway.mode = "busy"
    await refresh(hass, entry)
    with pytest.raises(HomeAssistantError):
        await call(hass, "cover.close_cover", cover)
    gateway.mode = None
    await call(hass, "cover.close_cover", cover)
    assert gateway.commands == [("01", "moveDown", None)]


async def test_positions_are_missing_for_a_while(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """After a restart, the server knows no positions at first (issue 4)."""
    gateway.new_format = True
    entry = await setup()
    left, right, both = (
        entity_id("cover", key)
        for key in ("cm_0000006d", "cm_0000006e", "group_cm_00000002")
    )
    for sid in ("01", "03"):
        del gateway.devices[sid]["states"]["position"]
    clock = f"{COORDINATOR}.monotonic"
    now = monotonic()
    for seconds in (0, 299):
        with patch(clock, return_value=now + seconds):
            await refresh(hass, entry)
        assert [position_of(hass, cover) for cover in (left, right, both)] == [
            100,
            0,
            50,
        ]
    # The positions come back one after another
    gateway.devices["01"]["states"]["position"] = "40"
    with patch(clock, return_value=now + 301):
        await refresh(hass, entry)
    assert position_of(hass, left) == 60
    assert position_of(hass, right) is None
    assert state_of(hass, right).state == "unknown"


@pytest.mark.parametrize("run_state", ["0", "2"])
async def test_missing_position_after_a_movement(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    run_state: str,
) -> None:
    """The old position is worthless once the motor has moved."""
    entry = await setup()
    cover = entity_id("cover", "cm_0000006d")
    await call(hass, "cover.close_cover", cover)
    states = gateway.devices["01"]["states"]
    del states["position"]
    states["run_state"] = run_state
    await refresh(hass, entry)
    assert position_of(hass, cover) is None


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorten the pause before a command is repeated."""
    monkeypatch.setattr(f"{COORDINATOR}.REPEAT_DELAY", 0.2)


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize("key", ["cm_0000006d", "group_cm_00000002"])
async def test_rejected_command_is_repeated(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    caplog: pytest.LogCaptureFixture,
    key: str,
) -> None:
    """A busy server rejects a command, but accepts it a little later (issue 4)."""
    caplog.set_level(logging.DEBUG, COORDINATOR)
    await setup()
    gateway.reject_next = 1
    await call(hass, "cover.close_cover", entity_id("cover", key))
    sid = "01" if key == "cm_0000006d" else "10"
    assert gateway.commands == [(sid, "moveDown", None)]
    assert gateway.count("command") == 2
    assert caplog.text.count(f"rejected moveDown for device '{sid}'") == 1


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize(
    ("key", "service", "code", "rejected", "sent"),
    [
        # Only once
        ("cm_0000006d", "cover.close_cover", "010000", 2, 2),
        # Nobody knows what other codes mean
        ("cm_0000006d", "cover.close_cover", "010002", 1, 1),
        # A second step would turn the slats twice
        ("cm_00000070", "cover.open_cover_tilt", "010000", 1, 1),
        # Positions of iveo motors depend on the moment of the command
        ("iv_01", "cover.close_cover", "010000", 1, 1),
    ],
)
async def test_rejected_command_fails(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    key: str,
    service: str,
    code: str,
    rejected: int,
    sent: int,
) -> None:
    """A command that is not repeated, or rejected again, causes an error."""
    await setup()
    gateway.reject_code, gateway.reject_next = code, rejected
    with pytest.raises(HomeAssistantError, match=code):
        await call(hass, service, entity_id("cover", key))
    assert gateway.commands == []
    assert gateway.count("command") == sent


@pytest.mark.parametrize("key", ["cm_0000006d", "group_cm_00000002", "iv_01"])
@pytest.mark.parametrize("failure", ["010002", "drop", "http_500"])
async def test_state_is_fetched_after_a_failed_command(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    key: str,
    failure: str,
) -> None:
    """The motor may have moved anyway, so the server is asked soon and often."""
    entry = await setup()
    coordinator = entry.runtime_data
    before = gateway.count("GetStates")
    assert coordinator.update_interval.total_seconds() == 15
    if failure == "010002":
        gateway.reject_code, gateway.reject_next = failure, 1
    else:
        gateway.mode = failure
    with pytest.raises(HomeAssistantError):
        await call(hass, "cover.close_cover", entity_id("cover", key))
    gateway.mode = None
    assert gateway.commands == []
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))
    await hass.async_block_till_done()
    assert gateway.count("GetStates") == before + 1
    # A server that drops the connection is asked less often for a while
    expected = 10 if failure == "drop" else 2
    assert coordinator.update_interval.total_seconds() == expected


async def test_failed_command_moves_the_motor(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A movement shows up soon, although the server reported an error."""
    await setup()
    cover = entity_id("cover", "cm_0000006d")
    gateway.reject_code, gateway.reject_next = "010002", 1
    with pytest.raises(HomeAssistantError, match="010002"):
        await call(hass, "cover.close_cover", cover)
    assert state_of(hass, cover).state == "open"
    gateway.devices["01"]["states"]["run_state"] = "2"
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))
    await hass.async_block_till_done()
    assert state_of(hass, cover).state == "closing"


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize(
    "answers",
    [
        [asyncio.CancelledError()],
        # Cancelled while the command is repeated
        [SelveRejectedError("busy"), asyncio.CancelledError()],
    ],
)
async def test_cancelled_command_does_not_refresh(
    hass: HomeAssistant, setup: Setup, entity_id: Find, answers: list[BaseException]
) -> None:
    """Nothing new is started for a command that was cancelled, e.g. by a reload."""
    coordinator = (await setup()).runtime_data
    cover = entity_id("cover", "cm_0000006d")
    before = coordinator._fast_until
    with (
        patch.object(coordinator.client, "async_send_command", side_effect=answers),
        patch.object(coordinator, "async_request_refresh") as request_refresh,
        pytest.raises(asyncio.CancelledError),
    ):
        await call(hass, "cover.close_cover", cover)
    request_refresh.assert_not_called()
    assert coordinator._fast_until == before


async def test_failed_refresh_does_not_hide_the_command_error(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The user sees why the command failed, and the log shows the other error."""
    coordinator = (await setup()).runtime_data
    cover = entity_id("cover", "cm_0000006d")
    before = coordinator._fast_until
    gateway.reject_code, gateway.reject_next = "010002", 1
    with (
        patch.object(
            coordinator, "async_request_refresh", side_effect=RuntimeError("no refresh")
        ) as request_refresh,
        pytest.raises(HomeAssistantError, match="010002"),
    ):
        await call(hass, "cover.close_cover", cover)
    request_refresh.assert_awaited_once()
    assert coordinator._fast_until > before
    assert "RuntimeError: no refresh" in caplog.text


async def test_expected_state_does_not_replace_fetched_state(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The expected state is shown before the refresh, whose result then stays."""
    coordinator = (await setup()).runtime_data
    cover = entity_id("cover", "cm_0000006d")
    seen = []

    async def refresh_at_once() -> None:
        seen.append(state_of(hass, cover).state)
        gateway.arrive()
        await coordinator.async_refresh()

    with patch.object(coordinator, "async_request_refresh", refresh_at_once):
        await call(hass, "cover.close_cover", cover)
    assert seen == ["closing"]
    assert state_of(hass, cover).state == "closed"


@pytest.mark.parametrize("key", ["cm_0000006d", "group_cm_00000002"])
async def test_movement_that_is_reported_late(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find, key: str
) -> None:
    """The server accepts a command, and still reports the old state for a moment."""
    entry = await setup()
    cover = entity_id("cover", key)
    gateway.report_late()
    with patch.object(entry.runtime_data, "async_request_refresh"):
        await call(hass, "cover.close_cover", cover)
        await refresh(hass, entry)
        assert state_of(hass, cover).state == "closing"
        gateway.old_states = None
        await refresh(hass, entry)
        assert state_of(hass, cover).state == "closing"
        gateway.arrive()
        await refresh(hass, entry)
    assert state_of(hass, cover).state == "closed"


async def test_stop_that_is_reported_late(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The same applies to a cover that is stopped on its way."""
    entry = await setup()
    cover = entity_id("cover", "cm_0000006d")
    with patch.object(entry.runtime_data, "async_request_refresh"):
        await call(hass, "cover.close_cover", cover)
        await refresh(hass, entry)
        gateway.report_late()
        await call(hass, "cover.stop_cover", cover)
        await refresh(hass, entry)
    assert state_of(hass, cover).state == "open"


async def test_two_commands_that_are_reported_late(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The last command counts, although the first one was not reported either."""
    entry = await setup()
    cover = entity_id("cover", "cm_00000070")
    gateway.report_late()
    with patch.object(entry.runtime_data, "async_request_refresh"):
        await call(hass, "cover.close_cover", cover)
        await call(hass, "cover.open_cover", cover)
        await refresh(hass, entry)
    assert state_of(hass, cover).state == "opening"


async def test_movement_that_is_never_reported(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """After a while, the server is right, for example if the command got lost."""
    entry = await setup()
    cover = entity_id("cover", "cm_0000006d")
    gateway.report_late()
    with (
        patch("custom_components.selve_home_server.coordinator.REPORT_DELAY", 0.1),
        patch.object(entry.runtime_data, "async_request_refresh"),
    ):
        await call(hass, "cover.close_cover", cover)
        await asyncio.sleep(0.15)
        await refresh(hass, entry)
    assert state_of(hass, cover).state == "open"
    assert entry.runtime_data._expectations == []


async def test_motor_that_stops_at_once(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A new position is no old report, so it is shown right away."""
    entry = await setup()
    cover = entity_id("cover", "cm_0000006d")
    with patch.object(entry.runtime_data, "async_request_refresh"):
        await call(hass, "cover.close_cover", cover)
        gateway.devices["01"]["states"].update(run_state="0", position="3")
        await refresh(hass, entry)
    assert state_of(hass, cover).state == "open"
    assert position_of(hass, cover) == 97


@pytest.mark.parametrize(
    ("key", "position"),
    [("cm_00000070", 70), ("cm_0000006e", 0), ("group_cm_00000002", 50)],
)
async def test_move_to_the_current_position(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    key: str,
    position: int,
) -> None:
    """Nothing moves, so no movement is shown, not even for a moment."""
    entry = await setup()
    gateway.devices["01"]["states"]["position"] = "50"
    gateway.devices["03"]["states"]["position"] = "50" if "group" in key else "100"
    await refresh(hass, entry)
    cover = entity_id("cover", key)
    before = state_of(hass, cover).state
    gateway.report_late()
    with patch.object(entry.runtime_data, "async_request_refresh"):
        await call(hass, "cover.set_cover_position", cover, position=position)
        assert state_of(hass, cover).state == before
        await refresh(hass, entry)
    assert state_of(hass, cover).state == before
    assert position_of(hass, cover) == position


@pytest.mark.parametrize("key", ["cm_0000006e", "group_cm_00000002"])
async def test_ignored_position_is_not_held(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find, key: str
) -> None:
    """Without the reported position, nobody knows if the motor is already there."""
    entry = await setup(options={CONF_IGNORE_POSITION: True})
    cover = entity_id("cover", key)
    gateway.report_late()
    with patch.object(entry.runtime_data, "async_request_refresh"):
        await call(hass, "cover.close_cover", cover)
        await refresh(hass, entry)
    states = entry.runtime_data.data.devices
    assert not states["cm_0000006d"].run_state
    assert not states["cm_0000006e"].run_state


async def test_motor_that_is_already_there(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """It does not move, so there is nothing to wait for."""
    entry = await setup()
    cover = entity_id("cover", "cm_0000006e")
    with patch.object(entry.runtime_data, "async_request_refresh"):
        await call(hass, "cover.close_cover", cover)
        await refresh(hass, entry)
    assert state_of(hass, cover).state == "closed"


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize(
    ("key", "message"),
    [
        ("cm_0000006d", "command_superseded_down"),
        # The other members have not moved, so the rejection is what matters
        ("group_cm_00000002", "command_failed_down"),
    ],
)
async def test_newer_command_wins(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    key: str,
    message: str,
) -> None:
    """A rejected command is not repeated into a newer one for the same motor."""
    await setup()
    gateway.reject_next = 1
    old = hass.async_create_task(
        call(hass, "cover.close_cover", entity_id("cover", key))
    )
    await asyncio.sleep(0.1)
    newer = entity_id("button", "cm_0000006d_go_position_1")
    await call(hass, "button.press", newer)
    with pytest.raises(HomeAssistantError) as error:
        await old
    assert error.value.translation_key == message
    assert gateway.commands == [("01", "movetoP1", None)]


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize(
    ("key", "sid"), [("cm_0000006d", "01"), ("group_cm_00000002", "10")]
)
async def test_other_kind_of_command_does_not_matter(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    key: str,
    sid: str,
) -> None:
    """The automatic mode has nothing to do with a movement that is repeated."""
    await setup()
    gateway.reject_next = 1
    old = hass.async_create_task(
        call(hass, "cover.close_cover", entity_id("cover", key))
    )
    await asyncio.sleep(0.1)
    automatic = entity_id("switch", "cm_0000006d_automatic")
    await call(hass, "switch.turn_off", automatic)
    await old
    assert gateway.commands == [("01", "manu", None), (sid, "moveDown", None)]


@pytest.mark.usefixtures("quick")
async def test_step_ends_the_repetition(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A repeated movement would undo a step that was sent in the meantime."""
    await setup()
    blind = entity_id("cover", "cm_00000070")
    gateway.reject_next = 1
    old = hass.async_create_task(call(hass, "cover.close_cover", blind))
    await asyncio.sleep(0.1)
    await call(hass, "cover.open_cover_tilt", blind)
    with pytest.raises(HomeAssistantError):
        await old
    assert gateway.commands == [("07", "stepUp", None)]


@pytest.mark.usefixtures("quick")
async def test_command_for_another_motor_does_not_matter(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Commands for other motors do not stop the repetition."""
    await setup()
    gateway.reject_next = 1
    old = hass.async_create_task(
        call(hass, "cover.close_cover", entity_id("cover", "cm_0000006d"))
    )
    await asyncio.sleep(0.1)
    other = entity_id("button", "cm_0000006e_go_position_1")
    await call(hass, "button.press", other)
    await old
    assert gateway.commands == [("03", "movetoP1", None), ("01", "moveDown", None)]


async def test_slow_server_is_asked_less_often(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Polling during a movement slows down while the server is busy (issue 4)."""
    monkeypatch.setattr(f"{COORDINATOR}.SLOW_ANSWER", 0.2)
    entry = await setup()
    await call(hass, "cover.close_cover", entity_id("cover", "cm_0000006d"))
    intervals = []
    for delay in (0, 0.3, 0):
        gateway.delay = delay
        await refresh(hass, entry)
        intervals.append(entry.runtime_data.update_interval.total_seconds())
    # A fast answer does not end the pause, because the server can still be busy
    assert intervals == [2, 10, 10]
    entry.runtime_data._busy_until = 0
    await refresh(hass, entry)
    assert entry.runtime_data.update_interval.total_seconds() == 2


async def test_notice_waits_for_a_busy_server(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """A notice does not disturb a busy server, but it does not get lost either."""
    entry = await setup()
    before = gateway.count("GetStates")
    entry.runtime_data._busy_until = monotonic() + 60
    await notify(hass, b"XC_EVT")
    for _ in range(3):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))
        await hass.async_block_till_done()
    assert gateway.count("GetStates") == before
    entry.runtime_data._busy_until = 0
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))
    await hass.async_block_till_done()
    assert gateway.count("GetStates") == before + 1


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
