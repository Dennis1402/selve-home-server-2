"""Data model of the SELVE Home Server 2 and parsing of its responses.

This module has no dependency on Home Assistant, so it can be tested on its own.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
import contextlib
from dataclasses import dataclass, field, fields
from enum import IntEnum, IntFlag, StrEnum
import re
from typing import Any
import unicodedata


class SelveSystem(StrEnum):
    """Radio system a device belongs to."""

    COMMEO = "CM"
    IVEO = "IV"


class DeviceKind(StrEnum):
    """What a device is, independent of the radio system."""

    COVER = "cover"
    SWITCH = "switch"
    SENSOR = "sensor"


class ActuatorProfile(IntEnum):
    """Profile of an actuator (``eType``)."""

    BLIND_INSIDE = 0
    BLIND_OUTSIDE = 1
    AWNING_INSIDE = 2
    AWNING_OUTSIDE = 3
    AWNING_BUSINESS = 4
    ROLLER_SHUTTER = 5
    WINDOW = 6
    FOLDING_SHUTTER = 7
    LIGHT_NIGHT = 16
    LIGHT_DUSK = 17
    HEATING = 18
    COOLING = 19
    SWITCH = 20
    SWITCH_SUN = 21


BLIND_PROFILES = frozenset(
    {ActuatorProfile.BLIND_INSIDE, ActuatorProfile.BLIND_OUTSIDE}
)
AWNING_PROFILES = frozenset(
    {
        ActuatorProfile.AWNING_INSIDE,
        ActuatorProfile.AWNING_OUTSIDE,
        ActuatorProfile.AWNING_BUSINESS,
    }
)

# Profiles 0-15 are motors, 16-31 are switching actuators.
FIRST_SWITCH_PROFILE = 16

# What the name of a commeo device without one starts with, in every language
SUBSTITUTE_NAME = "commeo "

# Hardware type (``dev``) of the plug in the API documentation. The profile alone
# does not identify a plug, because it only tells how the plug is used: the one in
# the documentation has the profile LIGHT_NIGHT.
PLUG_HARDWARE = "20"


class RunState(IntEnum):
    """Movement of a motor (``run_state``)."""

    STOPPED = 0
    MOVING_UP = 1
    MOVING_DOWN = 2


class DeviceFlags(IntFlag):
    """Bits of the ``flags`` field of actuators, sent as a hexadecimal string."""

    TIMEOUT = 1 << 0
    OVERLOAD = 1 << 1
    OBSTACLE = 1 << 2
    EMERGENCY = 1 << 3
    SENSOR_LEARNED = 1 << 4
    SENSOR_LOST = 1 << 5
    AUTOMATIC = 1 << 6
    REMOVED = 1 << 7
    WIND_ALARM = 1 << 8
    RAIN_ALARM = 1 << 9
    FROST_ALARM = 1 << 10


NO_FLAGS = DeviceFlags(0)

# Limits for texts of the server, which end up in names, messages and the log
MAX_TEXT = 100
# What a commeo motor reports, as far as it is known
MOTOR_VALUES = ("position", "run_state", "current", "target", "flags", "timeout")
# No value of the API gets near this
MAX_NUMBER = 1e15
# Last second of the year 9999, the end of what datetime can represent
MAX_TIMESTAMP = 253402300799

# To tell plain group names from encoded ones. Encoded names hardly ever look like
# an ordinary word, so more symbols are plausible in what the others decode to.
PLAIN_WORD = re.compile(r"[A-Z]?[a-z]+[0-9]*")
SEPARATORS = frozenset("-./_")
NAME_SYMBOLS = frozenset("&'()+,:#!")


class SensorFlags(IntFlag):
    """Bits of the ``flags`` field of sensors, which differ from actuators."""

    TIMEOUT = 1 << 0
    BATTERY_LOW = 1 << 1
    TEST_MODE = 1 << 2
    SERVICE_MODE = 1 << 3


class LightState(IntEnum):
    """Brightness class reported by a commeo sensor (``light_state``)."""

    DARK = 1
    TWILIGHT = 2
    NORMAL = 3
    SUNNY = 4


@dataclass(frozen=True, slots=True, kw_only=True)
class SensorReadings:
    """Values of a commeo sensor. ``None`` means the sensor has no such value."""

    temperature: float | None = None
    wind_speed: float | None = None
    illuminance: float | None = None
    sun_1: float | None = None
    sun_2: float | None = None
    sun_3: float | None = None
    light: LightState | None = None
    rain: bool | None = None
    wind_alarm: bool | None = None
    battery_low: bool = False

    @property
    def available(self) -> frozenset[str]:
        """Return the names of the values that exist."""
        return frozenset(
            entry.name
            for entry in fields(self)
            if getattr(self, entry.name) is not None
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class DeviceDetails:
    """Result of ``GetConfig`` for one device."""

    name: str | None = None
    firmware: str | None = None
    profile: int | None = None
    hardware: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class SelveDevice:
    """A device or group known to the Home Server."""

    key: str
    sid: str
    address: str
    system: SelveSystem
    kind: DeviceKind
    is_group: bool = False
    name: str | None = None
    firmware: str | None = None
    profile: int | None = None
    hardware: str | None = None
    group_sids: frozenset[str] = field(default_factory=frozenset)
    flags: DeviceFlags = NO_FLAGS
    # Motors
    run_state: RunState | None = None
    position: int | None = None
    """Position as the Home Server counts it: 0 is up/retracted, 100 is down."""
    reported_closed: bool | None = None
    """Last known end position of an iveo device. The server only guesses it."""
    # Switching actuators
    is_on: bool | None = None
    # Sensors
    readings: SensorReadings | None = None

    @property
    def is_awning(self) -> bool:
        """Return True for awnings, which are "open" when extended."""
        return self.profile in AWNING_PROFILES

    @property
    def is_blind(self) -> bool:
        """Return True for blinds with slats."""
        return self.profile in BLIND_PROFILES

    @property
    def is_plug(self) -> bool:
        """Return True for plugs."""
        return self.kind is DeviceKind.SWITCH and self.hardware == PLUG_HARDWARE

    @property
    def has_feedback(self) -> bool:
        """Return True if the radio system reports the state back."""
        return self.system is SelveSystem.COMMEO


@dataclass(frozen=True, slots=True, kw_only=True)
class GatewayInfo:
    """Identity and network data of the Home Server (``/info``)."""

    unique_id: str
    name: str
    mac: str | None = None
    firmware: str | None = None
    hardware: str | None = None
    rssi: int | None = None
    started: int | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False)


def clean_text(value: Any, limit: int = MAX_TEXT) -> str:
    """Return a text of the server without line breaks and control characters."""
    text = "" if value is None else str(value)
    return "".join(c if c.isprintable() else " " for c in text).strip()[:limit]


def without_links(text: str) -> str:
    """Return a text that a form, which knows Markdown, shows without links or tags."""
    return re.sub(r"[\[\]<>`\\]|://|www\.", " ", text, flags=re.IGNORECASE)


def is_usable_id(value: str) -> bool:
    """Return True if an id of the server may become part of a registry.

    Home Assistant saves all devices of all integrations in one file. It could not
    write this file anymore with half of a surrogate pair in it, which JSON allows.
    """
    return 0 < len(value) <= MAX_TEXT and value.isprintable()


def to_int(value: Any) -> int | None:
    """Convert a value of the API to int. ``"-"`` and garbage become None."""
    number = to_float(value)
    return None if number is None else round(number)


def to_float(value: Any) -> float | None:
    """Convert a value of the API to float. ``"-"`` and garbage become None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(str(value).strip().replace(",", "."))
    except ValueError:
        return None
    # float() also accepts "nan" and "inf". And a huge number can become infinite when
    # it is converted to another unit, which Home Assistant refuses with an error.
    return number if abs(number) < MAX_NUMBER else None


