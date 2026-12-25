"""Helpers for tests inside Home Assistant."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant, State

type Setup = Callable[..., Awaitable[MockConfigEntry]]
type Find = Callable[[str, str], str]


async def call(hass: HomeAssistant, service: str, entity: str, **data: Any) -> None:
    """Call a service and wait for it."""
    domain, name = service.split(".")
    await hass.services.async_call(
        domain, name, {"entity_id": entity, **data}, blocking=True
    )


async def refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Fetch the state now."""
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


def state_of(hass: HomeAssistant, entity: str) -> State:
    """Return the state, which has to exist."""
    state = hass.states.get(entity)
    assert state is not None, entity
    return state


def position_of(hass: HomeAssistant, entity: str) -> int | None:
    """Return the position of a cover."""
    return state_of(hass, entity).attributes.get("current_position")
