"""Fixtures for tests inside Home Assistant."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.selve_home_server.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from tests.gateway import MAC, PASSWORD, Gateway

from .common import Find, Setup


@pytest.fixture(autouse=True)
def _custom_integration(enable_custom_integrations: None) -> None:
    """Let Home Assistant load the integration from this repository."""


@pytest.fixture
async def gateway(hass: HomeAssistant, socket_enabled: None) -> AsyncIterator[Gateway]:
    """Run a simulated Home Server."""
    server = Gateway()
    await server.server.start_server()
    yield server
    await server.server.close()


@pytest.fixture
def setup(hass: HomeAssistant, gateway: Gateway, hass_storage: dict[str, Any]) -> Setup:
    """Return a function that sets up the integration."""

    async def run(
        travel: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
        **data: Any,
    ) -> MockConfigEntry:
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id=MAC,
            title="SELVE-Home",
            data={"host": gateway.host, "password": PASSWORD, **data},
            options=options or {},
        )
        if travel is not None:
            key = f"{DOMAIN}.{entry.entry_id}"
            hass_storage[key] = {"version": 1, "key": key, "data": travel}
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry

    return run


@pytest.fixture
def no_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Report an interruption at once, like one that lasts longer."""
    monkeypatch.setattr("custom_components.selve_home_server.coordinator.MAX_GAP", 0)


@pytest.fixture
def entity_id(hass: HomeAssistant) -> Find:
    """Return a function that finds an entity by platform and key."""

    def find(platform: str, key: str) -> str:
        found = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{MAC}_{key}")
        assert found is not None, f"{platform} {key} does not exist"
        return found

    return find
