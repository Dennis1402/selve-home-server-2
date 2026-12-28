"""Test positions 1 and 2: where they go, and when they can be used."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

import pytest

from custom_components.selve_home_server.button import SelveButton
from custom_components.selve_home_server.const import DOMAIN
from custom_components.selve_home_server.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.selve_home_server.models import parse_gateway_info
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceNotSupported,
    ServiceValidationError,
)
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_component import DATA_INSTANCES
from homeassistant.util.file import WriteError
from tests.gateway import MAC, Gateway

from .common import Find, Setup, call, position_of, refresh, state_of

TIMES: dict[str, Any] = {"opening": 20.0, "closing": 20.0, "position": 100}
COORDINATOR = "custom_components.selve_home_server.coordinator"
STORE = "homeassistant.helpers.storage.Store"
SHUTTER = "cm_0000006d"
AWNING = "cm_0000006f"
BLIND = "cm_00000070"


def enable_motor_positions(hass: HomeAssistant, *devices: str) -> None:
    """Enable what is disabled at first, because commeo motors save by themselves."""
    for device in devices:
        for slot in (1, 2):
            for platform, key in (("button", "save_position"), ("sensor", "position")):
                er.async_get(hass).async_get_or_create(
                    platform, DOMAIN, f"{MAC}_{device}_{key}_{slot}", disabled_by=None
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
    enable_motor_positions(hass, *expected)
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
    enable_motor_positions(hass, BLIND)
    await setup()
    gateway.reject_next = 1
    gateway.reject_code = "000001"
    with pytest.raises(HomeAssistantError) as error:
        await call(
            hass, "button.press", entity_id("button", f"{BLIND}_save_position_1")
        )
    assert error.value.translation_key == "command_failed_save_position"
    assert state_of(hass, entity_id("sensor", f"{BLIND}_position_1")).state == "unknown"


@pytest.mark.parametrize("position", ["30", "100"])
@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"run_state": "1"}, "cover_moving"),
        ({"run_state": "1", "position": None}, "cover_moving"),
        ({"position": None}, "position_unknown"),
    ],
)
async def test_commeo_does_not_save_at_an_unknown_place(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
    position: str,
    change: dict[str, str | None],
    message: str,
) -> None:
    """The motor keeps its position, so the old value stays right, even if it is 0."""
    monkeypatch.setattr(f"{COORDINATOR}.MAX_POSITION_GAP", 0)
    states = gateway.devices["07"]["states"]
    states["position"] = position
    enable_motor_positions(hass, BLIND)
    entry = await setup()
    sensor = entity_id("sensor", f"{BLIND}_position_1")
    save = entity_id("button", f"{BLIND}_save_position_1")
    await call(hass, "button.press", save)
    saved = str(100 - int(position))
    assert state_of(hass, sensor).state == saved
    gateway.commands.clear()
    for key, value in change.items():
        if value is None:
            del states[key]
        else:
            states[key] = value
    await refresh(hass, entry)
    with pytest.raises(ServiceValidationError) as error:
        await call(hass, "button.press", save)
    assert error.value.translation_key == message
    assert gateway.commands == []
    assert state_of(hass, sensor).state == saved
    go = state_of(hass, entity_id("button", f"{BLIND}_go_position_1"))
    assert go.attributes["position"] == int(saved)


async def test_save_while_moving(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """A calculated position that changes every moment is not saved either."""
    await setup({"iv_01": {**TIMES, "saved_position_1": 0}})
    cover = entity_id("cover", "iv_01")
    await call(hass, "cover.close_cover", cover)
    save = entity_id("button", "iv_01_save_position_1")
    with pytest.raises(ServiceValidationError) as error:
        await call(hass, "button.press", save)
    assert error.value.translation_key == "cover_moving"
    number = entity_id("number", "iv_01_position_1")
    assert float(state_of(hass, number).state) == 0
    await call(hass, "cover.stop_cover", cover)
    await call(hass, "button.press", save)
    assert float(state_of(hass, number).state) == position_of(hass, cover)


async def test_zero_is_a_saved_position(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """0 is a place to go to, but None is not."""
    await setup({"iv_01": {**TIMES, "saved_position_1": 0, "saved_position_2": None}})
    first, second = (entity_id("button", f"iv_01_go_position_{n}") for n in (1, 2))
    assert state_of(hass, first).attributes["position"] == 0
    assert state_of(hass, second).state == "unavailable"
    await call(hass, "button.press", first)
    assert gateway.commands == [("04", "moveDown", None)]


async def test_iveo_without_travel_times_saves_in_the_motor(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Home Assistant cannot know the place, and does not pretend to."""
    entry = await setup({"iv_01": {"saved_position_1": 40}})
    await call(hass, "button.press", entity_id("button", "iv_01_save_position_1"))
    assert gateway.commands == [("04", "saveP1", None)]
    assert entry.runtime_data.stored_positions("iv_01") == {
        "saved_position_1": 40,
        "saved_position_2": None,
        "motor_position_1": None,
        "motor_position_2": None,
    }


