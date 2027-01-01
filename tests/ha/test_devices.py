"""Test that every kind of device is recognized and can be controlled."""

from __future__ import annotations

import base64
from dataclasses import replace
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

from aiohttp import web
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.selve_home_server import (
    async_remove_config_entry_device,
    coordinator,
    entity,
)
from custom_components.selve_home_server.const import DOMAIN
from custom_components.selve_home_server.entity import MODELS, model_name
from custom_components.selve_home_server.models import (
    DeviceKind,
    SelveDevice,
    SelveSystem,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from tests.gateway import MAC, NAMES, Gateway, motor

from .common import Find, Setup, call, position_of, refresh, state_of


@pytest.mark.parametrize("new_format", [False, True])
@pytest.mark.parametrize(
    ("platform", "key", "state", "attributes"),
    [
        ("cover", "cm_0000006d", "open", {"device_class": "shutter"}),
        ("cover", "cm_0000006d", "open", {"current_position": 100}),
        ("cover", "cm_0000006e", "closed", {"current_position": 0}),
        ("cover", "cm_0000006f", "closed", {"device_class": "awning"}),
        ("cover", "cm_00000070", "open", {"device_class": "blind"}),
        ("cover", "cm_00000070", "open", {"current_position": 70}),
        ("cover", "iv_01", "open", {"assumed_state": True}),
        ("cover", "group_cm_00000002", "open", {"current_position": 50}),
        ("switch", "cm_007fe604", "off", {"device_class": "outlet"}),
        ("switch", "cm_00000071", "on", {"device_class": "switch"}),
        ("switch", "cm_0000006d_automatic", "on", {}),
        ("sensor", "cm_00d88019_illuminance", "816.0", {}),
        ("sensor", "cm_00d88019_sun_2", "1500.0", {}),
        ("sensor", "cm_00d88019_wind_speed", "0.0", {}),
        ("sensor", "cm_00d88019_light", "normal", {}),
        ("binary_sensor", "cm_00d88019_battery", "on", {}),
        ("binary_sensor", "cm_0000006d_connection", "on", {}),
        ("binary_sensor", "cm_0000006d_obstacle", "off", {}),
        ("select", "iv_01_device_type", "cover", {}),
        ("number", "iv_01_opening_time", "0.0", {}),
    ],
)
async def test_recognized(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    platform: str,
    key: str,
    state: str,
    attributes: dict[str, Any],
    new_format: bool,
) -> None:
    """Every device has the right kind and state."""
    gateway.new_format = new_format
    await setup()
    current = state_of(hass, entity_id(platform, key))
    if state.endswith(".0"):
        assert float(current.state) == float(state)
    else:
        assert current.state == state
    assert attributes.items() <= current.attributes.items()


@pytest.mark.parametrize(
    ("profile", "hardware", "device_class"),
    [
        ("20", "21", "switch"),
        ("21", "21", "switch"),
        ("20", "20", "outlet"),
        ("21", "20", "outlet"),
    ],
)
async def test_only_plugs_are_outlets(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
    hardware: str,
    device_class: str,
) -> None:
    """The hardware tells a plug from an actuator, because both have these profiles."""
    gateway.devices["08"]["eType"] = profile
    monkeypatch.setitem(NAMES, "00000071", ("Pumpe", profile, hardware))
    await setup()
    state = state_of(hass, entity_id("switch", "cm_00000071"))
    assert state.attributes["device_class"] == device_class


async def test_iveo_switch_is_an_outlet(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """The user has said that it is a plug or a switch, and most are plugs."""
    await setup(options={"iveo_switches": ["iv_01"]})
    state = state_of(hass, entity_id("switch", "iv_01"))
    assert state.attributes["device_class"] == "outlet"


async def test_registry(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Devices have their names and hang on the server."""
    entry = await setup()
    # Home Assistant reports the use of deprecated functions like this
    assert "Detected that custom integration" not in caplog.text
    registry = dr.async_get(hass)
    devices = dr.async_entries_for_config_entry(registry, entry.entry_id)
    names = {device.name for device in devices}
    assert {"SELVE-Home", "Schlafzimmer links", "Markise", "Alle Rollläden"} <= names
    (hub,) = (d for d in devices if (DOMAIN, MAC) in d.identifiers)
    assert all(d.via_device_id == hub.id for d in devices if d is not hub)
    # iveo devices cannot be asked for a name
    assert gateway.count("GetConfig") == 7


@pytest.mark.parametrize(
    ("language", "shutter", "drive"),
    [
        ("en", "commeo Roller shutter 09", "iveo Motor 04"),
        ("de", "commeo Rollladen 09", "iveo Antrieb 04"),
    ],
)
async def test_devices_without_a_name(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    language: str,
    shutter: str,
    drive: str,
) -> None:
    """The name is translated, and the model is always in English."""
    hass.config.language = language
    # The simulated server has no configuration for this one
    gateway.devices["09"] = motor("09", "00000099", "5", "0")
    entry = await setup()
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    models = {device.name: device.model for device in devices}
    assert models[shutter] == models["Schlafzimmer links"] == "commeo Roller shutter"
    assert models[drive] == "iveo Motor"
    assert models["Alle Rollläden"] == "commeo Group"
    assert models["Adapter Plug"] == "commeo Plug"
    assert models["Wetter"] == "commeo Sensor"


@pytest.mark.parametrize(
    ("changes", "model"),
    [
        ({"profile": 0}, "commeo Venetian blind (inside)"),
        ({"profile": 1}, "commeo Venetian blind (outside)"),
        ({"profile": 2}, "commeo Awning (inside)"),
        ({"profile": 3}, "commeo Awning (outside)"),
        ({"profile": 4}, "commeo Awning (commercial)"),
        ({"profile": 5}, "commeo Roller shutter"),
        ({"profile": 6}, "commeo Window"),
        ({"profile": 7}, "commeo Folding shutter"),
        ({"profile": 16}, "commeo Light switch (night)"),
        ({"profile": 17}, "commeo Light switch (dusk)"),
        ({"profile": 18}, "commeo Heating switch"),
        ({"profile": 19}, "commeo Cooling switch"),
        ({"profile": 20}, "commeo Switch"),
        ({"profile": 21}, "commeo Switch (sun)"),
        # A profile that nobody knows yet
        ({"profile": 99}, "commeo Motor"),
        ({"kind": DeviceKind.SWITCH}, "commeo Switch"),
        ({"kind": DeviceKind.SENSOR}, "commeo Sensor"),
        ({"kind": DeviceKind.SWITCH, "hardware": "20", "profile": 16}, "commeo Plug"),
        ({"is_group": True}, "commeo Group"),
        ({"system": SelveSystem.IVEO}, "iveo Motor"),
        ({"system": SelveSystem.IVEO, "kind": DeviceKind.SWITCH}, "iveo Plug"),
        ({"system": SelveSystem.IVEO, "is_group": True}, "iveo Group"),
    ],
)
def test_model(changes: dict[str, Any], model: str) -> None:
    """Every kind of device has an English model."""
    device = SelveDevice(
        key="x",
        sid="01",
        address="1",
        system=SelveSystem.COMMEO,
        kind=DeviceKind.COVER,
    )
    assert model_name(replace(device, **changes)) == model


@pytest.mark.parametrize("language", ["en", "de"])
def test_every_model_has_a_translated_name(language: str) -> None:
    """No device shows a translation key as its name."""
    path = Path(entity.__file__).parent / "translations" / f"{language}.json"
    names = {
        key: value["name"]
        for key, value in json.loads(path.read_text("utf-8"))["device"].items()
    }
    assert names.keys() == MODELS.keys()
    for key, name in names.items():
        assert name.startswith("{system} ")
        assert name.endswith(" {number}")
        if language == "en":
            assert name == f"{{system}} {MODELS[key]} {{number}}"


@pytest.mark.parametrize(
    ("service", "key", "data", "command"),
    [
        ("cover.open_cover", "cm_0000006e", {}, ("03", "moveUp", None)),
        ("cover.close_cover", "cm_0000006d", {}, ("01", "moveDown", None)),
        ("cover.stop_cover", "cm_0000006d", {}, ("01", "stop", None)),
        # SELVE counts from the top, Home Assistant from the bottom
        (
            "cover.set_cover_position",
            "cm_0000006d",
            {"position": 30},
            ("01", "moveTo", 70),
        ),
        # An awning is open when it is extended, which SELVE calls down
        ("cover.open_cover", "cm_0000006f", {}, ("06", "moveDown", None)),
        ("cover.close_cover", "cm_0000006f", {}, ("06", "moveUp", None)),
        (
            "cover.set_cover_position",
            "cm_0000006f",
            {"position": 30},
            ("06", "moveTo", 30),
        ),
        ("cover.open_cover_tilt", "cm_00000070", {}, ("07", "stepUp", None)),
        ("cover.close_cover_tilt", "cm_00000070", {}, ("07", "stepDown", None)),
        ("cover.close_cover", "group_cm_00000002", {}, ("10", "moveDown", None)),
        (
            "cover.set_cover_position",
            "group_cm_00000002",
            {"position": 20},
            ("10", "moveTo", 80),
        ),
        ("cover.open_cover", "iv_01", {}, ("04", "moveUp", None)),
        ("cover.close_cover", "iv_01", {}, ("04", "moveDown", None)),
        ("cover.stop_cover", "iv_01", {}, ("04", "stop", None)),
        ("switch.turn_on", "cm_007fe604", {}, ("02", "on", None)),
        ("switch.turn_off", "cm_00000071", {}, ("08", "off", None)),
        ("switch.turn_on", "cm_0000006d_automatic", {}, ("01", "auto", None)),
        ("switch.turn_off", "cm_0000006d_automatic", {}, ("01", "manu", None)),
        ("button.press", "cm_0000006d_go_position_1", {}, ("01", "movetoP1", None)),
        ("button.press", "cm_0000006d_go_position_2", {}, ("01", "movetoP2", None)),
        ("button.press", "iv_01_go_position_1", {}, ("04", "movetoP1", None)),
        ("button.press", "iv_01_save_position_2", {}, ("04", "saveP2", None)),
    ],
)
async def test_commands(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    service: str,
    key: str,
    data: dict[str, Any],
    command: tuple[str, str, int | None],
) -> None:
    """Every control sends the documented command, exactly once."""
    await setup()
    await call(hass, service, entity_id(service.split(".", maxsplit=1)[0], key), **data)
    assert gateway.commands == [command]


async def test_firmware_1_14(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Positions, groups and commands work with the format of firmware 1.14.1."""
    gateway.new_format = True
    # One shutter is in two groups
    gateway.devices["11"] = {**gateway.devices["10"], "sid": "11", "adr": "00000003"}
    gateway.devices["01"]["group"] = "1011"
    entry = await setup()
    left = entity_id("cover", "cm_0000006d")
    both = entity_id("cover", "group_cm_00000002")
    single = entity_id("cover", "group_cm_00000003")
    assert position_of(hass, left) == 100
    assert position_of(hass, both) == 50
    assert position_of(hass, single) == 100
    # Calculated positions are only for motors that report none
    registry = er.async_get(hass)
    number = f"{MAC}_cm_0000006d_opening_time"
    assert registry.async_get_entity_id("number", DOMAIN, number) is None

    await call(hass, "cover.set_cover_position", left, position=30)
    await refresh(hass, entry)
    assert state_of(hass, left).state == "closing"
    gateway.arrive()
    await refresh(hass, entry)
    assert position_of(hass, left) == position_of(hass, single) == 30
    await call(hass, "cover.close_cover", both)
    gateway.arrive()
    await refresh(hass, entry)
    assert gateway.commands == [("01", "moveTo", 70), ("10", "moveDown", None)]
    assert state_of(hass, both).state == state_of(hass, single).state == "closed"


async def test_commeo_movement(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A motor shows its movement until it has arrived."""
    entry = await setup()
    cover = entity_id("cover", "cm_0000006d")
    await call(hass, "cover.close_cover", cover)
    assert state_of(hass, cover).state == "closing"
    await refresh(hass, entry)
    assert entry.runtime_data.update_interval.total_seconds() == 2
    gateway.arrive()
    await refresh(hass, entry)
    assert state_of(hass, cover).state == "closed"


@pytest.mark.parametrize("new_format", [False, True])
async def test_group_shows_its_movement_at_once(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    new_format: bool,
) -> None:
    """Like a single cover, it does not wait seconds for the next update."""
    gateway.new_format = new_format
    await setup()
    left, right = entity_id("cover", "cm_0000006d"), entity_id("cover", "cm_0000006e")
    group = entity_id("cover", "group_cm_00000002")
    questions = gateway.count("GetStates")

    def states() -> list[str]:
        return [state_of(hass, cover).state for cover in (left, right, group)]

    # The left one is open, and the right one is closed
    assert states() == ["open", "closed", "open"]
    await call(hass, "cover.close_cover", group)
    assert states() == ["closing", "closed", "closing"]
    await call(hass, "cover.stop_cover", group)
    assert states() == ["open", "closed", "open"]
    await call(hass, "cover.open_cover", group)
    assert states() == ["open", "opening", "opening"]
    await call(hass, "cover.set_cover_position", group, position=40)
    assert states()[:2] == ["closing", "opening"]
    assert gateway.count("GetStates") == questions


async def test_new_and_missing_devices(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A new device appears by itself, a missing one becomes unavailable."""
    entry = await setup()
    gateway.devices["09"] = motor("09", "00000099", "5", "0")
    await refresh(hass, entry)
    new = entity_id("cover", "cm_00000099")
    assert state_of(hass, new).state == "open"
    del gateway.devices["09"]
    await refresh(hass, entry)
    assert state_of(hass, new).state == "unavailable"
    assert state_of(hass, entity_id("cover", "cm_0000006d")).state == "open"
    gateway.devices["09"] = motor("09", "00000099", "5", "100")
    await refresh(hass, entry)
    assert state_of(hass, new).state == "closed"


async def test_deleted_device_that_is_taught_in_again(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """All its entities come back without a reload, with a new name as well."""
    entry = await setup()
    registry, devices = er.async_get(hass), dr.async_get(hass)

    def unique_ids(device_id: str) -> set[str]:
        entities = er.async_entries_for_device(
            registry, device_id, include_disabled_entities=True
        )
        return {entity.unique_id for entity in entities}

    cover = registry.async_get(entity_id("cover", "cm_0000006d"))
    assert cover is not None
    assert cover.device_id is not None
    before = unique_ids(cover.device_id)
    device = devices.async_get(cover.device_id)
    assert device is not None
    # A device that the server still knows cannot be deleted
    assert not await async_remove_config_entry_device(hass, entry, device)
    missing = gateway.devices.pop("01")
    await refresh(hass, entry)
    assert await async_remove_config_entry_device(hass, entry, device)
    devices.async_remove_device(device.id)
    await hass.async_block_till_done()
    assert hass.states.get(cover.entity_id) is None

    gateway.devices["01"] = missing
    with patch.dict(NAMES, {"0000006D": ("Neuer Name", "5", "11")}):
        await refresh(hass, entry)
    new = registry.async_get(entity_id("cover", "cm_0000006d"))
    assert new is not None
    assert new.device_id is not None
    assert state_of(hass, new.entity_id).state == "open"
    assert unique_ids(new.device_id) == before
    device = devices.async_get(new.device_id)
    assert device is not None
    assert device.name == "Neuer Name"


async def test_no_device_is_deleted_while_the_server_is_unknown(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """If the server was offline at the start, nobody knows what it has."""
    gateway.mode = "http_500"
    entry = await setup()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, f"{MAC}_cm_0000006d")}
    )
    assert not await async_remove_config_entry_device(hass, entry, device)


async def test_iveo_type(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """An iveo device can be changed to a plug and back."""
    await setup()
    select = entity_id("select", "iv_01_device_type")
    await call(hass, "select.select_option", select, option="switch")
    await hass.async_block_till_done()
    plug = entity_id("switch", "iv_01")
    await call(hass, "switch.turn_on", plug)
    assert gateway.commands == [("04", "on", None)]
    assert state_of(hass, plug).state == "on"
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("cover", DOMAIN, f"{MAC}_iv_01") is None
    await call(hass, "select.select_option", select, option="cover")
    await hass.async_block_till_done()
    assert state_of(hass, entity_id("cover", "iv_01")).state == "open"
    assert registry.async_get_entity_id("switch", DOMAIN, f"{MAC}_iv_01") is None


def iveo_plugs(gateway: Gateway) -> None:
    """Add a group of two iveo plugs."""
    plug = {"type": "IV", "config": "", "state": "open", "group": "11"}
    gateway.devices["04"] = {**plug, "sid": "04", "adr": "01"}
    gateway.devices["09"] = {**plug, "sid": "09", "adr": "02"}
    gateway.devices["11"] = {
        "type": "SGROUP",
        "sid": "11",
        "adr": "00000003",
        "sys": "IV",
        "deviceType": "01",
        "name": base64.b64encode(b"Garten").decode(),
    }


async def test_group_of_iveo_plugs(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Group and members show the same, at first what the server reports."""
    iveo_plugs(gateway)
    await setup(options={"iveo_switches": ["iv_01", "iv_02"]})
    group = entity_id("switch", "group_iv_00000003")
    plugs = [entity_id("switch", "iv_01"), entity_id("switch", "iv_02")]

    def states() -> list[str]:
        return [state_of(hass, entity).state for entity in (group, *plugs)]

    assert states() == ["on"] * 3
    await call(hass, "switch.turn_on", group)
    assert states() == ["on"] * 3
    await call(hass, "switch.turn_off", plugs[0])
    assert states() == ["on", "off", "on"]
    await call(hass, "switch.turn_off", plugs[1])
    assert states() == ["off"] * 3
    assert gateway.commands == [
        ("11", "on", None),
        ("04", "off", None),
        ("09", "off", None),
    ]


async def test_iveo_plug_after_a_reload(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The last state of an iveo plug stays."""
    iveo_plugs(gateway)
    # The group is added first, when the state of its members is still unknown
    gateway.devices = {"11": gateway.devices.pop("11"), **gateway.devices}
    entry = await setup(options={"iveo_switches": ["iv_01", "iv_02"]})
    entities = [
        entity_id("switch", key) for key in ("group_iv_00000003", "iv_01", "iv_02")
    ]
    await call(hass, "switch.turn_on", entities[1])
    await call(hass, "switch.turn_off", entities[2])
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert [state_of(hass, entity).state for entity in entities] == ["on", "on", "off"]


async def test_iveo_plug_takes_the_state_of_the_server(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """For iveo, "open" means on and "closed" means off. Anything else says nothing."""
    iveo_plugs(gateway)
    gateway.devices["09"]["state"] = "closed"
    entry = await setup(options={"iveo_switches": ["iv_01", "iv_02"]})
    group = entity_id("switch", "group_iv_00000003")
    plugs = [entity_id("switch", "iv_01"), entity_id("switch", "iv_02")]

    def states() -> list[str]:
        return [state_of(hass, entity).state for entity in (group, *plugs)]

    assert states() == ["on", "on", "off"]
    # Switched with the SELVE app
    gateway.devices["04"]["state"] = "closed"
    await refresh(hass, entry)
    assert states() == ["off"] * 3
    gateway.devices["09"]["state"] = "open"
    await refresh(hass, entry)
    assert states() == ["on", "off", "on"]
    gateway.devices["09"]["state"] = "?"
    await refresh(hass, entry)
    assert states() == ["on", "off", "on"]
    assert gateway.commands == []


async def test_iveo_plug_with_an_unknown_state(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Nobody knows the state until the first command."""
    gateway.devices["04"]["state"] = "?"
    await setup(options={"iveo_switches": ["iv_01"]})
    assert state_of(hass, entity_id("switch", "iv_01")).state == "unknown"


async def test_iveo_plug_keeps_its_command_if_the_server_does_not_notice_it(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A state that the server has reported all along is no news."""
    monkeypatch.setattr(coordinator, "REPORT_DELAY", 0.0)
    entry = await setup(options={"iveo_switches": ["iv_01"]})
    plug = entity_id("switch", "iv_01")
    with patch.object(gateway, "_apply"):
        await call(hass, "switch.turn_off", plug)
    await refresh(hass, entry)
    assert gateway.devices["04"]["state"] == "open"
    assert state_of(hass, plug).state == "off"


async def test_iveo_plug_ignores_a_late_state_after_a_command(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Right after a command, another state is more likely old than new."""
    monkeypatch.setattr(coordinator, "REPORT_DELAY", 60.0)
    entry = await setup(options={"iveo_switches": ["iv_01"]})
    plug = entity_id("switch", "iv_01")
    await call(hass, "switch.turn_on", plug)
    gateway.devices["04"]["state"] = "closed"
    await refresh(hass, entry)
    assert state_of(hass, plug).state == "on"
    monkeypatch.setattr(coordinator, "REPORT_DELAY", 0.0)
    await refresh(hass, entry)
    assert state_of(hass, plug).state == "off"


@pytest.mark.parametrize("changed", [False, True])
async def test_iveo_plug_after_a_reload_with_another_state_in_the_server(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    changed: bool,
) -> None:
    """Only a change during the reload counts, not a state the server had before."""
    gateway.devices["04"]["state"] = "open" if changed else "closed"
    entry = await setup(options={"iveo_switches": ["iv_01"]})
    plug = entity_id("switch", "iv_01")
    with patch.object(gateway, "_apply"):
        await call(hass, "switch.turn_on", plug)
    assert await hass.config_entries.async_unload(entry.entry_id)
    gateway.devices["04"]["state"] = "closed"
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert state_of(hass, plug).state == ("off" if changed else "on")


async def change_options(
    hass: HomeAssistant, entry: MockConfigEntry, options: dict[str, Any]
) -> None:
    """Change the options and reload."""
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()


TRAVEL_ENTITIES = (
    ("number", "opening_time"),
    ("number", "closing_time"),
    ("button", "learn_start"),
    ("button", "learn_finish"),
    ("number", "position_1"),
    ("number", "position_2"),
)


async def test_travel_times_disappear_with_the_option(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Entities that nobody needs anymore do not stay behind as unavailable."""
    times = {"opening": 20.0, "closing": 21.0, "position": 50}
    entry = await setup({"cm_0000006d": times}, options={"ignore_position": True})
    registry = er.async_get(hass)

    def existing(device: str) -> list[str]:
        return [
            key
            for platform, key in TRAVEL_ENTITIES
            if registry.async_get_entity_id(platform, DOMAIN, f"{MAC}_{device}_{key}")
        ]

    assert len(existing("cm_0000006d")) == len(existing("iv_01")) == 6
    await change_options(hass, entry, {})
    assert existing("cm_0000006d") == []
    assert len(existing("iv_01")) == 6
    position = entity_id("button", "cm_0000006d_go_position_1")
    assert state_of(hass, position).state != "unavailable"
    # The times are back together with the option
    await change_options(hass, entry, {"ignore_position": True})
    number = entity_id("number", "cm_0000006d_opening_time")
    assert state_of(hass, number).state == "20.0"


async def test_groups_disappear_with_the_option(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """Groups that are not wanted anymore do not stay behind as unavailable."""
    entry = await setup()
    registry = dr.async_get(hass)
    before = dr.async_entries_for_config_entry(registry, entry.entry_id)
    assert "Alle Rollläden" in {device.name for device in before}
    await change_options(hass, entry, {"import_groups": False})
    after = dr.async_entries_for_config_entry(registry, entry.entry_id)
    assert "Alle Rollläden" not in {device.name for device in after}
    assert len(after) == len(before) - 1


async def test_rejected_command(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A command that fails tells the user, and the state stays as it was."""
    await setup()
    gateway.mode = "http_500"
    plug = entity_id("switch", "cm_007fe604")
    with pytest.raises(HomeAssistantError, match="HTTP 500"):
        await call(hass, "switch.turn_on", plug)
    assert state_of(hass, plug).state == "off"


async def test_name_that_arrives_late(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """A device gets its name although the first question for it failed."""
    del gateway.devices["10"]
    original = gateway._result
    failed: list[str] = []

    async def busy(name: str, request: Any) -> Any:
        if name == "GetConfig" and request.query["adr"] not in failed:
            failed.append(request.query["adr"])
            raise RuntimeError
        return await original(name, request)

    gateway._result = busy  # type: ignore[method-assign]
    entry = await setup()
    await refresh(hass, entry)
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    firmware = {device.name: device.sw_version for device in devices}
    assert firmware["Schlafzimmer links"] == "17.12.04.01"


async def test_update_of_the_server(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """The device page shows the new firmware and name without a reload."""
    entry = await setup()
    registry = dr.async_get(hass)

    def server() -> tuple[str | None, str | None]:
        device = registry.async_get(entry.runtime_data.hub_id)
        assert device is not None
        return device.name, device.sw_version

    assert server() == ("SELVE-Home", "1.13.6")
    gateway.info.update(name="Zuhause", msv="1.14.1")
    entry.runtime_data._info_expires = 0
    await refresh(hass, entry)
    assert server() == ("Zuhause", "1.14.1")
    # An answer without these values changes nothing
    del gateway.info["msv"], gateway.info["name"]
    for _ in range(2):
        entry.runtime_data._info_expires = 0
        await refresh(hass, entry)
        assert server() == ("Zuhause", "1.14.1")


@pytest.mark.parametrize("answer", ["error", "nothing"])
async def test_name_that_arrives_much_later(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
) -> None:
    """A device gets its name after many failures, with a pause between them."""
    original = gateway._result
    asked: list[str] = []
    is_busy = True

    async def busy(name: str, request: Any) -> Any:
        if name == "GetConfig":
            asked.append(request.query["adr"])
            if is_busy and asked[-1] == "0000006D":
                if answer == "nothing":
                    request.transport.close()
                return web.Response(status=500)
        return await original(name, request)

    def names() -> set[str | None]:
        devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        return {device.name for device in devices}

    gateway._result = busy  # type: ignore[method-assign]
    entry = await setup()
    for _ in range(3):
        await refresh(hass, entry)
    # The others do not have to wait for it
    fallback = "commeo Roller shutter 01"
    assert {fallback, "Schlafzimmer rechts", "Heizung"} <= names()

    # During the pause, nobody asks
    count = len(asked)
    await refresh(hass, entry)
    assert len(asked) == count

    monkeypatch.setattr(entry.runtime_data, "_next_attempts", {})
    await refresh(hass, entry)
    assert len(asked) > count
    is_busy = False
    monkeypatch.setattr(entry.runtime_data, "_next_attempts", {})
    await refresh(hass, entry)
    assert "Schlafzimmer links" in names()
    assert fallback not in names()


async def test_names_after_an_interruption(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """Devices that were not asked because of another one get their names as well."""
    original = gateway._result
    is_busy = True

    async def busy(name: str, request: Any) -> Any:
        if name == "GetConfig" and is_busy:
            request.transport.close()
        return await original(name, request)

    gateway._result = busy  # type: ignore[method-assign]
    entry = await setup()
    coordinator = entry.runtime_data
    await refresh(hass, entry)
    # Only the first device was asked, and it has to wait now
    assert coordinator._attempts == {"cm_0000006d": 2}
    assert list(coordinator._next_attempts) == ["cm_0000006d"]

    is_busy = False
    coordinator._next_attempts["cm_0000006d"] = 0.0
    await refresh(hass, entry)
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    names = {device.name for device in devices}
    assert {"Schlafzimmer links", "Schlafzimmer rechts", "Markise"} <= names
    assert coordinator._attempts == {}
    assert coordinator._next_attempts == {}


GROUP = "group_cm_00000002"


def group_name(hass: HomeAssistant, entry: MockConfigEntry) -> str | None:
    """Return the name of the group in the device registry."""
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, f"{MAC}_{GROUP}"), entry.entry_id
    )
    assert device is not None
    return device.name


async def test_renamed_group(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """A new group name is taken over once, and without another request."""
    entry = await setup()
    coordinator = entry.runtime_data
    questions = gateway.count("GetConfig")
    update = coordinator._async_update_device
    with patch.object(coordinator, "_async_update_device", wraps=update) as updated:
        await refresh(hass, entry)
        updated.assert_not_called()
        gateway.devices["10"]["name"] = base64.b64encode("Küche".encode()).decode()
        for _ in range(2):
            await refresh(hass, entry)
        updated.assert_called_once_with(GROUP, "Küche")
    assert group_name(hass, entry) == "Küche"
    assert gateway.count("GetConfig") == questions


async def test_group_without_a_name_keeps_the_old_one(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """An empty name does not replace the one that is known."""
    entry = await setup()
    gateway.devices["10"]["name"] = ""
    await refresh(hass, entry)
    assert group_name(hass, entry) == "Alle Rollläden"


async def test_group_that_was_renamed_while_it_was_missing(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """The name is compared with the last known one, not with the last answer."""
    entry = await setup()
    group = gateway.devices.pop("10")
    await refresh(hass, entry)
    gateway.devices["10"] = {**group, "name": "Küche"}
    await refresh(hass, entry)
    assert group_name(hass, entry) == "Küche"


async def test_pause_between_questions_for_a_name(
    hass: HomeAssistant, setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second question follows at once, the later ones less and less often."""
    coordinator = (await setup()).runtime_data
    monkeypatch.setattr(
        "custom_components.selve_home_server.coordinator.monotonic", lambda: 0.0
    )
    pauses = []
    for _ in range(7):
        coordinator._delay_details("cm_x")
        pauses.append(coordinator._next_attempts.get("cm_x", 0.0))
    assert pauses == [0, 300, 600, 1200, 2400, 3600, 3600]


@pytest.mark.parametrize(("sid", "key"), [("01", "cm_0000006d"), ("04", "iv_01")])
async def test_taught_in_again_leaves_nothing_behind(  # noqa: PLR0917
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
    sid: str,
    key: str,
) -> None:
    """Listeners, covers and entries are the same after several rounds."""
    entry = await setup()
    coordinator = entry.runtime_data
    registry, devices = er.async_get(hass), dr.async_get(hass)

    def count() -> tuple[int, ...]:
        return (
            len(coordinator._listeners),
            len(coordinator.motors),
            len(coordinator._group_updates),
            len(er.async_entries_for_config_entry(registry, entry.entry_id)),
            len(dr.async_entries_for_config_entry(devices, entry.entry_id)),
            sum(len(added) for added in coordinator.added_devices),
        )

    before = count()
    old = coordinator.motors[key]
    for _ in range(2):
        cover = registry.async_get(entity_id("cover", key))
        assert cover is not None
        assert cover.device_id is not None
        device = devices.async_get(cover.device_id)
        assert device is not None
        missing = gateway.devices.pop(sid)
        await refresh(hass, entry)
        assert await async_remove_config_entry_device(hass, entry, device)
        devices.async_remove_device(device.id)
        await hass.async_block_till_done()
        assert key not in coordinator.motors
        gateway.devices[sid] = missing
        await refresh(hass, entry)
        assert count() == before
    assert coordinator.motors[key] is not old


async def test_old_cover_does_not_remove_a_newer_one(setup: Setup) -> None:
    """The order of removing and adding does not matter."""
    coordinator = (await setup()).runtime_data
    old, new = coordinator.motors["iv_01"], coordinator.motors["cm_0000006d"]
    remove_old = coordinator.async_register_motor("test", old)
    remove_new = coordinator.async_register_motor("test", new)
    remove_old()
    assert coordinator.motors["test"] is new
    remove_new()
    assert "test" not in coordinator.motors
