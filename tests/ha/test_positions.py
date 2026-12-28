"""Test positions of iveo motors, which are calculated from the travel time.

The travel times are one second, so the tests run in real time.
"""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import Any
from unittest.mock import patch

import pytest

from custom_components.selve_home_server.api import SelveConnectionError, SelveError
from custom_components.selve_home_server.travel import CLOSING
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_component import DATA_INSTANCES
from tests.gateway import Gateway

from .common import Find, Setup, call, position_of, refresh, state_of

COMMEO_GROUP = "group_cm_00000002"
FAST: dict[str, Any] = {"iv_01": {"opening": 1.0, "closing": 1.0, "position": 100}}


def names(gateway: Gateway) -> list[str]:
    """Return the commands without their details."""
    return [command for _, command, _ in gateway.commands]


async def test_position(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The motor is stopped at the right moment, from both directions."""
    await setup(FAST)
    cover = entity_id("cover", "iv_01")
    assert position_of(hass, cover) == 100
    await call(hass, "cover.set_cover_position", cover, position=40)
    assert state_of(hass, cover).state == "closing"
    await asyncio.sleep(0.8)
    assert (position_of(hass, cover), state_of(hass, cover).state) == (40, "open")
    await call(hass, "cover.close_cover", cover)
    await asyncio.sleep(1.2)
    assert (position_of(hass, cover), state_of(hass, cover).state) == (0, "closed")
    await call(hass, "cover.set_cover_position", cover, position=50)
    await asyncio.sleep(0.7)
    assert position_of(hass, cover) == 50
    assert names(gateway) == ["moveDown", "stop", "moveDown", "moveUp", "stop"]


def real_position(gateway: Gateway, begin: float, seconds: float) -> float:
    """Return where an iveo motor is that does exactly what it was told."""
    position, direction, since = begin, 0, 0.0
    times = [*gateway.command_times, monotonic()]
    for command, now in zip([*names(gateway), "end"], times, strict=True):
        position += direction * (now - since) / seconds * 100
        position = min(100.0, max(0.0, position))
        since = now
        direction = {"moveUp": 1, "moveDown": -1, "stop": 0}.get(command, direction)
    return position


@pytest.mark.parametrize(
    ("first", "wait", "second"),
    [
        # The motor passes the new target while the command waits
        (0, 0, 60),
        # The motor passes its old target while the command waits
        (60, 0, 20),
        (60, 0, 90),
        # The planned stop is already on its way when the new command comes
        (60, 0.2, 20),
        (60, 0.2, 90),
    ],
)
async def test_new_position_on_the_way(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    first: int,
    wait: float,
    second: int,
) -> None:
    """The position is right, although each command takes a while to be sent."""
    await setup({"iv_01": {"opening": 2.0, "closing": 2.0, "position": 100}})
    cover = entity_id("cover", "iv_01")
    await call(hass, "cover.set_cover_position", cover, position=first)
    await asyncio.sleep(0.7)
    gateway.delay = 0.3
    await asyncio.sleep(wait)
    await call(hass, "cover.set_cover_position", cover, position=second)
    gateway.delay = 0
    await asyncio.sleep(2.2)
    assert names(gateway)[-1] == "stop"
    real = real_position(gateway, 100, 2)
    assert position_of(hass, cover) == pytest.approx(real, abs=3)


async def test_position_that_is_just_reached(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A motor on its way stops if it is told to go where it is right now."""
    await setup({"iv_01": {"opening": 300.0, "closing": 300.0, "position": 50}})
    cover = entity_id("cover", "iv_01")
    await call(hass, "cover.set_cover_position", cover, position=50)
    assert names(gateway) == []
    await call(hass, "cover.close_cover", cover)
    await call(hass, "cover.set_cover_position", cover, position=50)
    assert names(gateway) == ["moveDown", "stop"]
    assert (position_of(hass, cover), state_of(hass, cover).state) == (50, "open")


async def test_stop_during_movement(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A stop by hand keeps the position, and no planned stop follows."""
    await setup(FAST)
    cover = entity_id("cover", "iv_01")
    await call(hass, "cover.set_cover_position", cover, position=0)
    await asyncio.sleep(0.5)
    await call(hass, "cover.stop_cover", cover)
    assert position_of(hass, cover) == pytest.approx(50, abs=12)
    await asyncio.sleep(0.8)
    assert names(gateway) == ["moveDown", "stop"]


async def test_no_position_without_times(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """Without travel times, there is no position. The end positions are known."""
    await setup()
    cover = entity_id("cover", "iv_01")
    assert position_of(hass, cover) is None
    assert state_of(hass, cover).state == "open"
    for direction in ("opening", "closing"):
        number = entity_id("number", f"iv_01_{direction}_time")
        await call(hass, "number.set_value", number, value=20)
    # The server knows that it is open, so no full run is needed
    assert position_of(hass, cover) == 100


async def test_moved_with_the_selve_app(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A new end position on the server is taken over."""
    entry = await setup(FAST)
    gateway.devices["04"]["state"] = "closed"
    await refresh(hass, entry)
    assert position_of(hass, entity_id("cover", "iv_01")) == 0
    gateway.devices["04"]["state"] = "?"
    await refresh(hass, entry)
    assert position_of(hass, entity_id("cover", "iv_01")) == 0


async def test_own_positions(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Positions 1 and 2 are remembered by Home Assistant."""
    entry = await setup(FAST)
    cover = entity_id("cover", "iv_01")
    await call(hass, "cover.set_cover_position", cover, position=40)
    await asyncio.sleep(0.8)
    sent = len(gateway.commands)
    await call(hass, "button.press", entity_id("button", "iv_01_save_position_1"))
    assert len(gateway.commands) == sent
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await call(hass, "cover.open_cover", cover)
    await asyncio.sleep(0.8)
    await call(hass, "button.press", entity_id("button", "iv_01_go_position_1"))
    await asyncio.sleep(0.8)
    assert position_of(hass, cover) == 40
    # Nothing is saved as position 2, so nothing happens
    sent = len(gateway.commands)
    await call(hass, "button.press", entity_id("button", "iv_01_go_position_2"))
    assert len(gateway.commands) == sent
    assert position_of(hass, cover) == 40


async def test_learning_run(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Both travel times are measured, and the position is known afterwards."""
    entry = await setup()
    cover = entity_id("cover", "iv_01")
    start, finish = (
        entity_id("button", f"iv_01_learn_{name}") for name in ("start", "finish")
    )
    assert state_of(hass, finish).state == "unavailable"
    with patch("custom_components.selve_home_server.cover.MIN_TRAVEL_TIME", 0.1):
        for state, duration in (("closing", 0.4), ("opening", 0.7)):
            await call(hass, "button.press", start)
            assert state_of(hass, cover).state == state
            assert state_of(hass, start).state == "unavailable"
            await asyncio.sleep(duration / 2)
            await refresh(hass, entry)
            await asyncio.sleep(duration / 2)
            await call(hass, "button.press", finish)
            number = entity_id("number", f"iv_01_{state}_time")
            assert float(state_of(hass, number).state) == pytest.approx(
                duration, abs=0.15
            )
    assert names(gateway) == ["moveDown", "moveUp"]
    assert position_of(hass, cover) == 100


async def test_learning_run_ends_with_other_command(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """Any other command ends the learning run without a result."""
    await setup()
    await call(hass, "button.press", entity_id("button", "iv_01_learn_start"))
    await call(hass, "cover.stop_cover", entity_id("cover", "iv_01"))
    finish = entity_id("button", "iv_01_learn_finish")
    assert state_of(hass, finish).state == "unavailable"
    number = entity_id("number", "iv_01_closing_time")
    assert float(state_of(hass, number).state) == 0


async def test_group_moves_its_members(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """One command moves the group, and its members follow the movement."""
    gateway.devices["04"]["group"] = "11"
    gateway.devices["11"] = {
        "type": "SGROUP",
        "sid": "11",
        "adr": "0000000A",
        "sys": "IV",
        "deviceType": "02",
        "name": "QWxsZQ==",
    }
    await setup(FAST)
    group, cover = entity_id("cover", "group_iv_0000000a"), entity_id("cover", "iv_01")
    # The planned stop of the member must not hit the movement of the group
    await call(hass, "cover.set_cover_position", cover, position=20)
    await call(hass, "cover.close_cover", group)
    assert state_of(hass, cover).state == "closing"
    await asyncio.sleep(1.2)
    assert gateway.commands[1:] == [("11", "moveDown", None)]
    assert position_of(hass, cover) == position_of(hass, group) == 0


async def test_group_position_ends_a_learning_run(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """The time of a member that stops halfway must not be saved."""
    await setup(
        {"cm_0000006d": {"opening": 1.0, "closing": 1.0, "position": 100}},
        options={"ignore_position": True},
    )
    cover, group = (entity_id("cover", key) for key in ("cm_0000006d", COMMEO_GROUP))
    await call(hass, "button.press", entity_id("button", "cm_0000006d_learn_start"))
    finish = entity_id("button", "cm_0000006d_learn_finish")
    assert state_of(hass, finish).state != "unavailable"
    await call(hass, "cover.set_cover_position", group, position=50)
    assert state_of(hass, finish).state == "unavailable"
    assert position_of(hass, cover) is None


async def test_group_position_of_calculated_members(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Every member moves in its own direction, and to the same position."""
    keys = "cm_0000006d", "cm_0000006e"
    times = {"opening": 1.0, "closing": 1.0}
    await setup(
        {key: {**times, "position": 100 * i} for i, key in enumerate(keys)},
        options={"ignore_position": True},
    )
    covers = [entity_id("cover", key) for key in keys]
    group = entity_id("cover", COMMEO_GROUP)
    await call(hass, "cover.set_cover_position", group, position=40)
    assert [state_of(hass, c).state for c in covers] == ["opening", "closing"]
    await asyncio.sleep(1.2)
    # commeo motors stop by themselves
    assert gateway.commands == [("10", "moveTo", 60)]
    assert [position_of(hass, c) for c in (*covers, group)] == [40, 40, 40]


async def test_group_of_shutter_and_awning(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """With calculated positions, a mixed group shows the same as with reported ones.

    It counts like a shutter. So it is open when everything is up, and an awning that
    is up is closed.
    """
    shutter, awning = "cm_0000006d", "cm_0000006f"
    del gateway.devices["03"]
    gateway.devices["06"]["group"] = "10"
    for sid in ("01", "06"):
        gateway.devices[sid]["states"]["position"] = "100"
    times = {"opening": 1.0, "closing": 1.0}
    entry = await setup(
        {shutter: {**times, "position": 0}, awning: {**times, "position": 100}},
        options={"ignore_position": True},
    )
    covers = [entity_id("cover", key) for key in (COMMEO_GROUP, shutter, awning)]

    def states() -> list[str]:
        return [state_of(hass, cover).state for cover in covers]

    assert states() == ["closed", "closed", "open"]
    assert [position_of(hass, cover) for cover in covers] == [0, 0, 100]
    await call(hass, "cover.open_cover", covers[0])
    assert states() == ["opening", "opening", "closing"]
    await asyncio.sleep(1.2)
    gateway.arrive()
    await refresh(hass, entry)
    assert [position_of(hass, cover) for cover in covers] == [100, 100, 0]
    await call(hass, "cover.set_cover_position", covers[0], position=40)
    await asyncio.sleep(1.2)
    assert gateway.commands == [("10", "moveUp", None), ("10", "moveTo", 60)]
    assert [position_of(hass, cover) for cover in covers] == [40, 40, 60]


async def test_failed_group_position_changes_nothing(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If the server refuses the command, a learning run goes on."""
    await setup(
        {"cm_0000006d": {"opening": 1.0, "closing": 1.0, "position": 100}},
        options={"ignore_position": True},
    )
    await call(hass, "button.press", entity_id("button", "cm_0000006d_learn_start"))
    gateway.mode = "http_500"
    with pytest.raises(HomeAssistantError):
        group = entity_id("cover", COMMEO_GROUP)
        await call(hass, "cover.set_cover_position", group, position=50)
    finish = entity_id("button", "cm_0000006d_learn_finish")
    assert state_of(hass, finish).state != "unavailable"


async def test_stop_fails_once(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed stop is repeated, and the position is unknown afterwards."""
    await setup(FAST)
    cover = entity_id("cover", "iv_01")
    await call(hass, "cover.set_cover_position", cover, position=60)
    # The client repeats a dropped command by itself, so drop it twice
    gateway.drop_next = 2
    await asyncio.sleep(0.8)
    assert names(gateway) == ["moveDown", "stop"]
    assert position_of(hass, cover) is None
    assert "was not stopped in time" in caplog.text
    assert "Traceback" not in caplog.text


async def test_late_stop_does_not_hit_a_new_command(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If a stop fails, it is not repeated into a newer movement."""
    await setup(FAST)
    cover = entity_id("cover", "iv_01")
    await call(hass, "cover.set_cover_position", cover, position=80)
    gateway.delay, gateway.drop_next = 0.2, 2
    await asyncio.sleep(0.3)
    await call(hass, "cover.open_cover", cover)
    await asyncio.sleep(1)
    assert names(gateway) == ["moveDown", "moveUp"]


async def test_reload_before_planned_stop(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The motor is stopped at once, somewhere on its way to the target."""
    entry = await setup(FAST)
    cover = entity_id("cover", "iv_01")
    await call(hass, "cover.set_cover_position", cover, position=40)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert position_of(hass, cover) is None
    # Enough for a second stop at the target
    await asyncio.sleep(0.8)
    assert names(gateway) == ["moveDown", "stop"]
    assert position_of(hass, cover) is None


async def test_failed_command_changes_nothing(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If the motor did not start, the position stays."""
    await setup(FAST)
    cover = entity_id("cover", "iv_01")
    gateway.mode = "http_500"
    with pytest.raises(HomeAssistantError):
        await call(hass, "cover.close_cover", cover)
    await asyncio.sleep(0.3)
    assert position_of(hass, cover) == 100


async def test_commeo_without_position(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If the option is on, commeo positions are calculated as well."""
    await setup(
        {"cm_0000006d": {"opening": 1.0, "closing": 1.0, "position": 100}},
        options={"ignore_position": True},
    )
    cover = entity_id("cover", "cm_0000006d")
    await call(hass, "cover.set_cover_position", cover, position=40)
    await asyncio.sleep(1.2)
    # commeo motors stop by themselves
    assert gateway.commands == [("01", "moveTo", 60)]
    assert position_of(hass, cover) == 40


@pytest.mark.parametrize("service", ["cover.open_cover", "cover.stop_cover"])
async def test_failed_command_keeps_the_planned_stop(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find, service: str
) -> None:
    """If a new command fails, the motor still stops at its old target."""
    await setup(FAST)
    cover = entity_id("cover", "iv_01")
    await call(hass, "cover.set_cover_position", cover, position=40)
    gateway.mode = "http_500"
    with pytest.raises(HomeAssistantError):
        await call(hass, service, cover)
    gateway.mode = None
    await asyncio.sleep(0.8)
    assert names(gateway) == ["moveDown", "stop"]
    assert position_of(hass, cover) == 40


async def test_failed_command_after_the_target(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If the failure takes longer than the way, the motor is stopped at once."""
    await setup(FAST)
    cover = entity_id("cover", "iv_01")
    await call(hass, "cover.set_cover_position", cover, position=80)
    gateway.mode, gateway.delay = "http_500", 0.5
    with pytest.raises(HomeAssistantError):
        await call(hass, "cover.open_cover", cover)
    gateway.mode, gateway.delay = None, 0
    await asyncio.sleep(0.2)
    assert names(gateway) == ["moveDown", "stop"]
    assert position_of(hass, cover) is None


def hold_stop(
    monkeypatch: pytest.MonkeyPatch, entry: Any, *answers: SelveError | None
) -> tuple[asyncio.Event, asyncio.Event]:
    """Answer the next stops like this, and keep the last of them on its way.

    Return an event for its start, and one that lets it finish.
    """
    client = entry.runtime_data.client
    original = client.async_send_command
    started, release = asyncio.Event(), asyncio.Event()
    waiting = list(answers)

    async def send(sid: str, command: str, *args: Any) -> None:
        if command == "stop" and waiting:
            answer = waiting.pop(0)
            if not waiting:
                started.set()
                await release.wait()
            if answer is not None:
                raise answer
        await original(sid, command, *args)

    monkeypatch.setattr(client, "async_send_command", send)
    return started, release


@pytest.mark.parametrize(
    ("service", "data", "state", "position", "sent"),
    [
        ("cover.open_cover", {}, "opening", 100, "moveUp"),
        ("cover.close_cover", {}, "closing", 0, "moveDown"),
        ("cover.set_cover_position", {"position": 80}, "opening", 80, "moveUp"),
    ],
)
@pytest.mark.parametrize("answer", [None, SelveConnectionError("no answer")])
async def test_new_command_while_the_planned_stop_is_sent(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    service: str,
    data: dict[str, Any],
    state: str,
    position: int,
    sent: str,
    answer: SelveError | None,
) -> None:
    """The old stop does not end the new movement, whether it succeeds or fails."""
    entry = await setup(FAST)
    cover = entity_id("cover", "iv_01")
    started, release = hold_stop(monkeypatch, entry, answer)
    await call(hass, "cover.set_cover_position", cover, position=50)
    await asyncio.wait_for(started.wait(), 2)
    await call(hass, service, cover, **data)
    release.set()
    await asyncio.sleep(0.05)
    assert state_of(hass, cover).state == state
    await asyncio.sleep(1.7)
    assert position_of(hass, cover) == position
    # The old stop is dropped, and it is not repeated after an error
    new_stop = ["stop"] if data else []
    assert names(gateway) == ["moveDown", sent, *new_stop]
    assert "was not stopped in time" not in caplog.text


@pytest.mark.parametrize("answer", [None, SelveConnectionError("no answer")])
async def test_new_command_while_the_planned_stop_is_repeated(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
    answer: SelveError | None,
) -> None:
    """The second attempt does not end the new movement either."""
    entry = await setup(FAST)
    cover = entity_id("cover", "iv_01")
    error = SelveConnectionError("no answer")
    started, release = hold_stop(monkeypatch, entry, error, answer)
    await call(hass, "cover.set_cover_position", cover, position=50)
    await asyncio.wait_for(started.wait(), 2)
    await call(hass, "cover.open_cover", cover)
    release.set()
    await asyncio.sleep(0.05)
    assert state_of(hass, cover).state == "opening"
    await asyncio.sleep(2.2)
    assert (position_of(hass, cover), state_of(hass, cover).state) == (100, "open")
    assert names(gateway) == ["moveDown", "moveUp"]


@pytest.mark.parametrize("value", [0.1, 2.9])
async def test_travel_time_that_is_too_short(
    hass: HomeAssistant, setup: Setup, entity_id: Find, value: float
) -> None:
    """No cover is that fast, so the value is refused and the old one stays."""
    await setup()
    number = entity_id("number", "iv_01_opening_time")
    await call(hass, "number.set_value", number, value=20)
    with pytest.raises(ServiceValidationError, match="at least 3 seconds") as error:
        await call(hass, "number.set_value", number, value=value)
    assert error.value.translation_key == "travel_time_too_short"
    assert float(state_of(hass, number).state) == 20


@pytest.mark.parametrize("value", [-0.1, -20])
async def test_negative_travel_time(
    hass: HomeAssistant, setup: Setup, entity_id: Find, value: float
) -> None:
    """The entity refuses it too, not only the range check of the service."""
    await setup()
    number = entity_id("number", "iv_01_opening_time")
    await call(hass, "number.set_value", number, value=20)
    entity: Any = hass.data[DATA_INSTANCES]["number"].get_entity(number)
    with pytest.raises(ServiceValidationError, match="at least 3 seconds") as error:
        await entity.async_set_native_value(value)
    assert error.value.translation_key == "travel_time_too_short"
    assert float(state_of(hass, number).state) == 20


@pytest.mark.parametrize("value", [0, 3, 300])
async def test_allowed_travel_times(
    hass: HomeAssistant, setup: Setup, entity_id: Find, value: float
) -> None:
    """0 turns the calculation off, and the shortest time is allowed."""
    await setup()
    number = entity_id("number", "iv_01_opening_time")
    await call(hass, "number.set_value", number, value=20)
    await call(hass, "number.set_value", number, value=value)
    assert float(state_of(hass, number).state) == value


COVER = "custom_components.selve_home_server.cover"
CALCULATED = {"ignore_position": True}
TIMES = {"opening": 1.0, "closing": 1.0}


async def arrive(hass: HomeAssistant, gateway: Gateway, entry: Any) -> None:
    """Let the server report the movement, and then the arrival."""
    await refresh(hass, entry)
    gateway.arrive()
    await refresh(hass, entry)


@pytest.mark.parametrize("times", [{}, TIMES])
@pytest.mark.parametrize("key", ["cm_0000006d", COMMEO_GROUP])
async def test_commeo_starts_at_unknown_position(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    key: str,
    times: dict[str, float],
) -> None:
    """The motor stops at its target, no matter where it started."""
    members = "cm_0000006d", "cm_0000006e"
    entry = await setup(dict.fromkeys(members, times), options=CALCULATED)
    cover = entity_id("cover", key)
    assert position_of(hass, cover) is None
    await call(hass, "cover.set_cover_position", cover, position=40)
    await refresh(hass, entry)
    assert position_of(hass, cover) is None
    assert state_of(hass, cover).state in ("opening", "closing")
    gateway.arrive()
    await refresh(hass, entry)
    assert position_of(hass, cover) == 40


@pytest.mark.parametrize("key", ["cm_0000006d", COMMEO_GROUP])
async def test_commeo_without_times(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find, key: str
) -> None:
    """Without travel times, the position is known whenever the motor has arrived."""
    entry = await setup(options=CALCULATED)
    cover = entity_id("cover", key)
    for service, data, position in (
        ("set_cover_position", {"position": 50}, 50),
        ("close_cover", {}, 0),
        ("open_cover", {}, 100),
        ("set_cover_position", {"position": 20}, 20),
    ):
        await call(hass, f"cover.{service}", cover, **data)
        assert position_of(hass, cover) is None
        await arrive(hass, gateway, entry)
        assert position_of(hass, cover) == position
        assert state_of(hass, cover).state == ("open" if position else "closed")


async def test_commeo_shows_the_movement_at_once(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """The state does not become unknown until the server reports the movement."""
    await setup(options=CALCULATED)
    cover = entity_id("cover", "cm_0000006d")
    await call(hass, "cover.close_cover", cover)
    assert state_of(hass, cover).state == "closing"


@pytest.mark.parametrize("is_reported", [False, True])
@pytest.mark.parametrize("key", ["cm_0000006d", COMMEO_GROUP])
async def test_commeo_stopped_on_its_way(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    key: str,
    is_reported: bool,
) -> None:
    """Without travel times, nobody knows where a stopped motor is."""
    entry = await setup(options=CALCULATED)
    cover = entity_id("cover", key)
    await call(hass, "cover.open_cover", cover)
    await arrive(hass, gateway, entry)
    await call(hass, "cover.close_cover", cover)
    if is_reported:
        await refresh(hass, entry)
    await call(hass, "cover.stop_cover", cover)
    await refresh(hass, entry)
    assert position_of(hass, cover) is None
    assert state_of(hass, cover).state == "unknown"


async def test_commeo_moved_elsewhere(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """After a movement with the remote control, the old position is worthless."""
    gateway.devices["01"]["states"]["position"] = "50"
    entry = await setup(options=CALCULATED)
    cover = entity_id("cover", "cm_0000006d")
    await call(hass, "cover.open_cover", cover)
    await arrive(hass, gateway, entry)
    assert position_of(hass, cover) == 100
    gateway._apply("01", "moveTo", 60)
    await arrive(hass, gateway, entry)
    assert position_of(hass, cover) is None


async def test_commeo_is_already_there(
    hass: HomeAssistant,
    setup: Setup,
    entity_id: Find,
    gateway: Gateway,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A motor that does not move at all has already reached its end."""
    monkeypatch.setattr(f"{COVER}.REPORT_GRACE", 0.3)
    monkeypatch.setattr(gateway, "_apply", lambda *_: None)
    await setup(options=CALCULATED)
    cover = entity_id("cover", "cm_0000006d")
    await call(hass, "cover.close_cover", cover)
    assert state_of(hass, cover).state == "closing"
    await asyncio.sleep(0.5)
    assert state_of(hass, cover).state == "closed"
    assert position_of(hass, cover) == 0


@pytest.mark.parametrize("times", [{}, TIMES])
async def test_commeo_pauses_before_it_turns(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    times: dict[str, float],
) -> None:
    """A motor that changes its direction stops for a moment, but has not arrived."""
    entry = await setup({"cm_0000006d": times}, options=CALCULATED)
    cover = entity_id("cover", "cm_0000006d")
    states = gateway.devices["01"]["states"]
    states["position"] = "50"
    await call(hass, "cover.open_cover", cover)
    await refresh(hass, entry)
    await call(hass, "cover.close_cover", cover)
    states["run_state"] = "0"
    await refresh(hass, entry)
    assert state_of(hass, cover).state == "closing"
    states["run_state"] = "2"
    await refresh(hass, entry)
    assert state_of(hass, cover).state == "closing"
    gateway.arrive()
    await refresh(hass, entry)
    assert state_of(hass, cover).state == "closed"


async def test_learning_run_of_commeo(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """After a full run, both travel times of a commeo motor can be measured."""
    gateway.devices["01"]["states"]["position"] = "50"
    entry = await setup(options=CALCULATED)
    key = "cm_0000006d"
    cover = entity_id("cover", key)
    start, finish = (
        entity_id("button", f"{key}_learn_{name}") for name in ("start", "finish")
    )
    with pytest.raises(ServiceValidationError):
        await call(hass, "button.press", start)
    await call(hass, "cover.open_cover", cover)
    await arrive(hass, gateway, entry)
    with patch(f"{COVER}.MIN_TRAVEL_TIME", 0.1):
        for state in ("closing", "opening"):
            await call(hass, "button.press", start)
            assert state_of(hass, cover).state == state
            await asyncio.sleep(0.3)
            await arrive(hass, gateway, entry)
            await call(hass, "button.press", finish)
            await refresh(hass, entry)
            number = entity_id("number", f"{key}_{state}_time")
            assert float(state_of(hass, number).state) == pytest.approx(0.35, abs=0.15)
    assert names(gateway) == ["moveUp", "moveDown", "moveUp"]
    assert position_of(hass, cover) == 100


async def test_failed_position_keeps_the_learning_run(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If the server refuses a position, a learning run of commeo goes on."""
    key = "cm_0000006d"
    entry = await setup({key: {**TIMES, "position": 100}}, options=CALCULATED)
    motor = entry.runtime_data.motors[key]
    await call(hass, "button.press", entity_id("button", f"{key}_learn_start"))
    before = motor._last_command
    gateway.mode = "http_500"
    with pytest.raises(HomeAssistantError):
        await call(
            hass, "cover.set_cover_position", entity_id("cover", key), position=50
        )
    assert motor.is_learning
    assert motor._destination == 0
    assert (motor._sent_direction, motor._last_command) == (CLOSING, before)


async def test_failed_position_keeps_the_destination(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If the server refuses a new position, the motor still arrives at the old one."""
    entry = await setup(options=CALCULATED)
    cover = entity_id("cover", "cm_0000006d")
    await call(hass, "cover.set_cover_position", cover, position=40)
    await refresh(hass, entry)
    gateway.mode = "http_500"
    with pytest.raises(HomeAssistantError):
        await call(hass, "cover.set_cover_position", cover, position=80)
    gateway.mode = None
    await arrive(hass, gateway, entry)
    assert position_of(hass, cover) == 40


@pytest.mark.parametrize("service", ["open_cover", "close_cover", "stop_cover"])
async def test_failed_command_keeps_the_learning_run(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find, service: str
) -> None:
    """If the server refuses a command, a learning run of commeo goes on."""
    key = "cm_0000006d"
    entry = await setup({key: {**TIMES, "position": 100}}, options=CALCULATED)
    motor = entry.runtime_data.motors[key]
    await call(hass, "button.press", entity_id("button", f"{key}_learn_start"))
    gateway.mode = "http_500"
    with pytest.raises(HomeAssistantError):
        await call(hass, f"cover.{service}", entity_id("cover", key))
    assert motor.is_learning
    assert motor._cancel_learning_timeout is not None
    assert motor._destination == 0
    assert motor._sent_direction == CLOSING


@pytest.mark.parametrize("service", ["open_cover", "close_cover", "stop_cover"])
async def test_failed_command_keeps_the_destination(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find, service: str
) -> None:
    """If the server refuses a command, the motor still arrives at its position."""
    entry = await setup(options=CALCULATED)
    cover = entity_id("cover", "cm_0000006d")
    await call(hass, "cover.set_cover_position", cover, position=40)
    await refresh(hass, entry)
    gateway.mode = "http_500"
    with pytest.raises(HomeAssistantError):
        await call(hass, f"cover.{service}", cover)
    gateway.mode = None
    await arrive(hass, gateway, entry)
    assert position_of(hass, cover) == 40


@pytest.mark.parametrize(
    ("service", "data"),
    [("open_cover", {}), ("set_cover_position", {"position": 100})],
)
async def test_failed_reversal_is_no_pause(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    service: str,
    data: dict[str, int],
) -> None:
    """After a failed command, a motor that stops has arrived, and does not turn."""
    key = "cm_0000006d"
    times = {"opening": 20.0, "closing": 20.0, "position": 100}
    entry = await setup({key: times}, options=CALCULATED)
    cover = entity_id("cover", key)
    await call(hass, "cover.close_cover", cover)
    await refresh(hass, entry)
    gateway.mode = "http_500"
    with pytest.raises(HomeAssistantError):
        await call(hass, f"cover.{service}", cover, **data)
    gateway.mode = None
    assert state_of(hass, cover).state == "closing"
    gateway.devices["01"]["states"]["run_state"] = "0"
    await refresh(hass, entry)
    assert state_of(hass, cover).state == "open"
    assert position_of(hass, cover) == pytest.approx(97, abs=3)


async def test_failed_start_of_a_learning_run(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If a learning run cannot start, no movement is expected."""
    key = "cm_0000006d"
    entry = await setup({key: {**TIMES, "position": 100}}, options=CALCULATED)
    motor = entry.runtime_data.motors[key]
    gateway.mode = "http_500"
    with pytest.raises(HomeAssistantError):
        await call(hass, "button.press", entity_id("button", f"{key}_learn_start"))
    assert not motor.is_learning
    assert (motor._sent_direction, motor._last_command) == (0, 0.0)


@pytest.mark.parametrize("times", [{}, TIMES])
async def test_external_movement_ends_a_learning_run(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    times: dict[str, float],
) -> None:
    """If the remote control turns the motor, its time must not be saved."""
    key = "cm_0000006d"
    states = gateway.devices["01"]["states"]
    states["position"] = "50"
    entry = await setup({key: times}, options=CALCULATED)
    cover = entity_id("cover", key)
    await call(hass, "cover.open_cover", cover)
    await arrive(hass, gateway, entry)
    await call(hass, "button.press", entity_id("button", f"{key}_learn_start"))
    await refresh(hass, entry)
    finish = entity_id("button", f"{key}_learn_finish")
    assert state_of(hass, cover).state == "closing"
    assert state_of(hass, finish).state != "unavailable"
    states["run_state"] = "1"
    await refresh(hass, entry)
    assert state_of(hass, cover).state == "opening"
    assert state_of(hass, finish).state == "unavailable"
    assert not entry.runtime_data.motors[key].is_learning


async def test_late_report_keeps_the_learning_run(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A learning run goes on although a busy server reports its start late."""
    key = "cm_0000006d"
    entry = await setup({key: {**TIMES, "position": 100}}, options=CALCULATED)
    motor = entry.runtime_data.motors[key]
    cover = entity_id("cover", key)
    await call(hass, "button.press", entity_id("button", f"{key}_learn_start"))
    monkeypatch.setattr(f"{COVER}.REPORT_GRACE", 0.0)
    await refresh(hass, entry)
    assert motor.is_learning
    assert motor._destination == 0
    # The old travel times say nothing about the run that measures new ones
    assert motor._estimator.direction == 0
    assert position_of(hass, cover) is None
    assert state_of(hass, cover).state == "closing"
    gateway.arrive()
    await refresh(hass, entry)
    assert motor.is_learning
    assert position_of(hass, cover) == 0


async def test_arrival_check_during_a_learning_run(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a report, a learning run does not claim to have reached the end."""
    key = "cm_0000006d"
    monkeypatch.setattr(f"{COVER}.REPORT_GRACE", 0.1)
    entry = await setup({key: {**TIMES, "position": 100}}, options=CALCULATED)
    motor = entry.runtime_data.motors[key]
    cover = entity_id("cover", key)
    await call(hass, "button.press", entity_id("button", f"{key}_learn_start"))
    assert motor._cancel_arrival_check is not None
    await asyncio.sleep(0.3)
    # The check is over, but the server has not reported the movement yet
    assert motor._cancel_arrival_check is None
    assert motor._reported_direction == 0
    assert motor.is_learning
    assert motor._destination == 0
    assert position_of(hass, cover) is None
    await refresh(hass, entry)
    assert motor._reported_direction == CLOSING
    assert motor.is_learning
    assert motor._destination == 0
    assert position_of(hass, cover) is None
    gateway.arrive()
    await refresh(hass, entry)
    assert motor.is_learning
    assert motor._destination is None
    assert position_of(hass, cover) == 0


async def test_learning_run_times_out_without_movement(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the motor never moves, the run ends without a position or destination."""
    key = "cm_0000006d"
    monkeypatch.setattr(f"{COVER}.REPORT_GRACE", 0.1)
    monkeypatch.setattr(f"{COVER}.MAX_TRAVEL_TIME", 0.4)
    monkeypatch.setattr(gateway, "_apply", lambda *_: None)
    entry = await setup({key: {**TIMES, "position": 100}}, options=CALCULATED)
    motor = entry.runtime_data.motors[key]
    cover = entity_id("cover", key)
    await call(hass, "button.press", entity_id("button", f"{key}_learn_start"))
    assert motor._destination == 0
    await asyncio.sleep(0.7)
    assert not motor.is_learning
    assert motor._destination is None
    assert position_of(hass, cover) is None
    assert state_of(hass, cover).state not in ("opening", "closing")


async def test_finished_learning_run_leaves_no_timer(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nobody checks the arrival anymore once the user has confirmed it."""
    key = "cm_0000006d"
    monkeypatch.setattr(f"{COVER}.MIN_TRAVEL_TIME", 0.1)
    monkeypatch.setattr(gateway, "_apply", lambda *_: None)
    entry = await setup({key: {**TIMES, "position": 100}}, options=CALCULATED)
    motor = entry.runtime_data.motors[key]
    await call(hass, "button.press", entity_id("button", f"{key}_learn_start"))
    assert motor._cancel_arrival_check is not None
    await asyncio.sleep(0.3)
    await call(hass, "button.press", entity_id("button", f"{key}_learn_finish"))
    assert motor._cancel_arrival_check is None
    assert motor._destination is None
    assert position_of(hass, entity_id("cover", key)) == 0


async def test_missed_learning_run_of_commeo(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If nobody confirms the arrival, another run is possible right away."""
    gateway.devices["01"]["states"]["position"] = "50"
    entry = await setup(options=CALCULATED)
    motor = entry.runtime_data.motors["cm_0000006d"]
    await call(hass, "cover.open_cover", entity_id("cover", "cm_0000006d"))
    await arrive(hass, gateway, entry)
    start = entity_id("button", "cm_0000006d_learn_start")
    await call(hass, "button.press", start)
    await arrive(hass, gateway, entry)
    motor.async_cancel_learning()
    await call(hass, "button.press", start)
    assert names(gateway) == ["moveUp", "moveDown", "moveUp"]


async def test_reported_position_replaces_the_calculated_one(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """An old calculated position does not come back when the reported one is gone."""
    states = gateway.devices["01"]["states"]
    del states["position"]
    entry = await setup()
    cover = entity_id("cover", "cm_0000006d")
    with patch.object(gateway, "_apply"):
        await call(hass, "cover.open_cover", cover)
    for run_state in ("1", "0"):
        states["run_state"] = run_state
        await refresh(hass, entry)
    assert position_of(hass, cover) == 100
    states["position"] = "30"
    await refresh(hass, entry)
    assert position_of(hass, cover) == 70
    states["run_state"] = "2"
    del states["position"]
    await refresh(hass, entry)
    states["run_state"] = "0"
    await refresh(hass, entry)
    assert position_of(hass, cover) is None


async def test_saved_position_of_commeo_without_times(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """Without both travel times, a saved position can be outdated after a restart."""
    await setup({"cm_0000006d": {"closing": 1.0, "position": 0}}, options=CALCULATED)
    assert position_of(hass, entity_id("cover", "cm_0000006d")) is None


async def test_second_press_during_a_learning_run(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """It neither starts the time again nor makes it longer."""
    entry = await setup()
    start, finish = (
        entity_id("button", f"iv_01_learn_{name}") for name in ("start", "finish")
    )
    motor = entry.runtime_data.motors["iv_01"]
    gateway.delay = 0.1
    await asyncio.gather(*(call(hass, "button.press", start) for _ in range(2)))
    # A press that was already on its way when the first one was done
    await motor.async_start_learning()
    assert names(gateway) == ["moveDown"]
    gateway.delay = 0
    await asyncio.sleep(0.4)
    store = entry.runtime_data._store
    write = store.async_save

    async def slow(data: Any) -> None:
        await asyncio.sleep(0.4)
        await write(data)

    with (
        patch("custom_components.selve_home_server.cover.MIN_TRAVEL_TIME", 0.1),
        patch.object(store, "async_save", side_effect=slow) as save,
    ):
        first = hass.async_create_task(call(hass, "button.press", finish))
        await asyncio.sleep(0.1)
        await call(hass, "button.press", finish)
        await first
    save.assert_called_once()
    times = entry.runtime_data.travel_times("iv_01")
    assert times.closing == pytest.approx(0.4, abs=0.15)
    assert state_of(hass, finish).state == "unavailable"


async def test_new_command_while_a_travel_time_is_written(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """The time is right, but the cover is not at its end anymore."""
    entry = await setup(FAST)
    cover = entity_id("cover", "iv_01")
    await call(hass, "button.press", entity_id("button", "iv_01_learn_start"))
    await asyncio.sleep(0.3)
    store = entry.runtime_data._store
    write = store.async_save

    async def move(data: Any) -> None:
        await call(hass, "cover.open_cover", cover)
        await write(data)

    with (
        patch("custom_components.selve_home_server.cover.MIN_TRAVEL_TIME", 0.1),
        patch.object(store, "async_save", side_effect=move),
    ):
        finish = entity_id("button", "iv_01_learn_finish")
        await call(hass, "button.press", finish)
    assert state_of(hass, cover).state == "opening"
    assert entry.runtime_data.travel_times("iv_01").closing < 1
    await asyncio.sleep(1.2)
    assert position_of(hass, cover) == 100


async def test_travel_time_that_cannot_be_written(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """The run ends with an error, and the old time stays."""
    entry = await setup(FAST)
    await call(hass, "button.press", entity_id("button", "iv_01_learn_start"))
    await asyncio.sleep(0.3)
    finish = entity_id("button", "iv_01_learn_finish")
    with (
        patch("custom_components.selve_home_server.cover.MIN_TRAVEL_TIME", 0.1),
        patch.object(entry.runtime_data._store, "async_save", side_effect=OSError),
        pytest.raises(HomeAssistantError) as error,
    ):
        await call(hass, "button.press", finish)
    assert error.value.translation_key == "storage_failed"
    assert entry.runtime_data.travel_times("iv_01").closing == 1.0
    assert state_of(hass, finish).state == "unavailable"
    # The cover is there all the same
    assert position_of(hass, entity_id("cover", "iv_01")) == 0


@pytest.mark.parametrize("service", ["open_cover_tilt", "close_cover_tilt"])
async def test_tilt_ends_a_learning_run(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find, service: str
) -> None:
    """The motor stops for it, unless the server refuses the step."""
    key = "cm_00000070"
    times = {"opening": 20.0, "closing": 20.0, "position": 100}
    await setup({key: times}, options={"ignore_position": True})
    cover = entity_id("cover", key)
    finish = entity_id("button", f"{key}_learn_finish")
    await call(hass, "button.press", entity_id("button", f"{key}_learn_start"))
    gateway.reject_next = 1
    with pytest.raises(HomeAssistantError):
        await call(hass, f"cover.{service}", cover)
    assert state_of(hass, finish).state != "unavailable"
    await call(hass, f"cover.{service}", cover)
    assert state_of(hass, finish).state == "unavailable"
    assert position_of(hass, cover) is None


async def test_tilt_keeps_the_calculated_position(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """Turning the slats does not move the blind."""
    key = "cm_00000070"
    times = {"opening": 20.0, "closing": 20.0, "position": 40}
    await setup({key: times}, options={"ignore_position": True})
    cover = entity_id("cover", key)
    await call(hass, "cover.open_cover_tilt", cover)
    assert position_of(hass, cover) == 40