@pytest.mark.parametrize("calculated", [False, True])
@pytest.mark.parametrize("inverted", [False, True])
@pytest.mark.parametrize("key", [SHUTTER, AWNING])
async def test_inverting_never_moves_a_saved_position(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    key: str,
    inverted: bool,
    calculated: bool,
) -> None:
    """After the option was changed, a saved position is still where the cover is."""
    sid = {SHUTTER: "01", AWNING: "06"}[key]
    gateway.devices[sid]["states"]["position"] = "20"
    enable_motor_positions(hass, key)
    options = {"ignore_position": calculated, "invert_position": inverted}
    entry = await setup({key: {**TIMES, "position": 30}}, options=options)
    platform = "number" if calculated else "sensor"
    await call(hass, "button.press", entity_id("button", f"{key}_save_position_1"))
    before = position_of(hass, entity_id("cover", key))
    reported = 20 if (key == AWNING) != inverted else 80
    assert before == (30 if calculated else reported)
    for turned in (not inverted, inverted):
        hass.config_entries.async_update_entry(
            entry, options={**options, "invert_position": turned}
        )
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        shown = position_of(hass, entity_id("cover", key))
        # Only what the server reports is turned around
        expected = before if calculated or turned == inverted else 100 - before
        assert shown == expected
        saved = state_of(hass, entity_id(platform, f"{key}_position_1"))
        assert float(saved.state) == shown
        go = entity_id("button", f"{key}_go_position_1")
        assert state_of(hass, go).attributes["position"] == shown
    # The cover is already there, so it stays
    gateway.commands.clear()
    await call(hass, "button.press", go)
    target = 30 if (key == AWNING) != inverted else 70
    command = ("moveTo", target) if calculated else ("movetoP1", None)
    assert gateway.commands == [(sid, *command)]
    if calculated:
        assert position_of(hass, entity_id("cover", key)) == 30


