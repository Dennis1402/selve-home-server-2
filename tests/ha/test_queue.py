"""Test the order of requests: a stop first, then commands, then updates."""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import Any
from unittest.mock import patch

import pytest

from custom_components.selve_home_server.api import (
    Priority,
    PriorityLock,
    SelveResponseError,
)
from custom_components.selve_home_server.models import DeviceFlags
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from tests.gateway import Gateway, motor

from .common import Find, Setup, call, position_of, refresh, state_of

COORDINATOR = "custom_components.selve_home_server.coordinator"
LEFT = "cm_0000006d"
GROUP = "group_cm_00000002"
IVEO = "iv_01"


def travel(position: int, seconds: float = 1.0) -> dict[str, Any]:
    """Return travel times and a position for the iveo motor."""
    return {IVEO: {"opening": seconds, "closing": seconds, "position": position}}


async def test_order_of_the_lock() -> None:
    """The most urgent waiter is next, and the oldest one among equals."""
    lock = PriorityLock()
    order: list[str] = []

    async def use(name: str, priority: Priority) -> None:
        async with lock.hold(priority):
            order.append(name)
            await asyncio.sleep(0)

    async with lock.hold(Priority.POLL):
        tasks = [
            asyncio.create_task(use(name, priority))
            for name, priority in (
                ("poll 1", Priority.POLL),
                ("command 1", Priority.COMMAND),
                ("poll 2", Priority.POLL),
                ("command 2", Priority.COMMAND),
                ("stop 1", Priority.STOP),
                ("stop 2", Priority.STOP),
            )
        ]
        await asyncio.sleep(0)
        assert order == []
    await asyncio.wait_for(asyncio.gather(*tasks), 1)
    assert order == ["stop 1", "stop 2", "command 1", "command 2", "poll 1", "poll 2"]


@pytest.mark.parametrize("moment", ["waiting", "at the release", "handed over"])
async def test_cancelled_waiter(moment: str) -> None:
    """A cancelled waiter leaves nothing behind, and the next one gets the lock."""
    lock = PriorityLock()
    order: list[str] = []

    async def use(name: str, priority: Priority) -> None:
        async with lock.hold(priority):
            order.append(name)

    async with lock.hold(Priority.COMMAND):
        stop = asyncio.create_task(use("stop", Priority.STOP))
        move = asyncio.create_task(use("move", Priority.COMMAND))
        await asyncio.sleep(0)
        if moment == "waiting":
            stop.cancel()
            await asyncio.sleep(0)
        elif moment == "at the release":
            stop.cancel()
    if moment == "handed over":
        stop.cancel()
    await asyncio.wait_for(asyncio.gather(stop, move, return_exceptions=True), 1)
    assert stop.cancelled()
    assert order == ["move"]
    assert lock._waiters == []
    async with asyncio.timeout(1), lock.hold(Priority.POLL):
        pass


@pytest.mark.parametrize("cancelled", [1, 2, 3])
async def test_cancelled_right_after_the_handover(cancelled: int) -> None:
    """The lock is passed on exactly once, and there is never a second holder."""
    lock = PriorityLock()
    order: list[str] = []
    holders = most_holders = 0

    async def use(name: str, priority: Priority) -> None:
        nonlocal holders, most_holders
        async with lock.hold(priority):
            holders += 1
            most_holders = max(most_holders, holders)
            order.append(name)
            await asyncio.sleep(0.01)
            holders -= 1

    async with lock.hold(Priority.COMMAND):
        stops = [
            asyncio.create_task(use(f"stop {number}", Priority.STOP))
            for number in range(3)
        ]
        moves = [
            asyncio.create_task(use(f"move {number}", Priority.COMMAND))
            for number in range(2)
        ]
        await asyncio.sleep(0)
        first = min(lock._waiters, key=lambda waiter: waiter.priority)
    # The first stop has got the lock, but its task has not resumed yet
    assert first.handed_over
    assert first.turn.done()
    assert first not in lock._waiters
    for stop in stops[:cancelled]:
        stop.cancel()
    late = asyncio.create_task(use("late", Priority.STOP))
    await asyncio.wait_for(
        asyncio.gather(*stops, *moves, late, return_exceptions=True), 1
    )
    assert [stop.cancelled() for stop in stops] == [n < cancelled for n in range(3)]
    assert sorted(order) == sorted(
        [*(f"stop {n}" for n in range(cancelled, 3)), "move 0", "move 1", "late"]
    )
    assert most_holders == 1
    assert lock._waiters == []
    assert not lock._locked


async def test_lock_is_released_after_an_error() -> None:
    """An error of the holder does not block the others."""
    lock = PriorityLock()
    with pytest.raises(ValueError, match="broken"):
        async with lock.hold(Priority.STOP):
            raise ValueError("broken")
    async with asyncio.timeout(1), lock.hold(Priority.POLL):
        pass


