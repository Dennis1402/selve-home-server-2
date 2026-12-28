"""Test the setup in the user interface."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

from aiohttp import ClientTimeout, web
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.selve_home_server import discovery
from custom_components.selve_home_server.const import DOMAIN
from custom_components.selve_home_server.discovery import FoundGateway
from custom_components.selve_home_server.models import MAX_TEXT
from homeassistant.config_entries import SOURCE_DHCP, SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from tests.gateway import MAC, PASSWORD, Gateway

from .common import Setup

CONFIG_FLOW = "custom_components.selve_home_server.config_flow"
SEARCH = f"{CONFIG_FLOW}.async_find_gateways"


@pytest.fixture(autouse=True)
def found() -> Iterator[list[FoundGateway]]:
    """Replace the search in the network."""
    gateways: list[FoundGateway] = []
    with patch(SEARCH, return_value=gateways):
        yield gateways


def dhcp(ip: str) -> DhcpServiceInfo:
    """Return what Home Assistant sees when the server asks for an address."""
    return DhcpServiceInfo(ip=ip, hostname="selve", macaddress=MAC.replace(":", ""))


async def start(hass: HomeAssistant) -> dict[str, Any]:
    """Open the form."""
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )


async def enter(hass: HomeAssistant, flow: Any, **values: Any) -> dict[str, Any]:
    """Fill in the form."""
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], values)
    await hass.async_block_till_done()
    return result


async def test_setup(
    hass: HomeAssistant, gateway: Gateway, found: list[FoundGateway]
) -> None:
    """A found server is set up."""
    found.append(FoundGateway(gateway.host, MAC, "SELVE-Home"))
    form = await start(hass)
    assert form["type"] is FlowResultType.FORM
    result = await enter(hass, form, host=gateway.host, password=PASSWORD)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "SELVE-Home"
    assert result["data"] == {"host": gateway.host, "password": PASSWORD}
    assert result["result"].unique_id == MAC


@pytest.mark.parametrize(
    ("values", "mode", "errors"),
    [
        ({"host": "192.168.1.5@evil.example"}, None, {"host": "invalid_host"}),
        ({"host": "https://192.168.1.5"}, None, {"host": "invalid_host"}),
        ({"host": "127.0.0.1:1"}, None, {"base": "cannot_connect"}),
        ({"password": "wrong"}, None, {"base": "invalid_auth"}),
        ({}, "garbage", {"base": "unexpected_answer"}),
        ({}, "http_500", {"base": "unexpected_answer"}),
    ],
)
async def test_errors_can_be_corrected(
    hass: HomeAssistant,
    gateway: Gateway,
    values: dict[str, str],
    mode: str | None,
    errors: dict[str, str],
) -> None:
    """After an error, the form stays open and the next try works."""
    form = await start(hass)
    gateway.mode = mode
    good = {"host": gateway.host, "password": PASSWORD}
    result = await enter(hass, form, **{**good, **values})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors
    gateway.mode = None
    result = await enter(hass, form, **good)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_same_server_twice(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """A server is set up only once."""
    await setup()
    result = await enter(hass, await start(hass), host=gateway.host, password=PASSWORD)
    assert result["reason"] == "already_configured"


async def test_dhcp_new_server(hass: HomeAssistant, gateway: Gateway) -> None:
    """A server seen by DHCP asks for its password only."""
    form = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=dhcp(gateway.host)
    )
    assert form["step_id"] == "discovery_confirm"
    result = await enter(hass, form, password=PASSWORD)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_dhcp_new_address(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """A new address is taken over when the old one no longer answers.

    The server has to identify itself first, and is asked without the password.
    """
    gateway.is_info_open = True
    entry = await setup(host="127.0.0.1:1")
    assert entry.state is ConfigEntryState.SETUP_RETRY
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=dhcp(gateway.host)
    )
    await hass.async_block_till_done()
    assert result["reason"] == "already_configured"
    assert gateway.requests[0] == "info"
    assert gateway.passwords[0] is None
    assert entry.data["host"] == gateway.host
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("info", "mode"),
    [
        pytest.param({"mac": "40-66-7a-ff-ff-ff"}, None, id="another server"),
        pytest.param({"mac": "", "sid": ""}, None, id="no id"),
        pytest.param({"mac": "40-66-7a", "sid": ""}, None, id="half an id"),
        pytest.param({"mac": ["40-66-7a-00-89-2c"] * 2}, None, id="malformed id"),
        pytest.param({}, "auth", id="password needed"),
        pytest.param({}, "redirect", id="redirect"),
        pytest.param({}, "hang", id="timeout"),
        pytest.param({}, "drop", id="connection error"),
        pytest.param({}, "http_500", id="server error"),
        pytest.param({}, "garbage", id="no server"),
        pytest.param({}, "huge", id="endless answer"),
    ],
)
async def test_dhcp_address_that_is_not_confirmed(
    hass: HomeAssistant,
    gateway: Gateway,
    setup: Setup,
    info: dict[str, Any],
    mode: str | None,
) -> None:
    """Anyone can forge a DHCP request, so the password does not go there."""
    gateway.is_info_open = mode != "auth"
    gateway.mode = mode
    gateway.info.update(info)
    entry = await setup(host="127.0.0.1:1")
    with patch(f"{CONFIG_FLOW}.VERIFY_TIMEOUT", ClientTimeout(total=0.3)):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_DHCP}, data=dhcp(gateway.host)
        )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    # The candidate was asked, but nothing else followed
    assert set(gateway.requests) == {"info"}
    assert PASSWORD not in gateway.passwords
    assert entry.data == {"host": "127.0.0.1:1", "password": PASSWORD}


async def test_unexpected_error_does_not_leak_the_password(
    hass: HomeAssistant, gateway: Gateway, caplog: pytest.LogCaptureFixture
) -> None:
    """The text of an error can contain the URL, and with it the password."""
    form = await start(hass)
    error = RuntimeError(f"http://{gateway.host}/info?auth={PASSWORD}")
    with patch(f"{CONFIG_FLOW}.SelveClient.async_get_info", side_effect=error):
        result = await enter(hass, form, host=gateway.host, password=PASSWORD)
    assert result["errors"] == {"base": "unknown"}
    assert "Unexpected error while connecting: RuntimeError" in caplog.text
    assert PASSWORD not in caplog.text
    assert "/info?auth=" not in caplog.text


async def test_error_text_of_the_server_in_the_form(
    hass: HomeAssistant, gateway: Gateway
) -> None:
    """The form knows Markdown, but the server cannot place a link in it."""

    async def answer(name: str, request: web.Request) -> web.Response:
        text = "[Click](http://evil.example) <a> www.evil.example\n" + "x" * 5000
        return web.json_response({"XC_ERR": text})

    gateway._result = answer  # type: ignore[method-assign]
    form = await start(hass)
    result = await enter(hass, form, host=gateway.host, password=PASSWORD)
    assert result["errors"] == {"base": "unexpected_answer"}
    shown = result["description_placeholders"]["error"]
    assert "Click" in shown
    assert len(shown) <= MAX_TEXT
    for part in ("[", "]", "<", "://", "www.", "\n"):
        assert part not in shown


async def test_new_password(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """A rejected password leads to a form that asks for the new one."""
    entry = await setup(password="old")
    assert entry.state is ConfigEntryState.SETUP_ERROR
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "reauth_confirm"
    assert (await enter(hass, flow, password="wrong"))["errors"]
    result = await enter(hass, flow, password=PASSWORD)
    assert result["reason"] == "reauth_successful"
    assert entry.data["password"] == PASSWORD
    assert entry.state is ConfigEntryState.LOADED


async def test_reconfigure(hass: HomeAssistant, gateway: Gateway, setup: Setup) -> None:
    """An empty password field keeps the saved password."""
    entry = await setup()
    form = await entry.start_reconfigure_flow(hass)
    assert PASSWORD not in str(form)
    result = await enter(hass, form, host=f"http://{gateway.host}/")
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {"host": gateway.host, "password": PASSWORD}


async def test_reconfigure_without_password(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """A saved password can be removed, but not if the server still needs it."""
    entry = await setup()
    form = await entry.start_reconfigure_flow(hass)
    result = await enter(hass, form, host=gateway.host, remove_password=True)
    assert result["errors"] == {"base": "invalid_auth"}
    assert entry.data["password"] == PASSWORD
    gateway.password = None
    result = await enter(hass, form, host=gateway.host, remove_password=True)
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.data["password"] == ""
    gateway.passwords.clear()
    await entry.runtime_data.async_refresh()
    assert gateway.passwords == [None]


async def test_reconfigure_with_new_password(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """A new password counts, also if the old one is to be removed."""
    entry = await setup()
    form = await entry.start_reconfigure_flow(hass)
    gateway.password = "new"
    result = await enter(
        hass, form, host=gateway.host, password="new", remove_password=True
    )
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["password"] == "new"


async def test_reconfigure_has_no_password_to_remove(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """The form only offers to remove a password if there is one."""
    gateway.password = None
    entry = await setup(password="")
    form = await entry.start_reconfigure_flow(hass)
    assert "remove_password" not in form["data_schema"].schema


async def test_reconfigure_to_another_server(
    hass: HomeAssistant, gateway: Gateway, setup: Setup
) -> None:
    """Another server cannot take over the devices."""
    entry = await setup()
    form = await entry.start_reconfigure_flow(hass)
    gateway.info["mac"] = "40-66-7a-ff-ff-ff"
    result = await enter(hass, form, host=gateway.host, password=PASSWORD)
    assert result["reason"] == "wrong_device"


async def test_saved_address_is_invalid(hass: HomeAssistant) -> None:
    """An address that was saved by an old version is checked, too."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=MAC, data={"host": "a@b", "password": ""}
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_options(hass: HomeAssistant, gateway: Gateway, setup: Setup) -> None:
    """Options are saved and used after a reload."""
    entry = await setup(options={"iveo_switches": ["iv_01"]})
    form = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        form["flow_id"],
        {
            "scan_interval": 60,
            "import_groups": False,
            "ignore_position": False,
            "invert_position": True,
            "invert_switch": False,
        },
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["iveo_switches"] == ["iv_01"]
    coordinator = entry.runtime_data
    assert coordinator.update_interval.total_seconds() == 60
    assert not any(device.is_group for device in coordinator.data.devices.values())


async def test_search(hass: HomeAssistant, socket_enabled: None) -> None:
    """The search in the network finds a server that answers."""

    class Server(discovery.asyncio.DatagramProtocol):
        def connection_made(self, transport: Any) -> None:
            self.transport = transport

        def datagram_received(self, data: bytes, addr: Any) -> None:
            assert data == b"GET\n"
            reply = f"IP:evil.example.com\nMAC:{MAC}\nNAME:SELVE-Home\n"
            self.transport.sendto(reply.encode(), addr)

    transport, _ = await hass.loop.create_datagram_endpoint(
        Server, local_addr=("127.0.0.1", discovery.DISCOVERY_PORT)
    )
    with patch.object(discovery, "DISCOVERY_TIMEOUT", 0.2):
        found = await discovery.async_find_gateways(["127.0.0.1"])
    transport.close()
    assert found == [FoundGateway("127.0.0.1", MAC, "SELVE-Home")]
