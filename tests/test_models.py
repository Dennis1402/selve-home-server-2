"""Test the parser with the examples from SELVE's API documentation."""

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
    parse_details,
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
