"""Test the message about travel times that version 1.6.0 no longer shows."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components import selve_home_server
from custom_components.selve_home_server.const import DOMAIN
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from tests.gateway import MAC, Gateway

from .common import Find, Setup, position_of, refresh, state_of

SHUTTER, OTHER = "cm_0000006d", "cm_0000006e"
TIMES: dict[str, Any] = {"opening": 20.0, "closing": 21.0, "position": 50}


def issue_of(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    """Return the message about hidden travel times."""
    issue_id = f"hidden_travel_times_{entry.entry_id}"
    return ir.async_get(hass).async_get_issue(DOMAIN, issue_id)


async def change_options(
    hass: HomeAssistant, entry: MockConfigEntry, options: dict[str, Any]
) -> None:
    """Change the options and reload."""
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()


async def test_upgrade_from_1_5_5(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    gateway: Gateway,
    setup: Setup,
    entity_id: Find,
) -> None:
    """A commeo cover without a position keeps its times, and the user is told."""
    del gateway.devices["01"]["states"]["position"]
    registry = er.async_get(hass)
    unique_id = f"{MAC}_{SHUTTER}_opening_time"
    # Version 1.5.5 has added it
    registry.async_get_or_create("number", DOMAIN, unique_id)
    entry = await setup({SHUTTER: TIMES, "iv_01": TIMES})
    assert registry.async_get_entity_id("number", DOMAIN, unique_id) is None
    issue = issue_of(hass, entry)
    assert issue is not None
    assert issue.active
    assert issue.severity is ir.IssueSeverity.WARNING
    # Not the iveo cover, which shows its times
    assert issue.translation_placeholders == {
        "covers": "- Schlafzimmer links",
        "server": "SELVE-Home",
    }
    # The position is still calculated
    assert position_of(hass, entity_id("cover", SHUTTER)) == 50

    # The times survive updates and reloads
    await refresh(hass, entry)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    saved = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"][SHUTTER]
    assert (saved["opening"], saved["closing"]) == (20.0, 21.0)
    assert issue_of(hass, entry) is not None

    # The option brings everything back
    await change_options(hass, entry, {"ignore_position": True})
    assert issue_of(hass, entry) is None
    for direction, seconds in (("opening", "20.0"), ("closing", "21.0")):
        number = entity_id("number", f"{SHUTTER}_{direction}_time")
        assert state_of(hass, number).state == seconds
    assert position_of(hass, entity_id("cover", SHUTTER)) == 50


@pytest.mark.parametrize(
    "travel",
    [
        None,
        {"iv_01": TIMES},
        {SHUTTER: {"position": 50, "motor_position_1": 40}},
        {SHUTTER: {"opening": 0, "closing": 0}},
        # A device that the server no longer knows
        {"cm_00000099": TIMES},
    ],
)
async def test_no_message_without_hidden_times(
    hass: HomeAssistant, setup: Setup, travel: dict[str, Any] | None
) -> None:
    """Nobody has to do anything then."""
    assert issue_of(hass, await setup(travel)) is None


async def test_ignored_message_stays_ignored(hass: HomeAssistant, setup: Setup) -> None:
    """A reload does not bring it back. A single travel time is enough for it."""
    entry = await setup({SHUTTER: {"opening": 20.0}})
    issue = issue_of(hass, entry)
    assert issue is not None
    ir.async_ignore_issue(hass, DOMAIN, issue.issue_id, True)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    issue = issue_of(hass, entry)
    assert issue is not None
    assert issue.dismissed_version is not None


async def test_message_follows_the_devices(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """It names the covers that exist, and disappears together with the last one."""
    entry = await setup({SHUTTER: TIMES, OTHER: TIMES})
    issue = issue_of(hass, entry)
    assert issue is not None
    assert issue.translation_placeholders is not None
    covers = "- Schlafzimmer links\n- Schlafzimmer rechts"
    assert issue.translation_placeholders["covers"] == covers
    cover = er.async_get(hass).async_get(entity_id("cover", OTHER))
    assert cover is not None
    assert cover.device_id is not None
    dr.async_get(hass).async_update_device(cover.device_id, name_by_user="Bad")
    left = gateway.devices.pop("01")
    await refresh(hass, entry)
    issue = issue_of(hass, entry)
    assert issue is not None
    assert issue.translation_placeholders is not None
    assert issue.translation_placeholders["covers"] == "- Bad"
    del gateway.devices["03"]
    await refresh(hass, entry)
    assert issue_of(hass, entry) is None
    gateway.devices["01"] = left
    await refresh(hass, entry)
    assert issue_of(hass, entry) is not None


@pytest.mark.parametrize("is_ignored", [False, True])
async def test_message_of_a_disabled_integration(
    hass: HomeAssistant, setup: Setup, is_ignored: bool
) -> None:
    """Nobody can turn on the option then. But what the user has ignored stays so."""
    entry = await setup({SHUTTER: TIMES})
    issue = issue_of(hass, entry)
    assert issue is not None
    ir.async_ignore_issue(hass, DOMAIN, issue.issue_id, is_ignored)
    entries = hass.config_entries
    await entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    assert (issue_of(hass, entry) is not None) == is_ignored
    await entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done()
    issue = issue_of(hass, entry)
    assert issue is not None
    assert (issue.dismissed_version is not None) == is_ignored


async def test_message_links_to_the_readme(hass: HomeAssistant, setup: Setup) -> None:
    """GitHub makes the anchor from a heading, so a new heading would break it."""
    issue = issue_of(hass, await setup({SHUTTER: TIMES}))
    assert issue is not None
    assert issue.learn_more_url is not None
    page, _, anchor = issue.learn_more_url.partition("#")
    folder = Path(selve_home_server.__file__).parent
    manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
    assert page == manifest["documentation"]
    readme = (folder.parents[1] / "README.md").read_text("utf-8")
    headings = re.findall(r"^#+ (.+)$", readme, re.MULTILINE)
    assert anchor in {
        re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        for heading in headings
    }


async def test_enabled_sensor_survives_the_option(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """Whoever used the sensors in version 1.6.0 gets them back without the option."""
    registry = er.async_get(hass)
    entry = await setup({SHUTTER: {"motor_position_1": 40}})
    sensor = entity_id("sensor", f"{SHUTTER}_position_1")
    registry.async_update_entity(sensor, disabled_by=None)
    await change_options(hass, entry, {"ignore_position": True})
    assert registry.async_get(sensor) is None
    await change_options(hass, entry, {})
    assert entity_id("sensor", f"{SHUTTER}_position_1") == sensor
    assert state_of(hass, sensor).state == "60"


async def test_message_disappears_with_the_integration(
    hass: HomeAssistant, setup: Setup
) -> None:
    """Without the integration, nobody could turn on the option."""
    entry = await setup({SHUTTER: TIMES})
    assert issue_of(hass, entry) is not None
    await hass.config_entries.async_remove(entry.entry_id)
    assert issue_of(hass, entry) is None
