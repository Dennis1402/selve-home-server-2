"""Test positions 1 and 2: where they go, and when they can be used."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from custom_components.selve_home_server.button import SelveButton
from custom_components.selve_home_server.const import DOMAIN
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import DATA_INSTANCES
from tests.gateway import MAC, Gateway

from .common import Find, Setup, call, position_of, refresh, state_of

TIMES: dict[str, Any] = {"opening": 20.0, "closing": 20.0, "position": 100}
SHUTTER = "cm_0000006d"
AWNING = "cm_0000006f"
BLIND = "cm_00000070"


def enable_save_buttons(hass: HomeAssistant, *devices: str) -> None:
    """Enable the buttons of commeo motors, which are disabled at first."""
    for device in devices:
        for slot in (1, 2):
            key = f"{device}_save_position_{slot}"
            er.async_get(hass).async_get_or_create(
                "button", DOMAIN, f"{MAC}_{key}", disabled_by=None
            )


async def test_unsaved_position_cannot_be_used(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Where Home Assistant manages positions, there is nothing to go to at first."""
    await setup({"iv_01": {**TIMES, "saved_position_1": 40}})
    first, second = (entity_id("button", f"iv_01_go_position_{n}") for n in (1, 2))
    assert state_of(hass, first).state == "unknown"
    assert state_of(hass, first).attributes["position"] == 40
    assert state_of(hass, second).state == "unavailable"
    await call(hass, "button.press", second)
    assert gateway.commands == []
    assert position_of(hass, entity_id("cover", "iv_01")) == 100