async def test_commeo_without_position_at_the_start(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """After a restart of the server, a motor can have no position for a moment."""
    states = gateway.devices["01"]["states"]
    position = states.pop("position")
    enable_motor_positions(hass, SHUTTER)
    entry = await setup({SHUTTER: {**TIMES, "motor_position_1": 40}})
    registry = er.async_get(hass)

    def check() -> None:
        for platform, key in (
            ("number", "opening_time"),
            ("number", "position_1"),
            ("button", "learn_start"),
        ):
            unique_id = f"{MAC}_{SHUTTER}_{key}"
            assert registry.async_get_entity_id(platform, DOMAIN, unique_id) is None
        sensor = entity_id("sensor", f"{SHUTTER}_position_1")
        assert state_of(hass, sensor).state == "60"

    check()
    go = entity_id("button", f"{SHUTTER}_go_position_2")
    assert state_of(hass, go).state == "unknown"
    states["position"] = position
    await refresh(hass, entry)
    check()
    await call(hass, "button.press", go)
    assert gateway.commands == [("01", "movetoP2", None)]


async def test_legacy_storage(
    hass: HomeAssistant,
    setup: Setup,
    entity_id: Find,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A storage of 1.5.5 keeps its values, and has no positions of motors yet."""
    enable_motor_positions(hass, SHUTTER)
    await setup(
        {"iv_01": {**TIMES, "saved_position_1": 40}, SHUTTER: {"position": None}}
    )
    number = entity_id("number", "iv_01_position_1")
    assert float(state_of(hass, number).state) == 40
    sensor = entity_id("sensor", f"{SHUTTER}_position_1")
    assert state_of(hass, sensor).state == "unknown"
    assert "are invalid" not in caplog.text


@pytest.mark.parametrize(
    "stored",
    [
        ["iv_01"],
        "text",
        {"iv_01": None},
        {"iv_01": {"opening": "20", "closing": [], "position": {}}},
        {"iv_01": {**TIMES, "opening": -1, "saved_position_1": "40"}},
    ],
)
async def test_damaged_storage(
    hass: HomeAssistant,
    setup: Setup,
    entity_id: Find,
    caplog: pytest.LogCaptureFixture,
    stored: Any,
) -> None:
    """The integration starts, and the user can enter the values again."""
    await setup(stored)
    assert "are invalid" in caplog.text
    assert state_of(hass, entity_id("cover", "iv_01")).state != "unavailable"
    for direction in ("opening", "closing"):
        time = entity_id("number", f"iv_01_{direction}_time")
        await call(hass, "number.set_value", time, value=20)
    number = entity_id("number", "iv_01_position_1")
    assert state_of(hass, number).state == "unknown"
    await call(hass, "number.set_value", number, value=50)
    assert float(state_of(hass, number).state) == 50


async def test_saved_position_is_shown_after_the_write(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """What could not be written is not shown as saved."""
    entry = await setup({"iv_01": TIMES})
    number = entity_id("number", "iv_01_position_1")
    store = entry.runtime_data._store
    write = store.async_save

    async def check(data: Any) -> None:
        assert state_of(hass, number).state == "unknown"
        await write(data)

    with (
        patch.object(store, "async_save", side_effect=OSError),
        patch.object(entry.runtime_data, "async_update_listeners") as update,
        pytest.raises(HomeAssistantError) as error,
    ):
        await entry.runtime_data.async_save_position("iv_01", 1, 40)
    assert error.value.translation_key == "storage_failed"
    update.assert_not_called()
    with patch.object(store, "async_save", side_effect=check) as save:
        await call(hass, "number.set_value", number, value=40)
    save.assert_called_once()
    assert float(state_of(hass, number).state) == 40


async def test_change_during_a_write_is_saved(
    hass: HomeAssistant, hass_storage: dict[str, Any], setup: Setup
) -> None:
    """A value that arrives while an older one is written is still waiting."""
    entry = await setup()
    coordinator = entry.runtime_data

    async def change(_data: Any) -> None:
        coordinator.async_store_travel("iv_01", closing=30.0)

    with patch.object(coordinator._store, "async_save", side_effect=change):
        await coordinator.async_store_now("iv_01", opening=20.0)
    assert coordinator._travel_changed
    await coordinator.async_save_now()
    saved = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]
    assert saved["iv_01"]["opening"] == 20.0
    assert saved["iv_01"]["closing"] == 30.0


async def test_buttons_of_a_new_cover_are_ready(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The order in which the platforms add their entities does not matter."""
    device = gateway.devices.pop("04")
    entry = await setup({"iv_01": {**TIMES, "saved_position_1": 40}})
    gateway.devices["04"] = device
    await refresh(hass, entry)
    for key in ("learn_start", "go_position_1"):
        assert state_of(hass, entity_id("button", f"iv_01_{key}")).state == "unknown"


async def test_diagnostics_show_saved_positions(
    hass: HomeAssistant, setup: Setup
) -> None:
    """The file shows what is stored, in the scale of the storage."""
    entry = await setup(
        {
            "iv_01": {**TIMES, "saved_position_1": 0},
            SHUTTER: {"motor_position_2": 40},
        }
    )
    result = await async_get_config_entry_diagnostics(hass, entry)
    positions = [
        device["saved_positions"]
        for device in result["recognized"].values()
        if any(value is not None for value in device["saved_positions"].values())
    ]
    empty = dict.fromkeys(
        f"{kind}_position_{slot}" for kind in ("saved", "motor") for slot in (1, 2)
    )
    assert len(positions) == 2
    assert {**empty, "saved_position_1": 0} in positions
    assert {**empty, "motor_position_2": 40} in positions


@pytest.mark.parametrize(
    ("host", "url"),
    [
        ("192.0.2.5", "http://192.0.2.5"),
        ("192.0.2.5:8080", "http://192.0.2.5:8080"),
        ("2001:db8::5", "http://[2001:db8::5]"),
        ("[2001:db8::5]:8080", "http://[2001:db8::5]:8080"),
        ("fe80::5%eth0", "http://[fe80::5%eth0]"),
    ],
)
async def test_link_to_the_home_server(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, host: str, url: str
) -> None:
    """The device page links to the address of the server."""
    client = "custom_components.selve_home_server.api.SelveClient"
    info = parse_gateway_info(gateway.info)
    with (
        patch(f"{client}.async_get_info", return_value=info),
        patch(f"{client}.async_get_states", return_value=[]),
        patch(
            "custom_components.selve_home_server.async_listen_for_changes",
            return_value=lambda: None,
        ),
    ):
        entry = await setup(host=host)
    hub = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, MAC), entry.entry_id
    )
    assert hub is not None
    assert hub.configuration_url == url


