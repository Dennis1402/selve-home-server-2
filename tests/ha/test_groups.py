"""Test groups of iveo motors, whose positions are calculated.

The travel times are short, so the tests run in real time.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.selve_home_server.models import DeviceDetails
from homeassistant.components.cover import CoverEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from tests.gateway import Gateway

from .common import Find, Setup, call, position_of, refresh, state_of

FIRST, SECOND, GROUP = "iv_01", "iv_02", "group_iv_0000000a"


def times(position: int | None, seconds: float = 1.0) -> dict[str, Any]:
    """Return travel times and a position."""
    return {"opening": seconds, "closing": seconds, "position": position}


@pytest.fixture(autouse=True)
def group(gateway: Gateway) -> None:
    """Add a group of two iveo motors."""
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


def has_slider(hass: HomeAssistant, entity: str) -> bool:
    """Return True if the user can choose a position."""
    features = state_of(hass, entity).attributes["supported_features"]
    return bool(features & CoverEntityFeature.SET_POSITION)


async def test_group_follows_a_single_member(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """The group shows that a member moves, how far it is, and that it stops."""
    await setup({FIRST: times(100, 4.0), SECOND: times(100, 4.0)})
    cover, group = entity_id("cover", FIRST), entity_id("cover", GROUP)
    await call(hass, "cover.close_cover", cover)
    assert state_of(hass, group).state == "closing"
    await asyncio.sleep(2.3)
    # The member is about halfway, and the other one is still open
    assert 65 <= (position_of(hass, group) or 0) <= 90
    await call(hass, "cover.stop_cover", cover)
    assert state_of(hass, group).state == "open"


async def test_group_goes_to_a_position(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Each member is stopped on its own, because the ways differ.

    The machine that runs this can stand still for half a second. So the way is longer
    here, and the tolerance wider. The other tests check the exact position.
    """
    await setup({FIRST: times(100, 4.0), SECOND: times(0, 4.0)})
    covers = [entity_id("cover", key) for key in (FIRST, SECOND, GROUP)]
    assert has_slider(hass, covers[2])
    await call(hass, "cover.set_cover_position", covers[2], position=40)
    assert [state_of(hass, c).state for c in covers[:2]] == ["closing", "opening"]
    await asyncio.sleep(3.2)
    assert sorted(gateway.commands) == [
        ("04", "moveDown", None),
        ("04", "stop", None),
        ("09", "moveUp", None),
        ("09", "stop", None),
    ]
    assert [position_of(hass, c) for c in covers] == pytest.approx([40] * 3, abs=15)


@pytest.mark.parametrize(("position", "command"), [(0, "moveDown"), (100, "moveUp")])
async def test_group_goes_to_an_end_with_one_command(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    position: int,
    command: str,
) -> None:
    """No stop is needed there, so an unknown position does not matter either."""
    await setup({FIRST: times(50), SECOND: times(None)})
    group = entity_id("cover", GROUP)
    await call(hass, "cover.set_cover_position", group, position=position)
    await asyncio.sleep(1.2)
    assert gateway.commands == [("11", command, None)]
    assert position_of(hass, group) == position