def parse_flags(value: Any) -> int:
    """Convert the hexadecimal flags string, such as ``"0050"``."""
    try:
        # A negative number has all higher bits set, and with them all alarms
        return max(0, int(str(value).strip(), 16))
    except ValueError:
        return 0


def decode_group_name(value: Any) -> str | None:
    """Decode the base64 name of a group, keeping plain names as they are."""
    if not value:
        return None
    text = str(value).strip()
    # ValueError covers wrong base64, wrong UTF-8, and names with umlauts
    with contextlib.suppress(ValueError):
        decoded = base64.b64decode(text, validate=True).decode("utf-8").strip("\0\r\n")
        if _is_encoded_name(text, decoded):
            text = decoded
    return clean_text(text) or None


def _is_encoded_name(text: str, decoded: str) -> bool:
    """Return False if a plain name is valid base64 only by chance."""
    # "Alle" would become "\x02Y^", and "Side" would become "J'^"
    if any(unicodedata.category(char) == "Cc" for char in decoded):
        return False
    if text.endswith("="):
        # No plain name ends like this
        return True
    symbols = {c for c in decoded if c.isascii() and not c.isalnum() and c != " "}
    if PLAIN_WORD.fullmatch(text):
        return symbols <= SEPARATORS
    return symbols <= SEPARATORS | NAME_SYMBOLS


