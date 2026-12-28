"""Test the parser with the examples from SELVE's API documentation."""

from random import Random
from typing import Any

import pytest

from custom_components.selve_home_server.api import (
    SelveAuthError,
    SelveResponseError,
    parse_response,
)
from custom_components.selve_home_server.models import (
    DeviceFlags,
    DeviceKind,
    LightState,
    RunState,
    needs_details,
    parse_details,
    parse_gateway_info,
    parse_states,
)
from custom_components.selve_home_server.travel import (
    CLOSING,
    OPENING,
    TravelEstimator,
    TravelTimes,
)

SHUTTER = {
    "type": "CM",
    "sid": "03",
    "adr": "0000006D",
    "deviceType": "00",
    "eType": "5",
    "cid": "02",
    "states": {"run_state": "0", "position": "96", "flags": "0050", "timeout": "0"},
    "group": "02",
}
PLUG = {
    "type": "CM",
    "sid": "02",
    "adr": "007FE604",
    "deviceType": "00",
    "eType": "16",
    "cid": "01",
    "states": {"state": "0", "flags": "0000", "timeout": "0"},
}
SENSOR = {
    "type": "CM",
    "sid": "05",
    "adr": "00D88019",
    "deviceType": "01",
    "cid": "00",
    "states": {
        "flags": "0002",
        "wind_state": "1",
        "rain_state": "0",
        "temp_state": "0",
        "light_state": "3",
        "temp": "-",
        "wind": "0.00",
        "s1": "0.00",
        "s2": "0.00",
        "s3": "0.00",
        "illumination": "816.00",
    },
}
IVEO = {"type": "IV", "sid": "04", "adr": "01", "config": "103,202", "state": "?"}
GROUP = {
    "type": "SGROUP",
    "sid": "02",
    "adr": "00000002",
    "sys": "CM",
    "deviceType": "02",
    "name": "dGVzdA==",
}
PLUG_CONFIG = {
    "info": {"configurable": {"name": "Adapter Plug"}},
    "config": {
        "configurable": {"type": "16"},
        "not_configurable": {"firmware": "17.12.04.01", "dev": "20"},
    },
}


def test_documented_devices() -> None:
    """All documented devices are recognized."""
    devices = parse_states(
        [SHUTTER, PLUG, SENSOR, IVEO, GROUP, {"type": "TASK", "sid": "1", "adr": "1"}],
        {"cm_007fe604": parse_details(PLUG_CONFIG)},
    )
    assert len(devices) == 5

    shutter = devices["cm_0000006d"]
    assert shutter.kind is DeviceKind.COVER
    assert shutter.position == 96
    assert shutter.run_state is RunState.STOPPED
    assert shutter.flags == DeviceFlags.SENSOR_LEARNED | DeviceFlags.AUTOMATIC
    assert shutter.group_sids == {"02"}

    plug = devices["cm_007fe604"]
    assert plug.is_plug
    assert plug.is_on
    assert plug.name == "Adapter Plug"

    sensor = devices["cm_00d88019"]
    assert sensor.kind is DeviceKind.SENSOR
    assert not sensor.flags
    assert sensor.readings is not None
    assert sensor.readings.battery_low
    assert sensor.readings.temperature is None
    assert sensor.readings.light is LightState.NORMAL
    assert sensor.readings.illuminance == 816

    assert devices["iv_01"].reported_closed is None
    assert devices["group_cm_00000002"].name == "test"


def test_responses() -> None:
    """Both forms of the envelope are understood."""
    assert parse_response('{"XC_SUC": [1]}') == [1]
    assert parse_response("{XC_SUC}[1]") == [1]
    assert parse_response("{XC_SUC}") == {}
    with pytest.raises(SelveResponseError):
        parse_response("{XC_ERR}internal error")
    with pytest.raises(SelveAuthError):
        parse_response('{"XC_ERR": {"msg": "wrong password"}}')
    with pytest.raises(SelveResponseError):
        parse_response("<html>")


def test_travel_estimate() -> None:
    """A position follows from the time a cover has been moving."""
    times = TravelTimes(opening=20, closing=10)
    estimator = TravelEstimator()
    estimator.start(OPENING, times, now=0)
    assert estimator.position(5) is None
    assert estimator.position(20) == 100

    assert estimator.start(CLOSING, times, now=30, target=40) == pytest.approx(6)
    assert estimator.position(33) == pytest.approx(70)
    estimator.stop(34)
    assert estimator.position(99) == pytest.approx(60)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("dGVzdA==", "test"),
        ("S8O8Y2hl", "Küche"),
        ("Küche", "Küche"),
        ("Alle Rollladen", "Alle Rollladen"),
        # Plain names that are also valid base64, with and without control characters
        ("Alle", "Alle"),
        ("Side", "Side"),
        ("Kids", "Kids"),
        ("Rita", "Rita"),
        ("Mil2", "Mil2"),
        # Encoded names that need no padding, also with symbols
        ("R2FydGVu", "Garten"),
        ("QmFk", "Bad"),
        ("T0cx", "OG1"),
        ("S8O8Y2hlICYgQmFk", "Küche & Bad"),
        # Encoded names with a line break at the end, and with an unusual space
        ("QWxsZQo=", "Alle"),
        ("QWxsZcKgQXVmYW4=", "Alle Aufan"),
        ("", None),
        (None, None),
        ("a\nb" + "c" * 500, "a b" + "c" * 97),
    ],
)
def test_group_names(name: str | None, expected: str | None) -> None:
    """Group names are read with and without base64."""
    devices = parse_states([{**GROUP, "name": name}])
    assert devices["group_cm_00000002"].name == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"deviceType": "00", "eType": "5"}, False),
        ({"deviceType": 0, "eType": 15}, False),
        # A plug and a light actuator look the same
        ({"deviceType": "00", "eType": "16"}, True),
        ({"deviceType": "00"}, True),
        ({"deviceType": "00", "eType": "-"}, True),
        # A sensor has no profile, and is known by its type
        ({"deviceType": "01"}, False),
    ],
)
def test_devices_that_need_their_details(raw: dict[str, Any], expected: bool) -> None:
    """Only for these, the start has to wait for another answer."""
    assert needs_details(raw) is expected


