"""The problems that the audit of version 1.3.0 found."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
import socket
from time import monotonic
from typing import Any
from unittest.mock import patch

from aiohttp import web
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.selve_home_server.const import DOMAIN
from custom_components.selve_home_server.diagnostics import (
    async_get_config_entry_diagnostics,
)
from homeassistant.components.diagnostics import DOMAIN as DIAGNOSTICS
from homeassistant.config_entries import SOURCE_DHCP, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.util import dt as dt_util
from tests.gateway import MAC, NAMES, PASSWORD, Gateway, motor

from .common import Find, Setup, call

FAST = {"iv_01": {"opening": 1.0, "closing": 1.0, "position": 100}}


async def test_plain_group_name(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """A group name with an umlaut does not stop the integration."""
    gateway.devices["10"]["name"] = "Küche"
    entry = await setup()
    assert entry.state is ConfigEntryState.LOADED


async def test_senseless_start_time(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A senseless start time does not cost the weather sensors."""
    gateway.info["start"] = 99999999999999
    await setup()
    assert entity_id("sensor", "cm_00d88019_illuminance")


async def test_travel_times_survive_reload(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """Values that were just entered are not lost by a reload."""
    entry = await setup()
    number = entity_id("number", "iv_01_opening_time")
    await call(hass, "number.set_value", number, value=18.7)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    state = hass.states.get(number)
    assert state is not None
    assert float(state.state) == 18.7


async def test_position_survives_reload_while_moving(
    hass: HomeAssistant, setup: Setup, entity_id: Find
) -> None:
    """After a reload during a full run, the position is the end of the run."""
    entry = await setup({"iv_01": {"opening": 20.0, "closing": 20.0, "position": 100}})
    cover = entity_id("cover", "iv_01")
    await call(hass, "cover.close_cover", cover)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    state = hass.states.get(cover)
    assert state is not None
    assert state.attributes["current_position"] == 0


async def test_position_button_cancels_planned_stop(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """The stop that was planned for a position does not hit the next run."""
    await setup({"iv_01": {**FAST["iv_01"], "saved_position_2": 0}})
    await call(
        hass, "cover.set_cover_position", entity_id("cover", "iv_01"), position=40
    )
    await call(hass, "button.press", entity_id("button", "iv_01_go_position_2"))
    await asyncio.sleep(0.9)
    assert [command for _, command, _ in gateway.commands] == ["moveDown", "moveDown"]


async def test_simultaneous_positions_leave_one_stop(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """Two positions at the same moment do not leave a forgotten stop behind."""
    await setup({"iv_01": {**FAST["iv_01"], "saved_position_1": 70}})
    gateway.delay = 0.05
    cover = entity_id("cover", "iv_01")
    await asyncio.gather(
        call(hass, "cover.set_cover_position", cover, position=40),
        call(hass, "button.press", entity_id("button", "iv_01_go_position_1")),
    )
    await asyncio.sleep(1.2)
    assert [command for _, command, _ in gateway.commands].count("stop") == 1


@pytest.mark.usefixtures("no_gap")
async def test_slower_polling_while_offline(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A server that went away during a movement is not asked every two seconds."""
    entry = await setup()
    await call(hass, "cover.close_cover", entity_id("cover", "cm_0000006d"))
    coordinator = entry.runtime_data
    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(seconds=2)
    gateway.mode = "http_500"
    for _ in range(5):
        await coordinator.async_refresh()
    assert coordinator.update_interval >= timedelta(seconds=60)
    gateway.mode = None
    await coordinator.async_refresh()
    assert coordinator.last_update_success


async def test_command_after_dropped_connection(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A command survives a connection that the server has closed."""
    await setup()
    gateway.drop_next = 1
    await call(hass, "cover.close_cover", entity_id("cover", "iv_01"))
    assert gateway.commands == [("04", "moveDown", None)]


async def test_other_server_at_the_address(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """Devices of another server are not mixed into this entry."""
    gateway.info["mac"] = "40-66-7a-ff-ff-ff"
    entry = await setup()
    assert entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("no_gap")
async def test_huge_answer(hass: HomeAssistant, gateway: Gateway, setup: Setup) -> None:
    """An answer without end is not loaded into memory."""
    entry = await setup()
    gateway.mode = "huge"
    await entry.runtime_data.async_refresh()
    assert "too large" in str(entry.runtime_data.last_exception)


@pytest.mark.usefixtures("no_gap")
async def test_password_and_forged_lines_stay_out_of_the_log(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An error text from the server cannot leak the password or forge a line."""
    entry = await setup()
    gateway.mode = "echo"
    # The text contains "auth", so check the plain error as well
    with patch("custom_components.selve_home_server.api._AUTH_HINTS", ()):
        await entry.runtime_data.async_refresh()
    assert not entry.runtime_data.last_update_success
    text = f"{caplog.text} {entry.runtime_data.last_exception}"
    assert PASSWORD not in text
    assert "\nERROR forged line" not in text


async def test_radio_addresses_stay_out_of_the_log(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """People post debug lines, so these name the device number instead (issue 4)."""
    package = f"custom_components.{DOMAIN}"
    caplog.set_level(logging.DEBUG, package)
    original = gateway._result

    async def repeat_address(name: str, request: Any) -> Any:
        if name != "GetConfig":
            return await original(name, request)
        address = request.query["adr"].lower()
        return web.json_response({"XC_ERR": {"msg": f"{address} is unknown"}})

    gateway._result = repeat_address  # type: ignore[method-assign]
    await setup()
    lines = [r.getMessage() for r in caplog.records if r.name.startswith(package)]
    text = "\n".join(lines).lower()
    assert "no configuration available for device '01': " in text
    assert "*** is unknown" in text
    assert [address for address in NAMES if address.lower() in text] == []


async def test_dhcp_does_not_move_a_working_server(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """A forged DHCP request cannot redirect a server that still answers."""
    entry = await setup()
    await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip="192.0.2.66", hostname="selve", macaddress=MAC.replace(":", "")
        ),
    )
    assert entry.data["host"] == gateway.host


async def test_diagnostics_hide_unknown_fields(
    hass: HomeAssistant, setup: Setup
) -> None:
    """Fields that a new firmware adds are redacted, and so are names."""
    assert DIAGNOSTICS
    entry = await setup()
    text = str(await async_get_config_entry_diagnostics(hass, entry))
    for secret in (PASSWORD, "wifi-name", "CLOUD-ID", "SERIAL-1"):
        assert secret not in text
    assert "token-of-new-firmware" not in text
    assert "QWxsZSBSb2xsbMOkZGVu" not in text


async def test_diagnostics_hide_radio_addresses(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """Placeholders replace the radio addresses, but the parts still match."""
    gateway.new_format = True
    entry = await setup(options={"iveo_switches": ["iv_01", "iv_gone"]})
    result = await async_get_config_entry_diagnostics(hass, entry)
    text = str(result).lower()
    for device in gateway.devices.values():
        address = device["adr"].lower()
        assert f"_{address}'" not in text
        assert f"'adr': '{address}'" not in text
        # The short addresses of iveo look like the ids of the devices
        assert len(address) < 8 or address not in text
    assert "gone" not in text

    raw = {item["sid"]: item["adr"] for item in result["raw_states"] if "sid" in item}
    assert len(set(raw.values())) == 9
    recognized = result["recognized"]
    assert len(recognized) == 9
    assert recognized[f"cm_{raw['03']}"]["position"] == 100
    assert recognized[f"group_cm_{raw['10']}"]["is_group"]
    assert recognized[f"iv_{raw['04']}"]["kind"] == "switch"
    assert result["options"]["iveo_switches"][0] == f"iv_{raw['04']}"


@pytest.mark.usefixtures("no_gap")
async def test_diagnostics_show_the_connection(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """The file shows how the updates went, and nothing that identifies the user."""
    entry = await setup()
    coordinator = entry.runtime_data
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["coordinator"] == {
        "is_busy": False,
        "update_interval": 15.0,
        "consecutive_failures": 0,
        "failed_details": 0,
    }

    # The simulated server has no configuration for this one
    gateway.devices["09"] = motor("09", "00000099", "5", "0")
    await coordinator.async_refresh()
    gateway.mode = "http_500"
    for _ in range(2):
        await coordinator.async_refresh()
    coordinator._busy_until = monotonic() + 60
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["coordinator"] == {
        "is_busy": True,
        "update_interval": 30.0,
        "consecutive_failures": 2,
        "failed_details": 1,
    }
    for secret in ("00000099", gateway.host, PASSWORD):
        assert secret not in str(result)

    coordinator.update_interval = None
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["coordinator"]["update_interval"] is None


async def test_failed_save_is_not_forgotten(
    hass: HomeAssistant, hass_storage: dict[str, Any], setup: Setup
) -> None:
    """Values that could not be written are still waiting afterwards."""
    entry = await setup()
    coordinator = entry.runtime_data
    coordinator.async_store_travel("iv_01", opening=20.0)
    with (
        patch.object(coordinator._store, "async_save", side_effect=OSError),
        pytest.raises(OSError),
    ):
        await coordinator.async_save_now()
    assert coordinator._travel_changed
    await coordinator.async_save_now()
    assert not coordinator._travel_changed
    saved = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]
    assert saved["iv_01"]["opening"] == 20.0


async def test_discard_estimate(hass: HomeAssistant, setup: Setup) -> None:
    """Only the position is dropped, and an unknown device is no problem."""
    coordinator = (await setup()).runtime_data
    coordinator.async_discard_estimate("cm_gone")
    assert "cm_gone" not in coordinator._travel
    assert not coordinator._travel_changed
    coordinator.async_store_travel("cm_x", position=40.0, saved_position_1=70)
    coordinator.async_discard_estimate("cm_x")
    assert not coordinator.has_estimate("cm_x")
    assert coordinator.saved_position("cm_x", 1) == 70


async def test_flood_of_notices(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """A flood of UDP notices does not turn into a flood of requests."""
    await setup()
    before = gateway.count("GetStates")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        for _ in range(50):
            sender.sendto(b"{XC_EVT}", ("127.0.0.1", 1902))
            await asyncio.sleep(0)
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))
            await hass.async_block_till_done()
    assert before < gateway.count("GetStates") <= before + 12


async def test_sensor_value_that_appears_later(
    hass: HomeAssistant, gateway: Gateway, setup: Setup, entity_id: Find
) -> None:
    """A value that is missing at the start gets its entity later."""
    entry: MockConfigEntry = await setup()
    gateway.devices["05"]["states"].update(temp_state="1", temp="21.5")
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(entity_id("sensor", "cm_00d88019_temperature"))
    assert state is not None
    assert float(state.state) == 21.5


async def test_diagnostics_show_where_positions_come_from(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """The file tells reported, calculated and unknown positions apart."""
    for sid in ("03", "07"):
        del gateway.devices[sid]["states"]["position"]
    times = {"opening": 20.0, "closing": 20.0, "position": 40}
    entry = await setup({"iv_01": times, "cm_0000006e": times})

    async def sources() -> dict[str, tuple[str | None, bool]]:
        result = await async_get_config_entry_diagnostics(hass, entry)
        sids = {
            item["adr"]: item["sid"] for item in result["raw_states"] if "sid" in item
        }
        return {
            sids[key.rpartition("_")[2]]: (
                device["position_source"],
                device["manages_positions"],
            )
            for key, device in result["recognized"].items()
        }

    found = await sources()
    assert found["01"] == ("reported", False)
    # Saved times of a commeo cover still count if it reports no position
    assert found["03"] == ("estimated", False)
    assert found["07"] == ("unknown", False)
    assert found["04"] == ("estimated", True)
    # Neither a plug nor a group has a position of its own
    assert found["02"] == found["10"] == (None, False)
    entry.runtime_data.async_forget_position("iv_01")
    assert (await sources())["04"] == ("unknown", True)