async def keep_busy(hass: HomeAssistant, gateway: Gateway, entry: Any) -> asyncio.Task:
    """Let the server work on a query, so that everything else has to wait."""
    gateway.delay = 0.1
    task = hass.async_create_task(entry.runtime_data.client.async_get_states())
    await asyncio.sleep(0.02)
    return task


async def start(
    hass: HomeAssistant, service: str, entity: str, **data: Any
) -> asyncio.Task:
    """Call a service, and return while its command waits."""
    task = hass.async_create_task(call(hass, service, entity, **data))
    await asyncio.sleep(0.01)
    return task


async def test_stop_goes_first(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A stop overtakes waiting movements and updates, one request at a time."""
    entry = await setup()
    gateway.requests.clear()
    busy = await keep_busy(hass, gateway, entry)
    poll = hass.async_create_task(entry.runtime_data.client.async_get_states())
    move = await start(hass, "cover.open_cover", entity_id("cover", "cm_0000006e"))
    await call(hass, "cover.stop_cover", entity_id("cover", LEFT))
    await asyncio.gather(busy, poll, move)
    assert gateway.commands == [("01", "stop", None), ("03", "moveUp", None)]
    assert gateway.requests == ["GetStates", "command", "command", "GetStates"]
    assert gateway.most_at_once == 1


@pytest.mark.parametrize(
    ("older", "newer", "sid", "service", "command"),
    [
        (LEFT, LEFT, "01", "stop_cover", "stop"),
        (LEFT, LEFT, "01", "open_cover", "moveUp"),
        (IVEO, IVEO, "04", "stop_cover", "stop"),
        (IVEO, IVEO, "04", "open_cover", "moveUp"),
        (LEFT, GROUP, "10", "stop_cover", "stop"),
        (LEFT, GROUP, "10", "open_cover", "moveUp"),
        # The group would move the member again, right after its stop
        (GROUP, LEFT, "01", "stop_cover", "stop"),
    ],
)
async def test_newer_command_replaces_a_waiting_one(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    older: str,
    newer: str,
    sid: str,
    service: str,
    command: str,
) -> None:
    """The older movement is never sent, also if a group and its member overlap."""
    entry = await setup()
    busy = await keep_busy(hass, gateway, entry)
    old = await start(hass, "cover.close_cover", entity_id("cover", older))
    await call(hass, f"cover.{service}", entity_id("cover", newer))
    with pytest.raises(HomeAssistantError, match="replaced"):
        await old
    await busy
    assert gateway.commands == [(sid, command, None)]


@pytest.mark.parametrize("service", ["stop_cover", "open_cover"])
async def test_group_stop_is_never_lost(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find, service: str
) -> None:
    """A newer command for one member must not let the others run on."""
    entry = await setup()
    busy = await keep_busy(hass, gateway, entry)
    stop = await start(hass, "cover.stop_cover", entity_id("cover", GROUP))
    await call(hass, f"cover.{service}", entity_id("cover", LEFT))
    await asyncio.gather(busy, stop)
    command = {"stop_cover": "stop", "open_cover": "moveUp"}[service]
    assert gateway.commands == [("10", "stop", None), ("01", command, None)]


async def test_group_moves_although_a_member_goes_elsewhere(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The group closes, and then the member goes to its own position."""
    entry = await setup()
    busy = await keep_busy(hass, gateway, entry)
    group = await start(hass, "cover.close_cover", entity_id("cover", GROUP))
    await call(hass, "cover.set_cover_position", entity_id("cover", LEFT), position=50)
    await asyncio.gather(busy, group)
    assert gateway.commands == [("10", "moveDown", None), ("01", "moveTo", 50)]


async def test_iveo_group_and_position_of_a_member(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """All covers close, and one of them stops at its own position."""
    gateway.devices["04"]["group"] = "11"
    gateway.devices["11"] = {
        "type": "SGROUP",
        "sid": "11",
        "adr": "0000000A",
        "sys": "IV",
        "deviceType": "02",
        "name": "QWxsZQ==",
    }
    entry = await setup(travel(100))
    cover, group = (entity_id("cover", key) for key in (IVEO, "group_iv_0000000a"))
    busy = await keep_busy(hass, gateway, entry)
    old = await start(hass, "cover.close_cover", group)
    await call(hass, "cover.set_cover_position", cover, position=40)
    await asyncio.gather(busy, old)
    gateway.delay = 0
    await asyncio.sleep(1)
    commands = [
        ("11", "moveDown", None),
        ("04", "moveDown", None),
        ("04", "stop", None),
    ]
    assert gateway.commands == commands
    assert position_of(hass, cover) == pytest.approx(40, abs=2)


@pytest.mark.parametrize("service", ["close_cover", "stop_cover"])
@pytest.mark.parametrize(
    ("older", "newer"), [(LEFT, GROUP), (LEFT, LEFT), (IVEO, IVEO), (GROUP, GROUP)]
)
async def test_same_command_twice_is_no_error(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    older: str,
    newer: str,
    service: str,
) -> None:
    """Nobody has to see an error if both commands want the same."""
    entry = await setup()
    busy = await keep_busy(hass, gateway, entry)
    old = await start(hass, f"cover.{service}", entity_id("cover", older))
    await call(hass, f"cover.{service}", entity_id("cover", newer))
    await asyncio.gather(busy, old)
    command = {"stop_cover": "stop", "close_cover": "moveDown"}[service]
    assert [name for _, name, _ in gateway.commands] == [command] * 2


@pytest.mark.parametrize("service", ["open_cover", "close_cover", "stop_cover"])
@pytest.mark.parametrize("group_first", [True, False])
async def test_group_and_members_in_one_action(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    service: str,
    group_first: bool,
) -> None:
    """An action for a whole area does not fail because its parts overlap."""
    await setup()
    gateway.delay = 0.05
    members = [entity_id("cover", key) for key in (LEFT, "cm_0000006e")]
    group = [entity_id("cover", GROUP)]
    targets = [*group, *members] if group_first else [*members, *group]
    await hass.services.async_call(
        "cover", service, {"entity_id": targets}, blocking=True
    )
    assert "10" in {sid for sid, _, _ in gateway.commands}


async def test_own_queue_does_not_count_as_a_busy_server(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A query that lets commands go first is not slow because of the server."""
    monkeypatch.setattr(f"{COORDINATOR}.SLOW_ANSWER", 0.25)
    coordinator = (await setup()).runtime_data
    gateway.delay = 0.1
    keys = LEFT, "cm_0000006e", "cm_0000006f", "cm_00000070"
    moves = [
        await start(hass, "cover.open_cover", entity_id("cover", key)) for key in keys
    ]
    await coordinator.async_refresh()
    await asyncio.gather(*moves)
    assert not coordinator.is_busy


async def test_replaced_command_changes_nothing(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The cover does not pretend to follow a command that was not sent."""
    entry = await setup(travel(100))
    cover = entity_id("cover", IVEO)
    busy = await keep_busy(hass, gateway, entry)
    old = await start(hass, "cover.set_cover_position", cover, position=40)
    await call(hass, "cover.stop_cover", cover)
    with pytest.raises(HomeAssistantError, match="replaced"):
        await old
    await busy
    assert (position_of(hass, cover), state_of(hass, cover).state) == (100, "open")
    await asyncio.sleep(0.8)
    assert gateway.commands == [("04", "stop", None)]


async def test_replaced_command_requests_no_refresh(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the newer command fetches the state, because the older was not sent."""
    entry = await setup()
    coordinator = entry.runtime_data
    # Without the debouncer, which would merge the refreshes of both commands
    monkeypatch.setattr(
        coordinator, "async_request_refresh", coordinator.client.async_get_states
    )
    cover = entity_id("cover", LEFT)
    fast_until = coordinator._fast_until
    busy = await keep_busy(hass, gateway, entry)
    before = gateway.count("GetStates")
    old = await start(hass, "cover.close_cover", cover)
    new = await start(hass, "cover.open_cover", cover)
    with pytest.raises(HomeAssistantError, match="replaced"):
        await old
    assert coordinator._fast_until == fast_until
    await asyncio.gather(busy, new)
    assert gateway.commands == [("01", "moveUp", None)]
    assert gateway.count("GetStates") == before + 1


async def test_stop_replaces_a_repeated_command(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rejected movement is not repeated after a stop."""
    monkeypatch.setattr(f"{COORDINATOR}.REPEAT_DELAY", 0.2)
    await setup()
    cover = entity_id("cover", LEFT)
    gateway.reject_next = 1
    old = hass.async_create_task(call(hass, "cover.close_cover", cover))
    await asyncio.sleep(0.1)
    await call(hass, "cover.stop_cover", cover)
    with pytest.raises(HomeAssistantError):
        await old
    assert gateway.commands == [("01", "stop", None)]


async def test_other_commands_are_not_replaced(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A movement and the automatic mode do not exclude each other."""
    entry = await setup()
    automatic = entity_id("switch", f"{LEFT}_automatic")
    busy = await keep_busy(hass, gateway, entry)
    move = await start(hass, "cover.close_cover", entity_id("cover", LEFT))
    await call(hass, "switch.turn_off", automatic)
    await asyncio.gather(busy, move)
    assert gateway.commands == [("01", "moveDown", None), ("01", "manu", None)]


async def test_waiting_steps_add_up(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A second step does not replace the first one, but a stop replaces both."""
    entry = await setup()
    blind = entity_id("cover", "cm_00000070")
    busy = await keep_busy(hass, gateway, entry)
    steps = [await start(hass, "cover.open_cover_tilt", blind) for _ in range(2)]
    await asyncio.gather(busy, *steps)
    assert gateway.commands == [("07", "stepUp", None)] * 2
    gateway.commands.clear()
    busy = await keep_busy(hass, gateway, entry)
    steps = [await start(hass, "cover.open_cover_tilt", blind) for _ in range(2)]
    await call(hass, "cover.stop_cover", blind)
    results = await asyncio.gather(*steps, return_exceptions=True)
    await busy
    assert [type(result) for result in results] == [HomeAssistantError] * 2
    assert gateway.commands == [("07", "stop", None)]


async def test_cancelled_command_is_not_sent(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A command that is cancelled while it waits does not block the next one."""
    entry = await setup()
    cover = entity_id("cover", LEFT)
    busy = await keep_busy(hass, gateway, entry)
    old = await start(hass, "cover.close_cover", cover)
    old.cancel()
    with pytest.raises(asyncio.CancelledError):
        await old
    await asyncio.wait_for(call(hass, "cover.open_cover", cover), 2)
    await busy
    assert gateway.commands == [("01", "moveUp", None)]


async def test_newer_switch_command_replaces_a_waiting_one(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A plug that is turned off right after "on" is never turned on."""
    entry = await setup()
    plug = entity_id("switch", "cm_007fe604")
    busy = await keep_busy(hass, gateway, entry)
    old = await start(hass, "switch.turn_on", plug)
    await call(hass, "switch.turn_off", plug)
    with pytest.raises(HomeAssistantError, match="replaced"):
        await old
    await busy
    assert gateway.commands == [("02", "off", None)]


async def test_rejected_switch_does_not_hold_up_the_others(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Another plug switches while a rejected command waits for its repetition."""
    await setup()
    gateway.reject_next = 1
    with patch(f"{COORDINATOR}.REPEAT_DELAY", 0.3):
        rejected = await start(
            hass, "switch.turn_on", entity_id("switch", "cm_007fe604")
        )
        await asyncio.sleep(0.1)
        await call(hass, "switch.turn_off", entity_id("switch", "cm_00000071"))
        await rejected
    assert gateway.commands == [("08", "off", None), ("02", "on", None)]


async def test_update_before_a_waiting_command_is_not_lost(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The expected movement starts at the newest position, not at an older one."""
    coordinator = (await setup()).runtime_data
    cover = entity_id("cover", LEFT)
    assert position_of(hass, cover) == 100
    gateway.devices["01"]["states"]["position"] = "60"
    gateway.delay = 0.1
    update = hass.async_create_task(coordinator.async_refresh())
    await asyncio.sleep(0.02)
    with patch.object(coordinator, "async_request_refresh"):
        await call(hass, "cover.close_cover", cover)
    await update
    assert state_of(hass, cover).state == "closing"
    assert position_of(hass, cover) == 40


async def test_planned_stop_survives_two_lost_commands(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If one command is replaced and the newer one fails, the old target counts."""
    entry = await setup(travel(100))
    cover = entity_id("cover", IVEO)
    await call(hass, "cover.set_cover_position", cover, position=40)
    busy = await keep_busy(hass, gateway, entry)
    gateway.mode = "http_500"
    old = await start(hass, "cover.open_cover", cover)
    with pytest.raises(HomeAssistantError, match="HTTP 500"):
        await call(hass, "cover.stop_cover", cover)
    with pytest.raises(HomeAssistantError, match="replaced"):
        await old
    with pytest.raises(SelveResponseError):
        await busy
    gateway.mode, gateway.delay = None, 0
    await asyncio.sleep(0.8)
    assert gateway.commands == [("04", "moveDown", None), ("04", "stop", None)]
    assert position_of(hass, cover) == 40


@pytest.mark.parametrize("delay", ["delay", "answer_delay"])
async def test_slow_answers_do_not_move_the_target(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find, delay: str
) -> None:
    """The motor runs for the calculated time, although every answer takes a while."""
    await setup(travel(100, 4))
    cover = entity_id("cover", IVEO)
    setattr(gateway, delay, 0.4)
    await call(hass, "cover.set_cover_position", cover, position=40)
    await asyncio.sleep(3)
    assert [command for _, command, _ in gateway.commands] == ["moveDown", "stop"]
    started, stopped = gateway.command_times
    assert stopped - started == pytest.approx(2.4, abs=0.1)
    assert position_of(hass, cover) == 40


async def test_busy_server_at_the_start(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A very slow answer is no reason to stop much too early."""
    await setup(travel(100, 4))
    cover = entity_id("cover", IVEO)
    gateway.delay = 1.5
    await call(hass, "cover.set_cover_position", cover, position=40)
    gateway.delay = 0
    await asyncio.sleep(3)
    started, stopped = gateway.command_times
    assert stopped - started == pytest.approx(2.4 - 0.5, abs=0.1)
    # The motor is not at its target, and Home Assistant knows it
    expected = 100 - (stopped - started) / 4 * 100
    assert position_of(hass, cover) == pytest.approx(expected, abs=3)


async def test_dropped_connection_does_not_shorten_the_movement(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The motor starts with the repetition, so only its answer time counts."""
    await setup(travel(100, 4))
    cover = entity_id("cover", IVEO)
    original = gateway._answer

    async def slow_to_drop(name: str, request: Any) -> Any:
        if gateway.drop_next:
            await asyncio.sleep(0.4)
        return await original(name, request)

    gateway._answer = slow_to_drop  # type: ignore[method-assign]
    gateway.drop_next = 1
    await call(hass, "cover.set_cover_position", cover, position=40)
    await asyncio.sleep(3)
    started, stopped = gateway.command_times
    assert stopped - started == pytest.approx(2.4, abs=0.1)
    assert position_of(hass, cover) == 40


async def test_very_short_movement(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If the answer takes longer than the movement, the stop is sent at once."""
    await setup(travel(100, 4))
    cover = entity_id("cover", IVEO)
    gateway.answer_delay = 0.4
    await call(hass, "cover.set_cover_position", cover, position=95)
    await asyncio.sleep(1.2)
    assert [command for _, command, _ in gateway.commands] == ["moveDown", "stop"]
    started, stopped = gateway.command_times
    assert stopped - started == pytest.approx(0.4, abs=0.1)
    # The motor has run for as long as two answers have overlapped the movement
    assert position_of(hass, cover) == pytest.approx(90, abs=3)


async def test_waiting_command_does_not_shorten_the_movement(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Only the time of the answer counts, not the time in the queue."""
    entry = await setup(travel(100, 4))
    cover = entity_id("cover", IVEO)
    gateway.delay = 0.6
    update = hass.async_create_task(entry.runtime_data.async_refresh())
    await asyncio.sleep(0.1)
    gateway.delay = 0
    await call(hass, "cover.set_cover_position", cover, position=40)
    await update
    await asyncio.sleep(3)
    started, stopped = gateway.command_times
    assert stopped - started == pytest.approx(2.4, abs=0.1)
    assert position_of(hass, cover) == 40


async def test_update_waits_for_a_planned_stop(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The server is not busy with a query at the moment of the stop."""
    entry = await setup(travel(100))
    cover = entity_id("cover", IVEO)
    gateway.requests.clear()
    await call(hass, "cover.set_cover_position", cover, position=40)
    await asyncio.wait_for(entry.runtime_data.async_refresh(), 2)
    assert gateway.requests == ["command", "command", "GetStates"]
    assert [command for _, command, _ in gateway.commands] == ["moveDown", "stop"]
    assert position_of(hass, cover) == 40


async def test_second_query_of_an_update_waits_as_well(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The stop comes closer while the server answers the first query."""
    entry = await setup(travel(100, 4))
    cover = entity_id("cover", IVEO)
    gateway.requests.clear()
    await call(hass, "cover.set_cover_position", cover, position=40)
    entry.runtime_data._info_expires = 0
    original = gateway._result

    async def slow_info(name: str, request: Any) -> Any:
        if name == "info":
            await asyncio.sleep(0.7)
        return await original(name, request)

    gateway._result = slow_info  # type: ignore[method-assign]
    await asyncio.wait_for(entry.runtime_data.async_refresh(), 6)
    assert gateway.requests == ["command", "info", "command", "GetStates"]
    assert position_of(hass, cover) == 40


async def test_update_does_not_wait_for_a_distant_stop(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """There is enough time for a query before the stop."""
    entry = await setup(travel(100, 20))
    cover = entity_id("cover", IVEO)
    gateway.requests.clear()
    await call(hass, "cover.set_cover_position", cover, position=40)
    await asyncio.wait_for(entry.runtime_data.async_refresh(), 1)
    assert gateway.requests == ["command", "GetStates"]
    await call(hass, "cover.stop_cover", cover)


async def test_update_goes_on_when_the_stop_is_cancelled(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Another command ends the waiting right away."""
    entry = await setup(travel(100, 3))
    cover = entity_id("cover", IVEO)
    await call(hass, "cover.set_cover_position", cover, position=40)
    before = gateway.count("GetStates")
    update = hass.async_create_task(entry.runtime_data.async_refresh())
    await asyncio.sleep(0.1)
    assert gateway.count("GetStates") == before
    await call(hass, "cover.stop_cover", cover)
    await asyncio.wait_for(update, 0.5)
    assert gateway.count("GetStates") == before + 1


@pytest.mark.parametrize(
    ("constant", "due"), [("STOP_MARGIN", 0.0), ("MAX_UPDATE_DELAY", 1.5)]
)
async def test_update_does_not_wait_forever(
    setup: Setup, monkeypatch: pytest.MonkeyPatch, constant: str, due: float
) -> None:
    """A stop that never comes, or that comes late, holds up no update."""
    coordinator = (await setup()).runtime_data
    monkeypatch.setattr(f"{COORDINATOR}.{constant}", 0.1)
    coordinator.async_plan_stop("x", due)
    started = monotonic()
    await asyncio.wait_for(coordinator.async_refresh(), 1)
    assert monotonic() - started > 0.05
    assert coordinator.last_update_success


async def test_cancelled_update_while_it_waits(setup: Setup) -> None:
    """A cancelled update ends at once, and the next one works."""
    coordinator = (await setup()).runtime_data
    plan_id = coordinator.async_plan_stop("x", 1.5)
    waiting = asyncio.create_task(coordinator._async_let_stops_pass(monotonic() + 5))
    await asyncio.sleep(0.01)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    coordinator.async_forget_stop("x", plan_id)
    await asyncio.wait_for(coordinator.async_refresh(), 1)
    assert coordinator.last_update_success


async def test_old_stop_does_not_remove_a_newer_plan(setup: Setup) -> None:
    """Only the stop that was planned last can end the waiting."""
    coordinator = (await setup()).runtime_data
    old = coordinator.async_plan_stop("x", 1.5)
    new = coordinator.async_plan_stop("x", 1.5)
    assert old != new
    waiting = asyncio.create_task(coordinator._async_let_stops_pass(monotonic() + 5))
    await asyncio.sleep(0.01)
    coordinator.async_forget_stop("x", old)
    await asyncio.sleep(0.01)
    assert not waiting.done()
    coordinator.async_forget_stop("x", new)
    await asyncio.wait_for(waiting, 0.5)


async def test_stop_that_ends_during_the_check(setup: Setup) -> None:
    """The update notices a stop that ends just before it starts to wait."""
    coordinator = (await setup()).runtime_data

    class EndsDuringCheck(dict[str, tuple[int, float]]):
        """Planned stops of which one ends right after they were read."""

        def values(self) -> Any:
            stops = list(super().values())
            coordinator.async_forget_stop("x", plan_id)
            return stops

    coordinator._planned_stops = EndsDuringCheck()
    plan_id = coordinator.async_plan_stop("x", 1.5)
    await asyncio.wait_for(coordinator._async_let_stops_pass(monotonic() + 5), 0.5)


@pytest.mark.parametrize(
    ("rejected", "sent"),
    [(0, ["moveDown", "movetoP2"]), (1, ["moveDown", "stop"])],
)
async def test_planned_stop_during_a_newer_command(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    rejected: int,
    sent: list[str],
) -> None:
    """The stop is dropped if the server is told to move the motor elsewhere.

    If the server refuses that, the motor is still on its old way.
    """
    coordinator = (await setup(travel(100))).runtime_data
    cover = entity_id("cover", IVEO)
    await call(hass, "cover.set_cover_position", cover, position=40)
    await asyncio.sleep(0.4)
    gateway.delay, gateway.reject_next = 0.4, rejected

    async def move() -> None:
        """Move the motor without its cover, which would cancel the stop first."""
        device = coordinator.data.devices[IVEO]
        await coordinator.async_send_command(device, "movetoP2")
        coordinator.async_forget_position(IVEO)

    results = await asyncio.gather(move(), return_exceptions=True)
    gateway.delay = 0
    await asyncio.sleep(0.6)
    assert [type(result) for result in results] == [
        HomeAssistantError if rejected else type(None)
    ]
    assert [command for _, command, _ in gateway.commands] == sent
    assert (position_of(hass, cover) is None) is not bool(rejected)


async def test_cancelled_command_restores_the_planned_stop(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The motor is still on its old way, and stops there after the remaining time."""
    entry = await setup(travel(100))
    cover = entity_id("cover", IVEO)
    await call(hass, "cover.set_cover_position", cover, position=40)
    busy = await keep_busy(hass, gateway, entry)
    old = await start(hass, "cover.open_cover", cover)
    old.cancel()
    with pytest.raises(asyncio.CancelledError):
        await old
    await busy
    gateway.delay = 0
    assert gateway.commands == [("04", "moveDown", None)]
    await asyncio.sleep(0.8)
    assert gateway.commands == [("04", "moveDown", None), ("04", "stop", None)]
    assert position_of(hass, cover) == 40


async def test_cancelled_command_after_a_newer_one(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The planned stop does not come back if another movement has replaced it."""
    entry = await setup(travel(100))
    cover = entity_id("cover", IVEO)
    await call(hass, "cover.set_cover_position", cover, position=40)
    busy = await keep_busy(hass, gateway, entry)
    old = await start(hass, "cover.close_cover", cover)
    new = await start(hass, "cover.open_cover", cover)
    old.cancel()
    with pytest.raises(asyncio.CancelledError):
        await old
    await asyncio.gather(busy, new)
    await asyncio.sleep(1.2)
    assert gateway.commands == [("04", "moveDown", None), ("04", "moveUp", None)]
    assert position_of(hass, cover) == 100


async def test_command_that_is_cancelled_on_its_way(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The server may have got it, so the old stop must not hit its movement."""
    await setup(travel(100))
    cover = entity_id("cover", IVEO)
    await call(hass, "cover.set_cover_position", cover, position=40)
    gateway.delay = 0.2
    move = await start(hass, "cover.open_cover", cover)
    await asyncio.sleep(0.1)
    assert gateway.count("command") == 2
    move.cancel()
    with pytest.raises(asyncio.CancelledError):
        await move
    gateway.delay = 0
    await asyncio.sleep(0.9)
    assert gateway.count("command") == 2
    assert position_of(hass, cover) is None


async def test_cancelled_command_while_the_planned_stop_is_sent(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The stop on its way ends the movement, so there is no second one."""
    await setup(travel(100))
    cover = entity_id("cover", IVEO)
    await call(hass, "cover.set_cover_position", cover, position=40)
    await asyncio.sleep(0.4)
    gateway.delay = 0.4
    await asyncio.sleep(0.35)
    move = await start(hass, "cover.open_cover", cover)
    move.cancel()
    with pytest.raises(asyncio.CancelledError):
        await move
    await asyncio.sleep(0.6)
    assert gateway.commands == [("04", "moveDown", None), ("04", "stop", None)]
    assert position_of(hass, cover) is not None
    assert state_of(hass, cover).state not in ("opening", "closing")


async def test_unloading_does_not_restore_the_planned_stop(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The motor is stopped right away instead, before the command that waits."""
    entry = await setup(travel(100))
    coordinator = entry.runtime_data
    cover = entity_id("cover", IVEO)
    await call(hass, "cover.set_cover_position", cover, position=40)
    gateway.delay = 0.4
    busy = hass.async_create_task(coordinator.client.async_get_states())
    await asyncio.sleep(0.02)
    old = await start(hass, "cover.open_cover", cover)
    assert await hass.config_entries.async_unload(entry.entry_id)
    old.cancel()
    with pytest.raises(asyncio.CancelledError):
        await old
    await busy
    await asyncio.sleep(0.6)
    # The server may have got the other command before it was cancelled
    assert gateway.commands[:2] == [("04", "moveDown", None), ("04", "stop", None)]
    assert [name for _, name, _ in gateway.commands].count("stop") == 1
    assert coordinator._planned_stops == {}
    assert coordinator.estimator(IVEO).position(monotonic()) is None


@pytest.mark.parametrize(
    ("begin", "target", "delay", "position"),
    [(100, 50, 0.2, 30), (0, 50, 0.2, 70), (100, 10, 0.3, 0), (0, 90, 0.3, 100)],
)
async def test_late_stop(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    begin: int,
    target: int,
    delay: float,
    position: int,
) -> None:
    """If the stop takes long, the position is where the motor really is."""
    await setup(travel(begin))
    cover = entity_id("cover", IVEO)
    await call(hass, "cover.set_cover_position", cover, position=target)
    gateway.delay = delay
    await asyncio.sleep(1.5)
    assert gateway.commands[-1] == ("04", "stop", None)
    tolerance = 0 if position in (0, 100) else 10
    assert position_of(hass, cover) == pytest.approx(position, abs=tolerance)


async def test_quick_switches_one_at_a_time(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Many commands at once reach the server one after another, and in order."""
    entry = await setup()
    keys = ("cm_007fe604", "cm_00000071", "cm_0000006d_automatic")
    plugs = [entity_id("switch", key) for key in keys]
    gateway.commands.clear()
    gateway.most_at_once = 0
    busy = await keep_busy(hass, gateway, entry)
    tasks = [
        await start(hass, f"switch.turn_{state}", plug)
        for plug, state in zip(plugs, ("on", "off", "off"), strict=True)
    ]
    await asyncio.gather(busy, *tasks)
    assert gateway.commands == [
        ("02", "on", None),
        ("08", "off", None),
        ("01", "manu", None),
    ]
    assert gateway.most_at_once == 1


async def test_only_the_last_of_quick_switches_counts(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Those that are replaced fail, and the state is that of the last one."""
    entry = await setup()
    plug = entity_id("switch", "cm_007fe604")
    busy = await keep_busy(hass, gateway, entry)
    tasks = [
        await start(hass, f"switch.turn_{state}", plug)
        for state in ("on", "off", "on", "off", "on")
    ]
    results = await asyncio.gather(busy, *tasks, return_exceptions=True)
    assert isinstance(results[2], HomeAssistantError)
    assert isinstance(results[4], HomeAssistantError)
    assert results[5] is None
    assert {command for command in gateway.commands} == {("02", "on", None)}
    assert state_of(hass, plug).state == "on"
    gateway.delay = 0
    await refresh(hass, entry)
    assert state_of(hass, plug).state == "on"


async def slow_update(
    hass: HomeAssistant, gateway: Gateway, entry: Any
) -> asyncio.Task[None]:
    """Start an update that has its states, but still asks for the names of devices."""
    for number in range(2):
        sid, address = f"2{number}", f"0000009{number}"
        gateway.devices[sid] = motor(sid, address, "5", "0")
    before = gateway.count("GetConfig")
    gateway.delay = 0.1
    task = hass.async_create_task(entry.runtime_data.async_refresh())
    # The states take 0.1 seconds, and then each of the two names
    await asyncio.sleep(0.15)
    assert gateway.count("GetConfig") == before + 1
    return task


async def test_command_during_an_update(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The states of the update are older than the command, and do not undo it."""
    entry = await setup()
    coordinator = entry.runtime_data
    plug = entity_id("switch", "cm_007fe604")
    cover = entity_id("cover", LEFT)
    with patch.object(coordinator, "async_request_refresh"):
        update = await slow_update(hass, gateway, entry)
        await asyncio.gather(
            call(hass, "switch.turn_on", plug), call(hass, "cover.close_cover", cover)
        )
        assert not update.done()
        await update
    assert state_of(hass, plug).state == "on"
    assert state_of(hass, cover).state == "closing"
    # The next update knows better, also if somebody else has switched it off
    gateway.delay = 0
    gateway.devices["02"]["states"]["state"] = "1"
    gateway.arrive()
    await refresh(hass, entry)
    assert state_of(hass, plug).state == "off"
    assert state_of(hass, cover).state == "closed"
    assert coordinator._expectations == []


async def test_several_commands_during_an_update(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The last command counts."""
    entry = await setup()
    plug = entity_id("switch", "cm_007fe604")
    device = entry.runtime_data.data.devices["cm_007fe604"]
    with patch.object(entry.runtime_data, "async_request_refresh"):
        update = await slow_update(hass, gateway, entry)
        for command, is_on in (("on", True), ("off", False), ("on", True)):
            await entry.runtime_data.async_send_command(device, command, is_on=is_on)
            assert state_of(hass, plug).state == command
        await update
    assert state_of(hass, plug).state == "on"


async def test_failed_command_during_an_update(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """It has changed nothing, so the states of the update are right."""
    entry = await setup()
    plug = entity_id("switch", "cm_007fe604")
    with patch.object(entry.runtime_data, "async_request_refresh"):
        update = await slow_update(hass, gateway, entry)
        gateway.reject_next = 1
        gateway.reject_code = "000001"
        with pytest.raises(HomeAssistantError):
            await call(hass, "switch.turn_on", plug)
        await update
    assert state_of(hass, plug).state == "off"
    assert entry.runtime_data._expectations == []


async def test_automatic_mode_keeps_newer_flags(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A message that arrives while the command waits does not disappear again."""
    entry = await setup()
    coordinator = entry.runtime_data
    automatic = entity_id("switch", f"{LEFT}_automatic")
    obstacle = entity_id("binary_sensor", f"{LEFT}_obstacle")
    assert state_of(hass, obstacle).state == "off"
    flags = gateway.devices["01"]["states"]["flags"]
    bit = DeviceFlags.OBSTACLE
    gateway.devices["01"]["states"]["flags"] = f"{int(flags, 16) | bit:04X}"
    gateway.delay = 0.1
    with patch.object(coordinator, "async_request_refresh"):
        update = hass.async_create_task(coordinator.async_refresh())
        await asyncio.sleep(0.02)
        await call(hass, "switch.turn_off", automatic)
        await update
    assert state_of(hass, automatic).state == "off"
    assert state_of(hass, obstacle).state == "on"


async def test_buttons_do_not_wait_for_each_other(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A rejected press holds up no other cover, and a newer one replaces it."""
    await setup()
    first, second = (entity_id("button", f"{LEFT}_go_position_{n}") for n in (1, 2))
    other = entity_id("button", "cm_0000006e_go_position_1")
    gateway.reject_next = 1
    with patch(f"{COORDINATOR}.REPEAT_DELAY", 0.3):
        rejected = await start(hass, "button.press", first)
        await asyncio.sleep(0.1)
        await call(hass, "button.press", other)
        await call(hass, "button.press", second)
        with pytest.raises(HomeAssistantError, match="replaced"):
            await rejected
    assert gateway.commands == [("03", "movetoP1", None), ("01", "movetoP2", None)]