async def test_calculated_commeo_uses_its_own_positions(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """What the motor has saved and what Home Assistant has saved do not mix."""
    enable_motor_positions(hass, SHUTTER)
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
    """The device page shows each position once, in the right section.

    Where the motor saves its positions, they start disabled like the save buttons.
    Otherwise, they would stay unknown.
    """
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
            save = registry.async_get(
                entity_id("button", f"{key}_save_position_{slot}")
            )
            assert save is not None
            is_disabled = key == SHUTTER
            assert entity.disabled is save.disabled is is_disabled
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


async def test_commeo_notes_where_the_motor_is_now(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The last update can be older than a movement with a hand-held transmitter."""
    enable_motor_positions(hass, BLIND)
    await setup()
    assert position_of(hass, entity_id("cover", BLIND)) == 70
    gateway.devices["07"]["states"]["position"] = "55"
    await call(hass, "button.press", entity_id("button", f"{BLIND}_save_position_1"))
    assert gateway.commands == [("07", "saveP1", None)]
    assert state_of(hass, entity_id("sensor", f"{BLIND}_position_1")).state == "45"


async def test_commeo_moved_by_its_group_is_not_saved(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Right after the command for a group, the state of its members is still old."""
    enable_motor_positions(hass, SHUTTER)
    await setup()
    await call(hass, "cover.close_cover", entity_id("cover", "group_cm_00000002"))
    with pytest.raises(ServiceValidationError) as error:
        await call(
            hass, "button.press", entity_id("button", f"{SHUTTER}_save_position_1")
        )
    assert error.value.translation_key == "cover_moving"
    assert gateway.commands == [("10", "moveDown", None)]


async def test_commeo_starts_while_it_is_saved(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Nobody knows where the motor was, so the old value must not stay either."""
    enable_motor_positions(hass, BLIND)
    entry = await setup({BLIND: {"motor_position_1": 20}})
    coordinator = entry.runtime_data
    sensor = entity_id("sensor", f"{BLIND}_position_1")
    assert state_of(hass, sensor).state == "80"
    send = coordinator.client.async_send_command

    async def move_first(sid: str, command: str, *args: Any) -> None:
        if command == "saveP1":
            device = coordinator.data.devices[BLIND]
            await coordinator.async_send_command(device, "moveDown")
        await send(sid, command, *args)

    with patch.object(coordinator.client, "async_send_command", move_first):
        await call(
            hass, "button.press", entity_id("button", f"{BLIND}_save_position_1")
        )
    assert [command for _, command, _ in gateway.commands] == ["moveDown", "saveP1"]
    assert state_of(hass, sensor).state == "unknown"


@pytest.mark.parametrize(
    ("mode", "message"), [("drop", "cannot_connect"), ("http_500", "update_failed")]
)
async def test_commeo_is_not_saved_without_a_current_state(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    mode: str,
    message: str,
) -> None:
    """During a short gap, the last state stays, but it may be outdated."""
    enable_motor_positions(hass, BLIND)
    await setup({BLIND: {"motor_position_1": 0}})
    gateway.mode = mode
    with pytest.raises(HomeAssistantError) as error:
        await call(
            hass, "button.press", entity_id("button", f"{BLIND}_save_position_1")
        )
    assert error.value.translation_key == message
    assert gateway.commands == []
    assert state_of(hass, entity_id("sensor", f"{BLIND}_position_1")).state == "100"


async def test_calculated_commeo_without_travel_times_saves_in_the_motor(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The position is never known then, so this must not be a condition."""
    enable_motor_positions(hass, SHUTTER)
    entry = await setup(
        {SHUTTER: {"motor_position_1": 40}}, options={"ignore_position": True}
    )
    save = entity_id("button", f"{SHUTTER}_save_position_1")
    go = entity_id("button", f"{SHUTTER}_go_position_1")
    assert state_of(hass, go).attributes["position"] == 60
    await call(hass, "button.press", save)
    assert gateway.commands == [("01", "saveP1", None)]
    # The old one was replaced, and nobody knows by what
    assert entry.runtime_data.stored_positions(SHUTTER)["motor_position_1"] is None
    assert "position" not in state_of(hass, go).attributes
    # While it moves, it has no place to save
    gateway.devices["01"]["states"]["run_state"] = "2"
    with pytest.raises(ServiceValidationError) as error:
        await call(hass, "button.press", save)
    assert error.value.translation_key == "cover_moving"


async def test_quick_saves_and_a_movement(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
) -> None:
    """The last of several values counts, for the movement and in the storage."""
    entry = await setup({"iv_01": TIMES})
    number = entity_id("number", "iv_01_position_1")
    other = entity_id("number", "iv_01_position_2")
    await asyncio.gather(
        call(hass, "number.set_value", number, value=40),
        call(hass, "number.set_value", other, value=60),
        call(hass, "number.set_value", number, value=0),
    )
    await call(hass, "button.press", entity_id("button", "iv_01_go_position_1"))
    assert gateway.commands == [("04", "moveDown", None)]
    saved = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["iv_01"]
    assert (saved["saved_position_1"], saved["saved_position_2"]) == (0, 60)


async def test_saved_position_survives_removed_travel_times(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Without the times, it cannot be used. It is back together with them."""
    entry = await setup({"iv_01": {**TIMES, "saved_position_1": 0}})
    go = entity_id("button", "iv_01_go_position_1")
    number = entity_id("number", "iv_01_position_1")
    time = entity_id("number", "iv_01_opening_time")
    await call(hass, "number.set_value", time, value=0)
    assert state_of(hass, number).state == "unavailable"
    assert "position" not in state_of(hass, go).attributes
    await call(hass, "button.press", go)
    assert gateway.commands == [("04", "movetoP1", None)]
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await call(hass, "number.set_value", time, value=30)
    assert float(state_of(hass, number).state) == 0
    assert state_of(hass, go).attributes["position"] == 0


async def test_groups_have_no_saved_positions(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """A group only has its cover, also if positions are calculated."""
    entry = await setup(options={"ignore_position": True})
    group = entry.runtime_data.data.devices["group_cm_00000002"]
    assert not entry.runtime_data.manages_positions(group)
    prefix = f"{MAC}_group_"
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert [e.domain for e in entities if e.unique_id.startswith(prefix)] == ["cover"]


async def test_known_sensor_stays_enabled(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """The new default does not touch what an older version has added."""
    enable_motor_positions(hass, SHUTTER)
    await setup({SHUTTER: {"motor_position_1": 40}})
    assert state_of(hass, entity_id("sensor", f"{SHUTTER}_position_1")).state == "60"


@pytest.mark.parametrize("slot", [1, 2])
async def test_clear_a_saved_position(  # noqa: PLR0917
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    slot: int,
) -> None:
    """It is unsaved again, also after a reload, and the other one stays."""
    entry = await setup(
        {"iv_01": {**TIMES, "saved_position_1": 0, "saved_position_2": 60}}
    )
    other = 3 - slot
    numbers = {n: entity_id("number", f"iv_01_position_{n}") for n in (1, 2)}
    buttons = {n: entity_id("button", f"iv_01_go_position_{n}") for n in (1, 2)}
    before = state_of(hass, numbers[other]).state
    # Twice, because it does not matter if nothing is saved
    for _ in range(2):
        await call(hass, f"{DOMAIN}.clear_saved_position", numbers[slot])
    for _ in range(2):
        assert state_of(hass, numbers[slot]).state == "unknown"
        assert state_of(hass, buttons[slot]).state == "unavailable"
        assert state_of(hass, numbers[other]).state == before
        assert state_of(hass, buttons[other]).state != "unavailable"
        saved = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["iv_01"]
        assert saved[f"saved_position_{slot}"] is None
        assert saved["opening"] == 20.0
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert gateway.commands == []
    await call(hass, "number.set_value", numbers[slot], value=30)
    assert state_of(hass, buttons[slot]).attributes["position"] == 30


async def test_only_saved_positions_can_be_cleared(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """The travel times are numbers as well, and a device is not precise enough."""
    await setup({"iv_01": {**TIMES, "saved_position_1": 0, "saved_position_2": 60}})
    positions = [entity_id("number", f"iv_01_position_{slot}") for slot in (1, 2)]
    time = entity_id("number", "iv_01_opening_time")
    number = er.async_get(hass).async_get(positions[0])
    assert number is not None
    with pytest.raises(ServiceNotSupported):
        await call(hass, f"{DOMAIN}.clear_saved_position", time)
    # Home Assistant leaves out configuration entities if a device is the target
    await hass.services.async_call(
        DOMAIN, "clear_saved_position", {"device_id": number.device_id}, blocking=True
    )
    assert [state_of(hass, entity).state for entity in positions] == ["0", "60"]
    assert state_of(hass, time).state == "20.0"
    # Both at once
    await hass.services.async_call(
        DOMAIN, "clear_saved_position", {"entity_id": positions}, blocking=True
    )
    assert [state_of(hass, entity).state for entity in positions] == ["unknown"] * 2


async def test_failed_write_changes_nothing(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    setup: Setup,
    entity_id: Find,
) -> None:
    """The old values stay, also after the next update and in the next write.

    Home Assistant catches the error of the file, so nobody would notice it.
    """
    entry = await setup({"iv_01": {**TIMES, "saved_position_1": 40}})
    coordinator = entry.runtime_data
    position = entity_id("number", "iv_01_position_1")
    time = entity_id("number", "iv_01_opening_time")
    clear = f"{DOMAIN}.clear_saved_position"

    def check() -> None:
        assert state_of(hass, position).state == "40"
        assert state_of(hass, time).state == "20.0"
        go = entity_id("button", "iv_01_go_position_1")
        assert state_of(hass, go).attributes["position"] == 40

    with patch(f"{STORE}._async_write_data", side_effect=WriteError("disk full")):
        for service, entity, data in (
            ("number.set_value", position, {"value": 70}),
            ("number.set_value", time, {"value": 0}),
            (clear, position, {}),
        ):
            with pytest.raises(HomeAssistantError) as error:
                await call(hass, service, entity, **data)
            assert error.value.translation_key == "storage_failed"
            check()
            await refresh(hass, entry)
            coordinator.async_update_listeners()
            check()
    # The next value is written without the ones that failed
    await call(
        hass, "number.set_value", entity_id("number", "iv_01_position_2"), value=5
    )
    check()
    saved = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["iv_01"]
    assert (saved["saved_position_1"], saved["saved_position_2"]) == (40, 5)
    assert saved["opening"] == 20.0


async def test_update_during_a_write(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """An update that arrives meanwhile does not show the new value too early."""
    entry = await setup({"iv_01": TIMES})
    coordinator = entry.runtime_data
    number = entity_id("number", "iv_01_position_1")

    async def fail(_data: Any) -> None:
        coordinator.async_store_travel("iv_01", position=70.0)
        coordinator.async_update_listeners()
        assert state_of(hass, number).state == "unknown"
        raise OSError

    with (
        patch.object(coordinator._store, "async_save", side_effect=fail),
        pytest.raises(HomeAssistantError),
    ):
        await coordinator.async_save_position("iv_01", 1, 40)
    assert coordinator.saved_position("iv_01", 1) is None
    # But what the movement has changed is kept, and still waits for a write
    assert coordinator._travel["iv_01"]["position"] == 70.0
    assert coordinator._travel_changed


async def test_cancelled_write_keeps_the_new_value(
    hass: HomeAssistant, hass_storage: dict[str, Any], setup: Setup
) -> None:
    """The file may have it already, so the old one must not be written over it."""
    entry = await setup({"iv_01": {**TIMES, "saved_position_1": 40}})
    coordinator = entry.runtime_data
    write = coordinator._store.async_save

    async def cancel(data: Any) -> None:
        await write(data)
        raise asyncio.CancelledError

    with (
        patch.object(coordinator._store, "async_save", side_effect=cancel),
        pytest.raises(asyncio.CancelledError),
    ):
        await coordinator.async_save_position("iv_01", 1, 70)
    assert coordinator.saved_position("iv_01", 1) == 70
    await coordinator.async_save_now()
    saved = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["iv_01"]
    assert saved["saved_position_1"] == 70


@pytest.mark.parametrize("error", [WriteError("disk full"), OSError("read-only")])
async def test_reload_although_the_storage_fails(
    hass: HomeAssistant, setup: Setup, caplog: pytest.LogCaptureFixture, error: Any
) -> None:
    """Otherwise, only a restart of Home Assistant would help.

    Home Assistant itself only catches the first of these errors.
    """
    entry = await setup({"iv_01": TIMES})
    entry.runtime_data.async_store_travel("iv_01", position=70.0)
    with patch(f"{STORE}._async_write_data", side_effect=error):
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert str(error) in caplog.text


@pytest.mark.parametrize("error", [WriteError("disk full"), OSError("read-only")])
async def test_motor_position_that_cannot_be_written(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find, error: Any
) -> None:
    """The motor has replaced its position anyway, so the old one would be wrong."""
    enable_motor_positions(hass, BLIND)
    entry = await setup({BLIND: {"motor_position_1": 0}})
    save = entity_id("button", f"{BLIND}_save_position_1")
    with patch(f"{STORE}._async_write_data", side_effect=error):
        await call(hass, "button.press", save)
    assert gateway.commands == [("07", "saveP1", None)]
    assert state_of(hass, entity_id("sensor", f"{BLIND}_position_1")).state == "70"
    assert entry.runtime_data._travel_changed


@pytest.mark.parametrize("name", ["go", "save"])
async def test_cover_that_is_disabled_later(
    hass: HomeAssistant, setup: Setup, entity_id: Find, name: str
) -> None:
    """The buttons notice it at once, without an update or a reload."""
    entry = await setup({"iv_01": {**TIMES, "saved_position_1": 40}})
    button = entity_id("button", f"iv_01_{name}_position_1")
    start = entity_id("button", "iv_01_learn_start")
    assert state_of(hass, button).state == "unknown"
    with patch.object(entry.runtime_data, "_async_update_data") as update:
        er.async_get(hass).async_update_entity(
            entity_id("cover", "iv_01"), disabled_by=er.RegistryEntryDisabler.USER
        )
        await hass.async_block_till_done()
    update.assert_not_called()
    assert entry.runtime_data.motors.keys().isdisjoint({"iv_01"})
    assert state_of(hass, button).state == "unavailable"
    assert state_of(hass, start).state == "unavailable"


async def test_commeo_does_not_save_before_a_waiting_movement(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The motor would start first, and then save a place on its way."""
    enable_motor_positions(hass, BLIND)
    entry = await setup()
    coordinator = entry.runtime_data
    gateway.reject_next = 1
    with patch(f"{COORDINATOR}.REPEAT_DELAY", 0.3):
        move = hass.async_create_task(
            call(hass, "cover.close_cover", entity_id("cover", BLIND))
        )
        await asyncio.sleep(0.1)
        assert coordinator.has_open_movement(BLIND)
        with pytest.raises(ServiceValidationError) as error:
            await call(
                hass, "button.press", entity_id("button", f"{BLIND}_save_position_1")
            )
        await move
    assert error.value.translation_key == "cover_moving"
    assert gateway.commands == [("07", "moveDown", None)]
    assert not coordinator.has_open_movement(BLIND)
