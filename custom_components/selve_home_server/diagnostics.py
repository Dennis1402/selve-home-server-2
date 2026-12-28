"""Diagnostics of the SELVE Home Server 2 integration."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant

from .const import CONF_IVEO_SWITCHES
from .coordinator import SelveConfigEntry, SelveCoordinator

REDACT_ENTRY = {CONF_HOST, CONF_PASSWORD}
# People attach this file to public issues. So a field that a new firmware adds is
# redacted until somebody has checked it.
SAFE_INFO = {
    *("cfg", "hwv", "io", "locked", "mem", "mfv", "mhv", "msv", "rssi"),
    *("server", "start", "time", "vid"),
}
# The same for a device. Its radio address becomes a number.
SAFE_DEVICE = {
    *("adr", "cid", "config", "deviceType", "eType", "group", "sid", "state"),
    *("sys", "type"),
}
# The state of a device is a group of these, or a single text for iveo
STATE_GROUPS = {"state", "states"}
SAFE_STATES = {
    *("current", "flags", "position", "run_state", "state", "target", "timeout"),
    *("illumination", "light_state", "rain_state", "s1", "s2", "s3", "temp"),
    *("temp_state", "wind", "wind_state"),
}


def _only_safe(raw: Mapping[Any, Any], safe: set[str]) -> dict[str, Any]:
    """Redact all fields that are not known, or not a single value as expected."""
    cleaned: dict[str, Any] = {str(name): REDACTED for name in raw}
    for name in raw.keys() & safe:
        if not isinstance(raw[name], (Mapping, list)):
            cleaned[name] = raw[name]
    return cleaned


def _clean_state(raw: Any) -> Any:
    """Return an entry of the device list without anything unknown."""
    if not isinstance(raw, Mapping):
        return REDACTED
    groups = {
        name: _only_safe(value, SAFE_STATES)
        for name, value in raw.items()
        if name in STATE_GROUPS and isinstance(value, Mapping)
    }
    return {**_only_safe(raw, SAFE_DEVICE), **groups}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SelveConfigEntry
) -> dict[str, Any]:
    """Return what is needed to find out why a device is not recognized.

    Most people need this file when something fails. So it also has to work if the
    server has never answered.
    """
    coordinator: SelveCoordinator | None = getattr(entry, "runtime_data", None)
    data = coordinator.data if coordinator else None
    info = dict(data.info.raw) if data else {}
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

    raw_states = [
        hide_in_state(_clean_state(raw))
        for raw in (coordinator.raw_states if coordinator else [])
    ]
    if CONF_IVEO_SWITCHES in options:
        options[CONF_IVEO_SWITCHES] = [
            hide_in_key(key) for key in options[CONF_IVEO_SWITCHES]
        ]
    result: dict[str, Any] = {
        "data": async_redact_data(dict(entry.data), REDACT_ENTRY),
        "options": options,
        "state": entry.state.value,
        "gateway": _only_safe(info, SAFE_INFO),
        "raw_states": raw_states,
    }
    if coordinator is None:
        return result
    interval = coordinator.update_interval
    return {
        **result,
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
            for key, device in (data.devices if data else {}).items()
        },
    }
