"""Test groups of iveo motors, whose positions are calculated.

The travel times are short, so the tests run in real time.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from homeassistant.components.cover import CoverEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from tests.gateway import Gateway

from .common import Find, Setup, call, position_of, state_of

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
    """Each member is stopped on its own, because the ways differ."""
    await setup({FIRST: times(100), SECOND: times(0)})
    covers = [entity_id("cover", key) for key in (FIRST, SECOND, GROUP)]
    assert has_slider(hass, covers[2])
    await call(hass, "cover.set_cover_position", covers[2], position=40)
    assert [state_of(hass, c).state for c in covers[:2]] == ["closing", "opening"]
    await asyncio.sleep(1)
    assert sorted(gateway.commands) == [
        ("04", "moveDown", None),
        ("04", "stop", None),
        ("09", "moveUp", None),
        ("09", "stop", None),
    ]
    assert [position_of(hass, c) for c in covers] == pytest.approx([40] * 3, abs=2)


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
    assert error.value.translation_key == "command_failed"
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