async def test_unsaved_position_never_reaches_the_motor(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Even a press that was already on its way does not move the motor."""
    await setup({"iv_01": TIMES})
    button = hass.data[DATA_INSTANCES]["button"].get_entity(
        entity_id("button", "iv_01_go_position_1")
    )
    assert isinstance(button, SelveButton)
    with pytest.raises(ServiceValidationError) as error:
        await button.async_press()
    assert error.value.translation_key == "position_not_saved"
    assert gateway.commands == []


async def test_saving_updates_everything_at_once(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The button and the number follow without waiting for the next update."""
    await setup({"iv_01": {**TIMES, "position": 30}})
    go = entity_id("button", "iv_01_go_position_1")
    number = entity_id("number", "iv_01_position_1")
    assert state_of(hass, number).state == "unknown"
    await call(hass, "button.press", entity_id("button", "iv_01_save_position_1"))
    assert float(state_of(hass, number).state) == 30
    assert state_of(hass, go).attributes["position"] == 30
    # A new value replaces the old one
    await call(hass, "number.set_value", number, value=65)
    assert float(state_of(hass, number).state) == 65
    assert state_of(hass, go).attributes["position"] == 65
    assert gateway.commands == []


async def test_position_without_driving_there_first(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A position that was only entered can be used, also after a reload."""
    entry = await setup({"iv_01": {**TIMES, "opening": 1.0, "closing": 1.0}})
    await call(
        hass, "number.set_value", entity_id("number", "iv_01_position_2"), value=50
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await call(hass, "button.press", entity_id("button", "iv_01_go_position_2"))
    await asyncio.sleep(0.8)
    assert position_of(hass, entity_id("cover", "iv_01")) == 50
    assert [command for _, command, _ in gateway.commands] == ["moveDown", "stop"]


async def test_save_with_unknown_position(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The user learns why nothing was saved, and the old value stays."""
    await setup({"iv_01": {**TIMES, "position": None, "saved_position_1": 40}})
    with pytest.raises(ServiceValidationError) as error:
        await call(hass, "button.press", entity_id("button", "iv_01_save_position_1"))
    assert error.value.translation_key == "position_unknown"
    assert float(state_of(hass, entity_id("number", "iv_01_position_1")).state) == 40
    assert gateway.commands == []


async def test_motor_position_without_travel_times(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Without travel times, only the motor knows its positions."""
    await setup()
    go = entity_id("button", "iv_01_go_position_1")
    number = entity_id("number", "iv_01_position_1")
    assert state_of(hass, go).state == "unknown"
    assert "position" not in state_of(hass, go).attributes
    assert state_of(hass, number).state == "unavailable"
    await call(hass, "button.press", go)
    assert gateway.commands == [("04", "movetoP1", None)]
    # As soon as both times are known, Home Assistant takes over
    for direction in ("opening", "closing"):
        time = entity_id("number", f"iv_01_{direction}_time")
        await call(hass, "number.set_value", time, value=20)
    assert state_of(hass, go).state == "unavailable"
    assert state_of(hass, number).state == "unknown"


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({}, {SHUTTER: 60, AWNING: 40, BLIND: 60}),
        ({"invert_position": True}, {SHUTTER: 40, AWNING: 60, BLIND: 40}),
    ],
)
async def test_commeo_shows_the_position_of_the_cover(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    options: dict[str, Any],
    expected: dict[str, int],
) -> None:
    """What was saved counts like the cover, also for awnings and when inverted."""
    for sid in ("01", "06", "07"):
        gateway.devices[sid]["states"]["position"] = "40"
    enable_save_buttons(hass, *expected)
    entry = await setup(options=options)
    for key, position in expected.items():
        sensor = entity_id("sensor", f"{key}_position_1")
        go = entity_id("button", f"{key}_go_position_1")
        assert position_of(hass, entity_id("cover", key)) == position
        assert state_of(hass, sensor).state == "unknown"
        # It may have been saved with a hand-held transmitter
        assert state_of(hass, go).state == "unknown"
        await call(hass, "button.press", entity_id("button", f"{key}_save_position_1"))
        assert int(state_of(hass, sensor).state) == position
        assert state_of(hass, go).attributes["position"] == position
    assert gateway.commands == [(sid, "saveP1", None) for sid in ("01", "06", "07")]
    # The motor stays the same if the user turns its scale around
    inverted = not options.get("invert_position", False)
    hass.config_entries.async_update_entry(entry, options={"invert_position": inverted})
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    for key, position in expected.items():
        sensor = entity_id("sensor", f"{key}_position_1")
        assert int(state_of(hass, sensor).state) == 100 - position


async def test_commeo_rejects_the_saving(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Home Assistant only remembers what the motor has saved."""
    enable_save_buttons(hass, BLIND)
    await setup()
    gateway.mode = "http_500"
    with pytest.raises(HomeAssistantError):
        await call(
            hass, "button.press", entity_id("button", f"{BLIND}_save_position_1")
        )
    assert state_of(hass, entity_id("sensor", f"{BLIND}_position_1")).state == "unknown"


@pytest.mark.parametrize("change", ["moving", "no_position"])
async def test_commeo_saves_at_an_unknown_place(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    change: str,
) -> None:
    """The old value is wrong after the motor has saved another place."""
    enable_save_buttons(hass, BLIND)
    entry = await setup()
    sensor = entity_id("sensor", f"{BLIND}_position_1")
    save = entity_id("button", f"{BLIND}_save_position_1")
    await call(hass, "button.press", save)
    assert state_of(hass, sensor).state == "70"
    states = gateway.devices["07"]["states"]
    states["run_state"] = "1"
    if change == "no_position":
        del states["position"]
    await refresh(hass, entry)
    await call(hass, "button.press", save)
    assert state_of(hass, sensor).state == "unknown"


async def test_calculated_commeo_uses_its_own_positions(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """What the motor has saved and what Home Assistant has saved do not mix."""
    enable_save_buttons(hass, SHUTTER)
    entry = await setup({SHUTTER: {**TIMES, "position": 20}})
    await call(hass, "button.press", entity_id("button", f"{SHUTTER}_save_position_1"))
    assert state_of(hass, entity_id("sensor", f"{SHUTTER}_position_1")).state == "100"
    hass.config_entries.async_update_entry(entry, options={"ignore_position": True})
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    unique_id = f"{MAC}_{SHUTTER}_position_1"
    assert registry.async_get_entity_id("sensor", DOMAIN, unique_id) is None
    go = entity_id("button", f"{SHUTTER}_go_position_1")
    assert state_of(hass, go).state == "unavailable"
    number = entity_id("number", f"{SHUTTER}_position_1")
    await call(hass, "number.set_value", number, value=30)
    gateway.commands.clear()
    await call(hass, "button.press", go)
    assert gateway.commands == [("01", "moveTo", 70)]
    # And back again
    hass.config_entries.async_update_entry(entry, options={})
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get_entity_id("number", DOMAIN, unique_id) is None
    assert state_of(hass, entity_id("sensor", f"{SHUTTER}_position_1")).state == "100"


async def test_one_entity_for_each_position(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """The device page shows each position once, in the right section."""
    await setup()
    registry = er.async_get(hass)
    for platform, other, key, category in (
        ("number", "sensor", "iv_01", EntityCategory.CONFIG),
        ("sensor", "number", SHUTTER, EntityCategory.DIAGNOSTIC),
    ):
        for slot in (1, 2):
            entity = registry.async_get(entity_id(platform, f"{key}_position_{slot}"))
            assert entity is not None
            assert entity.entity_category is category
            assert entity.disabled_by is None
            unique_id = f"{MAC}_{key}_position_{slot}"
            assert registry.async_get_entity_id(other, DOMAIN, unique_id) is None


async def test_buttons_are_ready_after_the_start(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """Buttons that need the cover do not wait for the next update."""
    await setup({"iv_01": {**TIMES, "saved_position_1": 40}})
    for key in ("learn_start", "go_position_1"):
        assert state_of(hass, entity_id("button", f"iv_01_{key}")).state == "unknown"


async def test_disabled_cover(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Without the cover, nobody can stop the motor at a saved position."""
    er.async_get(hass).async_get_or_create(
        "cover", DOMAIN, f"{MAC}_iv_01", disabled_by=er.RegistryEntryDisabler.USER
    )
    await setup({"iv_01": {**TIMES, "saved_position_1": 40}})
    for name in ("go", "save"):
        button = entity_id("button", f"iv_01_{name}_position_1")
        assert state_of(hass, button).state == "unavailable"
        await call(hass, "button.press", button)
    assert gateway.commands == []