def test_unknown_devices() -> None:
    """Unknown devices are skipped, and unknown profiles get the closest kind."""
    devices = parse_states(
        [
            {"type": "HM", "sid": "20", "adr": "78E53C"},
            {"type": "NEW", "sid": "21", "adr": "1"},
            {"sid": "22"},
            {**GROUP, "deviceType": "07", "adr": "3"},
            {**GROUP, "sys": "HM", "adr": "4"},
            {**SHUTTER, "eType": "9", "adr": "5"},
            {**PLUG, "eType": "25", "adr": "6"},
            None,
            "text",
            [],
        ]
    )
    assert {key: device.kind for key, device in devices.items()} == {
        "cm_5": DeviceKind.COVER,
        "cm_6": DeviceKind.SWITCH,
    }


def test_incomplete_devices() -> None:
    """Missing or senseless values do not cost the device."""
    devices = parse_states(
        [
            {"type": "CM", "sid": "1", "adr": "1"},
            {**SHUTTER, "adr": "2", "states": None},
            {**SHUTTER, "adr": "3", "states": {"position": "250", "run_state": "7"}},
            {**SENSOR, "adr": "4", "states": {"temp_state": "1", "temp": "nan"}},
        ]
    )
    assert len(devices) == 4
    assert devices["cm_3"].position is None
    assert devices["cm_3"].run_state is None
    readings = devices["cm_4"].readings
    assert readings is not None
    assert readings.temperature is None


@pytest.mark.parametrize("start", [0, -5, 99999999999999, "x", None, "1e300"])
def test_senseless_start(start: object) -> None:
    """A senseless start time is no start time."""
    info = parse_gateway_info({"mac": "40-66-7a-00-89-2c", "start": start})
    assert info is not None
    assert info.started is None


def test_random_answers() -> None:
    """No combination of values makes the parser fail."""
    values: list[Any] = [
        *(None, "", 0, 1, -1, 1.5, True, "-", "0", "1", "2", "9" * 400, "1e400"),
        *("zz", "ä", "\x00", [], {}, [1], {"a": 1}, "CM", "IV", "open", "nan"),
    ]
    keys = (
        "type",
        "sid",
        "adr",
        "sys",
        "deviceType",
        "eType",
        "group",
        "name",
        "state",
    )
    states = ("run_state", "position", "state", "flags", "timeout", "wind_state")
    states += ("rain_state", "temp_state", "light_state", "temp", "wind", "s1")
    random = Random(1)
    for _ in range(20_000):
        raw = {key: random.choice(values) for key in keys if random.random() < 0.8}
        raw["type"] = random.choice(["CM", "IV", "SGROUP", raw.get("type")])
        raw["states"] = {key: random.choice(values) for key in states}
        raw["info"] = raw["config"] = random.choice([raw["states"], None, []])
        parse_states([raw])
        parse_details(raw)
        parse_gateway_info(raw)


def test_firmware_1_14() -> None:
    """Firmware 1.14.1 differs from the documentation (issue 4)."""
    device = parse_states(
        [
            {
                "type": "CM",
                "sid": "08",
                "adr": "00012345",
                "cid": "00",
                "deviceType": "00",
                "eType": "5",
                "state": {
                    "position": 43,
                    "run_state": 0,
                    "current": 57,
                    "target": 57,
                    "flags": "0000",
                    "timeout": 0,
                },
                "group": "0C0D",
            }
        ]
    )["cm_00012345"]
    assert device.kind is DeviceKind.COVER
    assert device.position == 43
    assert device.run_state is RunState.STOPPED
    assert device.group_sids == {"0C", "0D"}


@pytest.mark.parametrize(
    ("group", "expected"),
    [
        ("0A", {"0A"}),
        ("0C0D", {"0C", "0D"}),
        ("0C,0D", {"0C", "0D"}),
        ("0C 0D 1F", {"0C", "0D", "1F"}),
        (["0C", "0D"], {"0C", "0D"}),
        (10, {"10"}),
        ("", set()),
        (None, set()),
    ],
)
def test_groups_of_a_device(group: object, expected: set[str]) -> None:
    """A device can be in several groups, for commeo and for iveo."""
    iveo = {"type": "IV", "sid": "04", "adr": "01", "state": "open"}
    devices = parse_states([{**SHUTTER, "group": group}, {**iveo, "group": group}])
    assert [device.group_sids for device in devices.values()] == [expected] * 2
