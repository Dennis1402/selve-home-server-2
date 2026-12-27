"""Diagnostics of the SELVE Home Server 2 integration."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant

from .const import CONF_IVEO_SWITCHES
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
    options = dict(entry.options)

    # Radio addresses become numbers. The same address always gets the same number,
    # so the parts of the file still show which entries belong together.
    numbers: defaultdict[str, str] = defaultdict(lambda: f"address{len(numbers) + 1}")

    def hide_in_state(raw: Any) -> Any:
        if not isinstance(raw, Mapping) or raw.get("adr") in (None, ""):
            return raw
        return {**raw, "adr": numbers[str(raw["adr"]).strip().lower()]}

    def hide_in_key(key: str) -> str:
        system, _, address = key.rpartition("_")
        return f"{system}_{numbers[address]}"

    raw_states = [hide_in_state(raw) for raw in coordinator.raw_states]
    if CONF_IVEO_SWITCHES in options:
        options[CONF_IVEO_SWITCHES] = [
            hide_in_key(key) for key in options[CONF_IVEO_SWITCHES]
        ]
    interval = coordinator.update_interval
    return {
        "data": async_redact_data(dict(entry.data), REDACT_ENTRY),
        "options": options,
        "gateway": async_redact_data(info, info.keys() - SAFE_INFO),
        "last_update_success": coordinator.last_update_success,
        "coordinator": {
            "is_busy": coordinator.is_busy,
            "update_interval": interval.total_seconds() if interval else None,
            "consecutive_failures": coordinator.consecutive_failures,
            "failed_details": coordinator.failed_details,
        },
        "recognized": {
            hide_in_key(key): {
                "kind": device.kind.value,
                "profile": device.profile,
                "hardware": device.hardware,
                "position": device.position,
                "position_source": coordinator.position_source(device),
                "travel_times": asdict(coordinator.travel_times(key)),
                "manages_positions": coordinator.manages_positions(device),
                "saved_positions": coordinator.stored_positions(key),
                "is_group": device.is_group,
            }
            for key, device in coordinator.data.devices.items()
        },
        "raw_states": async_redact_data(raw_states, REDACT_STATES),
    }