def device_key(raw: Mapping[str, Any]) -> str | None:
    """Return a key that stays the same as long as the device is taught in.

    The radio address is used because the ``sid`` can change when a device is
    taught in again.
    """
    kind = str(raw.get("type", "")).upper()
    address = str(raw.get("adr", "")).strip().lower()
    if not is_usable_id(address):
        return None
    if kind == "SGROUP":
        return f"group_{str(raw.get('sys', '')).lower()}_{address}"
    if kind in SelveSystem:
        return f"{kind.lower()}_{address}"
    return None


def describe_motor(entries: list[Any], key: str) -> str:
    """Return the values of a commeo motor as the server sent them, for the log."""
    for raw in entries:
        if isinstance(raw, Mapping) and device_key(raw) == key:
            states = raw.get("states") or raw.get("state")
            if isinstance(states, Mapping):
                return " ".join(
                    f"{name}={clean_text(states.get(name, '?'), 10)}"
                    for name in MOTOR_VALUES
                )
    return "?"


def needs_details(raw: Mapping[str, Any]) -> bool:
    """Return True if only ``GetConfig`` tells what a commeo device is.

    A plug has the same profile as other switching actuators, and an old firmware may
    not send the profile at all.
    """
    if to_int(raw.get("deviceType")) == 1:
        return False
    profile = to_int(raw.get("eType"))
    return profile is None or profile >= FIRST_SWITCH_PROFILE


def parse_details(raw: Mapping[str, Any]) -> DeviceDetails:
    """Parse the answer to ``GetConfig``."""

    def section(*path: str) -> Mapping[str, Any]:
        node: Any = raw
        for part in path:
            node = node.get(part) if isinstance(node, Mapping) else None
        return node if isinstance(node, Mapping) else {}

    name = clean_text(section("info", "configurable").get("name"))
    firmware = clean_text(section("config", "not_configurable").get("firmware"))
    return DeviceDetails(
        name=name or None,
        firmware=firmware or None,
        profile=to_int(section("config", "configurable").get("type")),
        hardware=clean_text(section("config", "not_configurable").get("dev")) or None,
    )


def parse_gateway_info(raw: Mapping[str, Any]) -> GatewayInfo | None:
    """Parse the answer to ``/info``. Return None if it identifies no gateway."""
    mac = re.sub(r"[^0-9a-f]", "", str(raw.get("mac") or "").lower())
    unique_id = (
        ":".join(mac[i : i + 2] for i in range(0, 12, 2)) if len(mac) == 12 else None
    )
    identity = unique_id or str(raw.get("sid") or "").strip()
    if not is_usable_id(identity):
        return None
    started = to_int(raw.get("start"))
    return GatewayInfo(
        unique_id=identity,
        name=clean_text(raw.get("name")) or "SELVE Home Server 2",
        mac=unique_id,
        firmware=clean_text(raw.get("msv")) or None,
        hardware=clean_text(raw.get("hwv")) or None,
        rssi=to_int(raw.get("rssi")),
        started=started if started and 0 < started <= MAX_TIMESTAMP else None,
        raw=raw,
    )


def parse_states(
    entries: list[Any],
    details: Mapping[str, DeviceDetails] | None = None,
    iveo_switches: frozenset[str] = frozenset(),
) -> dict[str, SelveDevice]:
    """Parse the answer to ``GetStates`` into devices by key.

    Entries of other systems, such as tasks or Homematic IP devices, are skipped.
    """
    details = details or {}
    devices: dict[str, SelveDevice] = {}
    for raw in entries:
        if not isinstance(raw, Mapping) or raw.get("sid") in (None, ""):
            continue
        if (key := device_key(raw)) is None or not is_usable_id(str(raw["sid"])):
            continue
        info = details.get(key, DeviceDetails())
        kind = str(raw["type"]).upper()
        if kind == "SGROUP":
            device = _parse_group(key, raw)
        elif kind == SelveSystem.COMMEO:
            device = _parse_commeo(key, raw, info)
        else:
            device = _parse_iveo(key, raw, info, key in iveo_switches)
        if device is not None:
            devices[key] = device
    return devices