async def test_group_with_an_unknown_position_does_not_move(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """It must not happen that only some of the members move."""
    await setup({FIRST: times(100), SECOND: times(None)})
    with pytest.raises(ServiceValidationError) as error:
        group = entity_id("cover", GROUP)
        await call(hass, "cover.set_cover_position", group, position=40)
    assert error.value.translation_key == "position_unknown"
    assert gateway.commands == []


async def test_group_reports_a_member_that_fails(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The other member still goes to its target, and is stopped there."""
    await setup({FIRST: times(100), SECOND: times(100)})
    gateway.reject_next = 1
    with pytest.raises(HomeAssistantError) as error:
        group = entity_id("cover", GROUP)
        await call(hass, "cover.set_cover_position", group, position=40)
    assert error.value.translation_key == "command_failed_down"
    await asyncio.sleep(0.8)
    commands = [command for _, command, _ in gateway.commands]
    assert commands == ["moveDown", "stop"]
    assert len({sid for sid, _, _ in gateway.commands}) == 1


async def test_group_gets_its_slider_with_the_last_travel_time(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """Without the travel times of a member, nobody could stop it."""
    await setup({FIRST: times(100), SECOND: {**times(100), "closing": 0}})
    group = entity_id("cover", GROUP)
    assert not has_slider(hass, group)
    number = entity_id("number", f"{SECOND}_closing_time")
    await call(hass, "number.set_value", number, value=20)
    assert has_slider(hass, group)


async def test_group_with_a_disabled_member_has_no_slider(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """A cover that is disabled cannot be stopped in time."""
    entry = await setup({FIRST: times(100), SECOND: times(100)})
    group = entity_id("cover", GROUP)
    assert has_slider(hass, group)
    er.async_get(hass).async_update_entity(
        entity_id("cover", SECOND), disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert not has_slider(hass, group)


async def make_awning(hass: HomeAssistant, entry: MockConfigEntry, *keys: str) -> None:
    """Tell the type of iveo motors, which the server does not know so far."""
    details = {key: DeviceDetails(profile=3) for key in keys}
    entry.runtime_data._details.update(details)
    await refresh(hass, entry)


async def test_group_of_shutter_and_awning_goes_to_a_position(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A mixed group counts like a shutter, so the awning goes the other way."""
    entry = await setup({FIRST: times(100), SECOND: times(0)})
    await make_awning(hass, entry, SECOND)
    shutter, awning, group = (entity_id("cover", k) for k in (FIRST, SECOND, GROUP))
    # Both are up
    assert position_of(hass, group) == 100
    await call(hass, "cover.set_cover_position", group, position=30)
    assert state_of(hass, group).state == "closing"
    await asyncio.sleep(1.1)
    assert sorted(gateway.commands) == [
        ("04", "moveDown", None),
        ("04", "stop", None),
        ("09", "moveDown", None),
        ("09", "stop", None),
    ]
    found = [position_of(hass, cover) for cover in (shutter, awning, group)]
    assert found == pytest.approx([30, 70, 30], abs=2)


async def test_group_of_awnings_goes_to_a_position(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """If all of them are awnings, the group counts like them."""
    entry = await setup({FIRST: times(0), SECOND: times(0)})
    await make_awning(hass, entry, FIRST, SECOND)
    covers = [entity_id("cover", key) for key in (FIRST, SECOND, GROUP)]
    await call(hass, "cover.set_cover_position", covers[2], position=30)
    assert {command for _, command, _ in gateway.commands} == {"moveDown"}
    await asyncio.sleep(0.8)
    assert [position_of(hass, c) for c in covers] == pytest.approx([30] * 3, abs=2)


async def test_inverted_positions_do_not_change_calculated_ones(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """They follow from the movement, for the group as well as for its members."""
    await setup(
        {FIRST: times(100), SECOND: times(100)}, options={"invert_position": True}
    )
    covers = [entity_id("cover", key) for key in (FIRST, SECOND, GROUP)]
    await call(hass, "cover.set_cover_position", covers[2], position=70)
    assert {command for _, command, _ in gateway.commands} == {"moveDown"}
    await asyncio.sleep(0.8)
    assert [position_of(hass, c) for c in covers] == pytest.approx([70] * 3, abs=2)


async def test_group_position_needs_all_members(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """The average of those that are known would be wrong."""
    await setup({FIRST: times(40), SECOND: times(None)})
    group = entity_id("cover", GROUP)
    assert position_of(hass, group) is None
    # The travel times are complete, so the slider is there all the same
    assert has_slider(hass, group)
    await call(hass, "cover.open_cover", entity_id("cover", SECOND))
    await asyncio.sleep(1.2)
    assert position_of(hass, group) == 70


async def test_stop_one_member_of_a_moving_group(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """It gets no second stop, and the other one still goes to the target."""
    await setup({FIRST: times(100, 3.0), SECOND: times(100, 3.0)})
    first, second, group = (entity_id("cover", k) for k in (FIRST, SECOND, GROUP))
    await call(hass, "cover.set_cover_position", group, position=50)
    await asyncio.sleep(0.6)
    await call(hass, "cover.stop_cover", first)
    stopped = position_of(hass, first)
    assert stopped is not None
    assert stopped > 60
    assert state_of(hass, second).state == state_of(hass, group).state == "closing"
    await asyncio.sleep(1.3)
    assert gateway.commands[2:] == [("04", "stop", None), ("09", "stop", None)]
    assert position_of(hass, first) == stopped
    assert position_of(hass, second) == pytest.approx(50, abs=2)
    assert position_of(hass, group) == pytest.approx((stopped + 50) / 2, abs=2)


async def test_stop_a_member_before_it_starts(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Its movement is never sent, and the action says so. The other one goes on."""
    entry = await setup({FIRST: times(100), SECOND: times(100)})
    first, second, group = (entity_id("cover", k) for k in (FIRST, SECOND, GROUP))
    gateway.delay = 0.1
    busy = hass.async_create_task(entry.runtime_data.client.async_get_states())
    await asyncio.sleep(0.02)
    move = hass.async_create_task(
        call(hass, "cover.set_cover_position", group, position=40)
    )
    await asyncio.sleep(0.02)
    await call(hass, "cover.stop_cover", first)
    with pytest.raises(HomeAssistantError, match="replaced"):
        await move
    await busy
    # The stop takes as long as the start, as the integration expects it
    await asyncio.sleep(1)
    assert gateway.commands == [
        ("04", "stop", None),
        ("09", "moveDown", None),
        ("09", "stop", None),
    ]
    assert position_of(hass, first) == 100
    assert position_of(hass, second) == pytest.approx(40, abs=3)


@pytest.mark.parametrize("group_first", [True, False])
async def test_group_and_members_in_one_action(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    group_first: bool,
) -> None:
    """An area contains both, and each member still gets only one stop."""
    await setup({FIRST: times(100, 3.0), SECOND: times(0, 3.0)})
    group, *members = [entity_id("cover", key) for key in (GROUP, FIRST, SECOND)]
    targets = [group, *members] if group_first else [*members, group]
    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"entity_id": targets, "position": 40},
        blocking=True,
    )
    await asyncio.sleep(2.5)
    assert [position_of(hass, c) for c in targets] == pytest.approx([40] * 3, abs=2)
    for sid, movement in (("04", "moveDown"), ("09", "moveUp")):
        sent = [command for number, command, _ in gateway.commands if number == sid]
        assert set(sent) == {movement, "stop"}
        assert sent.index("stop") == len(sent) - 1


async def test_unloading_during_the_start_of_a_group(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Every member that the server has started is stopped again."""
    entry = await setup({FIRST: times(100, 20.0), SECOND: times(100, 20.0)})
    gateway.answer_delay = 0.2
    group = entity_id("cover", GROUP)
    move = hass.async_create_task(
        call(hass, "cover.set_cover_position", group, position=40)
    )
    await asyncio.sleep(0.05)
    assert [command for _, command, _ in gateway.commands] == ["moveDown"]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await asyncio.gather(move, return_exceptions=True)
    await asyncio.sleep(0.5)
    sent = {
        sid: [command for number, command, _ in gateway.commands if number == sid]
        for sid in ("04", "09")
    }
    assert ["moveDown", "stop"] in sent.values()
    assert all(commands in ([], ["moveDown", "stop"]) for commands in sent.values())


async def test_unloading_drops_a_waiting_command_of_the_group(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """It would start the motor again after its stop."""
    entry = await setup({FIRST: times(100, 20.0), SECOND: times(100, 20.0)})
    first, group = entity_id("cover", FIRST), entity_id("cover", GROUP)
    await call(hass, "cover.set_cover_position", first, position=40)
    gateway.delay = 0.2
    busy = hass.async_create_task(entry.runtime_data.client.async_get_states())
    await asyncio.sleep(0.02)
    move = hass.async_create_task(call(hass, "cover.close_cover", group))
    await asyncio.sleep(0.02)
    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(HomeAssistantError, match="replaced"):
        await move
    await busy
    assert gateway.commands == [("04", "moveDown", None), ("04", "stop", None)]


async def test_member_that_is_disabled_on_its_way(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """The group loses its slider at once, and does not move forever."""
    await setup({FIRST: times(100), SECOND: times(0)})
    group = entity_id("cover", GROUP)
    await call(hass, "cover.close_cover", entity_id("cover", FIRST))
    assert state_of(hass, group).state == "closing"
    er.async_get(hass).async_update_entity(
        entity_id("cover", FIRST), disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert state_of(hass, group).state == "closed"
    assert not has_slider(hass, group)
