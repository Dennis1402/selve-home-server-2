"""Diagnostics of the SELVE Home Server 2 integration."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant

from .coordinator import SelveConfigEntry

REDACT_ENTRY = {CONF_HOST, CONF_PASSWORD}
REDACT_INFO = {"dns", "gw", "ip", "loc", "mac", "ntp", "serial", "sid", "sn", "wifi"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SelveConfigEntry
) -> dict[str, Any]:
    """Return what is needed to find out why a device is not recognized."""
    coordinator = entry.runtime_data
    return {
        "data": async_redact_data(dict(entry.data), REDACT_ENTRY),
        "options": dict(entry.options),
        "gateway": async_redact_data(dict(coordinator.data.info.raw), REDACT_INFO),
        "last_update_success": coordinator.last_update_success,
        "recognized": {
            key: {
                "kind": device.kind.value,
                "profile": device.profile,
                "hardware": device.hardware,
                "position": device.position,
                "travel_times": asdict(coordinator.travel_times(key)),
                "is_group": device.is_group,
            }
            for key, device in coordinator.data.devices.items()
        },
        "raw_states": coordinator.raw_states,
    }