def _parse_group(key: str, raw: Mapping[str, Any]) -> SelveDevice | None:
    system = str(raw.get("sys", "")).upper()
    # Groups: 1 is a group of switches, 2 is a group of motors
    kinds = {1: DeviceKind.SWITCH, 2: DeviceKind.COVER}
    kind = kinds.get(to_int(raw.get("deviceType")) or 0)
    if system not in SelveSystem or kind is None:
        return None
    return SelveDevice(
        key=key,
        sid=str(raw["sid"]),
        address=str(raw["adr"]),
        system=SelveSystem(system),
        kind=kind,
        is_group=True,
        name=decode_group_name(raw.get("name")),
    )


def _parse_group_sids(raw: Mapping[str, Any]) -> frozenset[str]:
    """Return the ids of all groups of a device, which are joined like ``0C0D``."""
    return frozenset(re.findall(r"[0-9A-Fa-f]{2}", str(raw.get("group") or "")))


def _parse_commeo(
    key: str, raw: Mapping[str, Any], details: DeviceDetails
) -> SelveDevice | None:
    # Firmware 1.14 sends "state" instead of the documented "states"
    states = raw.get("states") or raw.get("state")
    if not isinstance(states, Mapping):
        states = {}
    bits = parse_flags(states.get("flags"))
    is_sensor = to_int(raw.get("deviceType")) == 1
    # Bits 11-15 are reserved. Sensors share only the first bit with actuators.
    flags = DeviceFlags(bits & (DeviceFlags.TIMEOUT if is_sensor else 0x7FF))
    if to_int(states.get("timeout")):
        flags |= DeviceFlags.TIMEOUT
    common: dict[str, Any] = {
        "key": key,
        "sid": str(raw["sid"]),
        "address": str(raw["adr"]),
        "system": SelveSystem.COMMEO,
        "name": details.name,
        "firmware": details.firmware,
        "hardware": details.hardware,
        "flags": flags,
        "group_sids": _parse_group_sids(raw),
    }

    if is_sensor:
        return SelveDevice(
            kind=DeviceKind.SENSOR, readings=_parse_readings(states, bits), **common
        )

    profile = to_int(raw.get("eType"))
    if profile is None:
        profile = details.profile
    is_switch = (
        profile >= FIRST_SWITCH_PROFILE
        if profile is not None
        else "state" in states and "run_state" not in states
    )
    if is_switch:
        # The documentation defines 0 as on and 1 as off
        state = to_int(states.get("state"))
        return SelveDevice(
            kind=DeviceKind.SWITCH,
            profile=profile,
            is_on=None if state is None else state == 0,
            **common,
        )

    run_state = to_int(states.get("run_state"))
    position = to_int(states.get("position"))
    return SelveDevice(
        kind=DeviceKind.COVER,
        profile=profile,
        run_state=RunState(run_state) if run_state in list(RunState) else None,
        position=position if position is not None and 0 <= position <= 100 else None,
        **common,
    )


def _parse_iveo(
    key: str, raw: Mapping[str, Any], details: DeviceDetails, is_switch: bool
) -> SelveDevice:
    if details.profile is not None and details.profile >= FIRST_SWITCH_PROFILE:
        is_switch = True
    reported = {"open": False, "closed": True}
    return SelveDevice(
        key=key,
        sid=str(raw["sid"]),
        address=str(raw["adr"]),
        system=SelveSystem.IVEO,
        kind=DeviceKind.SWITCH if is_switch else DeviceKind.COVER,
        name=details.name,
        firmware=details.firmware,
        profile=details.profile,
        group_sids=_parse_group_sids(raw),
        reported_closed=reported.get(str(raw.get("state") or "").strip().lower()),
    )


def _parse_readings(states: Mapping[str, Any], flags: int) -> SensorReadings:
    """Parse sensor values. A ``*_state`` of 0 means there is no such sensor."""
    wind = to_int(states.get("wind_state")) or 0
    rain = to_int(states.get("rain_state")) or 0
    temperature = to_int(states.get("temp_state")) or 0
    light = to_int(states.get("light_state")) or 0

    def kilolux(name: str) -> float | None:
        value = to_float(states.get(name)) if light else None
        return None if value is None else value * 1000

    return SensorReadings(
        temperature=to_float(states.get("temp")) if temperature else None,
        wind_speed=to_float(states.get("wind")) if wind else None,
        illuminance=to_float(states.get("illumination")) if light else None,
        sun_1=kilolux("s1"),
        sun_2=kilolux("s2"),
        sun_3=kilolux("s3"),
        light=LightState(light) if light in list(LightState) else None,
        rain=rain == 2 if rain else None,
        wind_alarm=wind == 2 if wind else None,
        battery_low=bool(flags & SensorFlags.BATTERY_LOW),
    )
