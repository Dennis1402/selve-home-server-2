"""Diagnostics of the SELVE Home Server 2 integration."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant

from .coordinator import SelveConfigEntry

REDACT_ENTRY = {CONF_HOST, CONF_PASSWORD}
REDACT_STATES = {"auth", "key", "mac", "name", "password", "pin", "serial", "token"}
# People attach this file to public issues. So a field that a new firmware adds is
# redacted until somebody has checked it.
SAFE_INFO = {
    *("cfg", "hwv", "io", "locked", "mem", "mfv", "mhv", "msv", "rssi"),
    *("server", "start", "time", "vid"),
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SelveConfigEntry
) -> dict[str, Any]:
    """Return what is needed to find out why a device is not recognized."""
    coordinator = entry.runtime_data
    info = dict(coordinator.data.info.raw)
    return {
        "data": async_redact_data(dict(entry.data), REDACT_ENTRY),
        "options": dict(entry.options),
        "gateway": async_redact_data(info, info.keys() - SAFE_INFO),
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
        "raw_states": async_redact_data(coordinator.raw_states, REDACT_STATES),
    }
