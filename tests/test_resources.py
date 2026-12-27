"""Test that translations and icons fit to each other and to the entities."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import pytest

from custom_components.selve_home_server import binary_sensor, button, sensor
from custom_components.selve_home_server.const import (
    ISSUE_HIDDEN_TRAVEL_TIMES,
    SERVICE_CLEAR_SAVED_POSITION,
)

FOLDER = Path(sensor.__file__).parent


def load(name: str) -> Any:
    """Return the content of a JSON file."""
    return json.loads((FOLDER / name).read_text("utf-8"))


def texts(node: Any, path: str = "") -> dict[str, set[str]]:
    """Return the placeholders of every text by its path."""
    if isinstance(node, str):
        return {path: set(re.findall(r"{(\w+)}", node))}
    found: dict[str, set[str]] = {}
    for key, value in node.items():
        found |= texts(value, f"{path}/{key}")
    return found


def test_languages_match() -> None:
    """Both languages have the same texts with the same placeholders."""
    assert texts(load("translations/de.json")) == texts(load("translations/en.json"))


def test_icons_belong_to_translated_entities() -> None:
    """No icon is left over, apart from the switches that have no own name."""
    names = load("translations/en.json")["entity"]
    for platform, icons in load("icons.json")["entity"].items():
        unnamed = {"cooling", "heating", "light"} if platform == "switch" else set()
        assert icons.keys() - unnamed <= names[platform].keys(), platform


@pytest.mark.parametrize("platform", ["button", "number", "select", "switch"])
def test_every_control_has_an_icon(platform: str) -> None:
    """Without a device class, there is only a generic icon."""
    names = load("translations/en.json")["entity"][platform]
    assert names.keys() <= load("icons.json")["entity"][platform].keys()


def test_descriptions_are_translated() -> None:
    """Every translation key has a name."""
    names = load("translations/en.json")["entity"]
    for platform, descriptions in (
        ("button", button.BUTTONS),
        ("binary_sensor", binary_sensor.DESCRIPTIONS),
        (
            "sensor",
            (*sensor.SENSORS, *sensor.GATEWAY_SENSORS, *sensor.POSITION_SENSORS),
        ),
    ):
        for description in descriptions:
            key = description.translation_key
            assert key is None or key in names[platform], key


def test_numeric_sensors_have_a_precision() -> None:
    """Values with a unit are shown without meaningless digits."""
    for description in (
        *sensor.SENSORS,
        *sensor.GATEWAY_SENSORS,
        *sensor.POSITION_SENSORS,
    ):
        is_numeric = description.native_unit_of_measurement is not None
        has_precision = description.suggested_display_precision is not None
        assert is_numeric == has_precision, description.key


def test_message_about_a_lost_sensor_has_an_icon() -> None:
    """The icon tells apart the messages that share a device class."""
    icons = load("icons.json")["entity"]["binary_sensor"]
    assert icons["sensor_lost"]["default"] != icons["sensor_lost"]["state"]["on"]


def test_actions_are_described() -> None:
    """Every action has a name, a description and an icon."""
    lines = (FOLDER / "services.yaml").read_text("utf-8").splitlines()
    actions = {line.rstrip(":") for line in lines if line and not line.startswith(" ")}
    assert actions == {SERVICE_CLEAR_SAVED_POSITION}
    assert load("icons.json")["services"].keys() == actions
    texts = load("translations/en.json")["services"]
    assert texts.keys() == actions
    assert all(text["name"] and text["description"] for text in texts.values())


def test_messages_are_translated() -> None:
    """The message in the settings has a title and says what to do."""
    options = load("translations/en.json")["options"]["step"]["init"]["data"]
    issue = load("translations/en.json")["issues"][ISSUE_HIDDEN_TRAVEL_TIMES]
    assert issue["title"]
    assert f"**{options['ignore_position']}**" in issue["description"]
