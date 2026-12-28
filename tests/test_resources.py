"""Test that translations and icons fit to each other and to the entities."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import pytest

from custom_components.selve_home_server import binary_sensor, button, const, sensor
from custom_components.selve_home_server.const import (
    DOMAIN,
    ISSUE_HIDDEN_TRAVEL_TIMES,
    SERVICE_CLEAR_SAVED_POSITION,
)
from custom_components.selve_home_server.coordinator import COMMAND_LABELS
from custom_components.selve_home_server.models import SUBSTITUTE_NAME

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


@pytest.mark.parametrize("language", ["de", "en"])
def test_substitute_names_are_recognized(language: str) -> None:
    """At the start, such a name must not be taken for that of the server."""
    for key, texts_of in load(f"translations/{language}.json")["device"].items():
        name = texts_of["name"].format(system="commeo", number="01")
        assert name.startswith(SUBSTITUTE_NAME), key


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


COMMANDS = {value for name, value in vars(const).items() if name.startswith("CMD_")}


def test_every_command_has_messages() -> None:
    """The errors name a command in plain words, and not as the API spells it."""
    assert COMMAND_LABELS.keys() == COMMANDS
    keys = {
        f"{kind}_{label}"
        for kind in ("command_failed", "command_superseded")
        for label in COMMAND_LABELS.values()
    }
    for language in ("de", "en"):
        messages = load(f"translations/{language}.json")["exceptions"]
        assert {key for key in messages if key.startswith("command_")} == keys
        for key in keys:
            text = messages[key]["message"]
            assert ("{number}" in text) == key.endswith("_position"), key
            assert ("{error}" in text) == key.startswith("command_failed"), key
            for raw in COMMANDS - {"stop", "on", "off", "auto"}:
                assert raw not in text, key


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


@pytest.mark.parametrize(
    ("readme", "language"), [("README.md", "en"), ("README.de.md", "de")]
)
def test_readme_uses_the_names_of_the_translation(readme: str, language: str) -> None:
    """Otherwise, nobody would find the action, the entities and the option."""
    text = (FOLDER.parents[1] / readme).read_text("utf-8")
    names = load(f"translations/{language}.json")
    assert f"`{DOMAIN}.{SERVICE_CLEAR_SAVED_POSITION}`" in text
    entities = names["entity"]
    for name in (
        names["services"][SERVICE_CLEAR_SAVED_POSITION]["name"],
        names["options"]["step"]["init"]["data"]["ignore_position"],
        *(entities["number"][f"position_{slot}"]["name"] for slot in (1, 2)),
        *(entities["sensor"][f"position_{slot}"]["name"] for slot in (1, 2)),
        *(entities["button"][f"save_position_{slot}"]["name"] for slot in (1, 2)),
    ):
        assert f"**{name}**" in text, name


def test_changelog_describes_this_version() -> None:
    """The newest section belongs to the version in the manifest."""
    text = (FOLDER.parents[1] / "CHANGELOG.md").read_text("utf-8")
    newest = re.search(r"^## (.+)$", text, re.MULTILINE)
    assert newest is not None
    assert newest[1] == load("manifest.json")["version"]


def test_messages_are_translated() -> None:
    """The message in the settings has a title and says what to do."""
    options = load("translations/en.json")["options"]["step"]["init"]["data"]
    issue = load("translations/en.json")["issues"][ISSUE_HIDDEN_TRAVEL_TIMES]
    assert issue["title"]
    assert f"**{options['ignore_position']}**" in issue["description"]
