"""Config flow of the SELVE Home Server 2 integration."""

from __future__ import annotations

from collections.abc import Mapping
import logging
import traceback
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.components import network
from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_SCAN_INTERVAL
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .api import (
    SelveAuthError,
    SelveClient,
    SelveConnectionError,
    SelveError,
    SelveHostError,
)
from .const import (
    CONF_IGNORE_POSITION,
    CONF_IMPORT_GROUPS,
    CONF_INVERT_POSITION,
    CONF_INVERT_SWITCH,
    CONF_REMOVE_PASSWORD,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from .coordinator import SelveConfigEntry
from .discovery import FoundGateway, async_find_gateways
from .models import GatewayInfo, without_links

_LOGGER = logging.getLogger(__name__)

# For a new address that nobody has confirmed yet
VERIFY_TIMEOUT = aiohttp.ClientTimeout(total=5)

PASSWORD_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
)
PASSWORD_SCHEMA = vol.Schema({vol.Optional(CONF_PASSWORD): PASSWORD_SELECTOR})


class SelveConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a Home Server."""

    VERSION = 1

    def __init__(self) -> None:
        """Set up the flow."""
        self._found: list[FoundGateway] | None = None
        self._host = ""
        self._errors: dict[str, str] = {}
        self._detail = ""

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: SelveConfigEntry) -> SelveOptionsFlow:
        """Return the options flow."""
        return SelveOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose a server that was found, or enter its address."""
        if user_input is not None:
            password = user_input.get(CONF_PASSWORD, "")
            info = await self._async_check(user_input[CONF_HOST], password)
            if info is not None:
                return await self._async_create(info, self._host, password)

        if self._found is None:
            self._found = await self._async_search()
        host_selector: TextSelector | SelectSelector = TextSelector()
        default: Any = vol.UNDEFINED
        if self._found:
            default = self._found[0].host
            host_selector = SelectSelector(
                SelectSelectorConfig(
                    options=[
                        SelectOptionDict(
                            value=gateway.host, label=f"{gateway.name} ({gateway.host})"
                        )
                        for gateway in self._found
                    ],
                    custom_value=True,
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=default): host_selector,
                vol.Optional(CONF_PASSWORD): PASSWORD_SELECTOR,
            }
        )
        return self._async_form("user", schema, user_input)

    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Handle a server seen by DHCP, also when its address has changed."""
        entry = await self.async_set_unique_id(format_mac(discovery_info.macaddress))
        if (
            entry is not None
            and entry.data.get(CONF_HOST) != discovery_info.ip
            and (
                await self._async_still_answers(entry)
                or not await self._async_is_at(discovery_info.ip, entry)
            )
        ):
            return self.async_abort(reason="already_configured")
        self._abort_if_unique_id_configured(updates={CONF_HOST: discovery_info.ip})
        self._host = discovery_info.ip
        self.context["title_placeholders"] = {
            "name": discovery_info.hostname or discovery_info.ip
        }
        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the password of a discovered server."""
        if user_input is not None:
            password = user_input.get(CONF_PASSWORD, "")
            if (info := await self._async_check(self._host, password)) is not None:
                return await self._async_create(info, self._host, password)
        return self._async_form(
            "discovery_confirm", PASSWORD_SCHEMA, None, host=self._host
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle a rejected password."""
        self._host = entry_data[CONF_HOST]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new password."""
        if user_input is not None:
            password = user_input.get(CONF_PASSWORD, "")
            if (info := await self._async_check(self._host, password)) is not None:
                await self.async_set_unique_id(info.unique_id)
                self._abort_if_unique_id_mismatch(reason="wrong_device")
                return self.async_update_reload_and_abort(
                    self._get_reauth_entry(), data_updates={CONF_PASSWORD: password}
                )
        return self._async_form(
            "reauth_confirm", PASSWORD_SCHEMA, None, host=self._host
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change address or password."""
        entry = self._get_reconfigure_entry()
        saved = entry.data.get(CONF_PASSWORD, "")
        if user_input is not None:
            # An empty field keeps the password, which is not sent to the browser
            kept = "" if user_input.get(CONF_REMOVE_PASSWORD) else saved
            password = user_input.get(CONF_PASSWORD) or kept
            info = await self._async_check(user_input[CONF_HOST], password)
            if info is not None:
                await self.async_set_unique_id(info.unique_id)
                self._abort_if_unique_id_mismatch(reason="wrong_device")
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_HOST: self._host, CONF_PASSWORD: password},
                )
        fields: dict[vol.Marker, Any] = {
            vol.Required(CONF_HOST): TextSelector(),
            vol.Optional(CONF_PASSWORD): PASSWORD_SELECTOR,
        }
        if saved:
            fields[vol.Optional(CONF_REMOVE_PASSWORD, default=False)] = (
                BooleanSelector()
            )
        return self._async_form(
            "reconfigure",
            vol.Schema(fields),
            user_input or {CONF_HOST: entry.data[CONF_HOST]},
        )

    @callback
    def _async_form(
        self,
        step_id: str,
        schema: vol.Schema,
        values: Mapping[str, Any] | None,
        **placeholders: str,
    ) -> ConfigFlowResult:
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, values),
            errors=self._errors,
            description_placeholders={"error": self._detail, **placeholders},
        )

    async def _async_search(self) -> list[FoundGateway]:
        """Return the servers in the network that are not set up yet."""
        addresses = await network.async_get_ipv4_broadcast_addresses(self.hass)
        configured = self._async_current_ids()
        return [
            gateway
            for gateway in await async_find_gateways([str(a) for a in addresses])
            if format_mac(gateway.mac) not in configured
        ]

    async def _async_still_answers(self, entry: SelveConfigEntry) -> bool:
        """Return True if the server is still at its known address.

        DHCP requests can be forged. Without this check, a single one would send
        the password to any device in the network.
        """
        try:
            client = SelveClient(
                async_get_clientsession(self.hass),
                entry.data[CONF_HOST],
                entry.data.get(CONF_PASSWORD),
            )
            info = await client.async_get_info()
        except (KeyError, SelveError):
            return False
        return info.unique_id == entry.unique_id

    async def _async_is_at(self, host: str, entry: SelveConfigEntry) -> bool:
        """Return True if the server identifies itself at a new address.

        It is asked without the password. After the address is taken over, every
        request sends the password there, so any doubt keeps the old one.
        """
        try:
            client = SelveClient(
                async_get_clientsession(self.hass), host, timeout=VERIFY_TIMEOUT
            )
            info = await client.async_get_info()
        except SelveError as err:
            _LOGGER.debug(
                "The new address was not confirmed, so the old one stays: %s",
                type(err).__name__,
            )
            return False
        return info.unique_id == entry.unique_id

    async def _async_check(self, host: str, password: str) -> GatewayInfo | None:
        """Test the connection. On failure, keep the reason for the form."""
        self._errors, self._detail = {}, ""
        try:
            client = SelveClient(async_get_clientsession(self.hass), host, password)
            self._host = client.host
            info = await client.async_get_info()
            await client.async_get_states()
        except SelveHostError:
            self._errors[CONF_HOST] = "invalid_host"
        except SelveConnectionError:
            self._errors["base"] = "cannot_connect"
        except SelveAuthError:
            self._errors["base"] = "invalid_auth"
        except SelveError as err:
            self._detail = without_links(str(err))
            self._errors["base"] = "unexpected_answer"
        except Exception as err:
            # Not the text or the traceback, because these can contain the URL and with
            # it the password. The place is enough to find the reason.
            place = traceback.extract_tb(err.__traceback__)[-1]
            _LOGGER.error(
                "Unexpected error while connecting: %s in %s, line %s",
                type(err).__name__,
                place.name,
                place.lineno,
            )
            self._errors["base"] = "unknown"
        else:
            return info
        return None

    async def _async_create(
        self, info: GatewayInfo, host: str, password: str
    ) -> ConfigFlowResult:
        await self.async_set_unique_id(info.unique_id, raise_on_progress=False)
        self._abort_if_unique_id_configured(updates={CONF_HOST: host})
        return self.async_create_entry(
            title=info.name, data={CONF_HOST: host, CONF_PASSWORD: password}
        )


class SelveOptionsFlow(OptionsFlowWithReload):
    """Change options. The integration reloads by itself afterwards."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show all options."""
        options = self.config_entry.options
        if user_input is not None:
            user_input[CONF_SCAN_INTERVAL] = int(user_input[CONF_SCAN_INTERVAL])
            return self.async_create_entry(data={**options, **user_input})

        fields: dict[vol.Marker, Any] = {
            vol.Required(
                CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
            ): NumberSelector(
                NumberSelectorConfig(
                    min=MIN_SCAN_INTERVAL,
                    max=MAX_SCAN_INTERVAL,
                    step=1,
                    unit_of_measurement="s",
                    mode=NumberSelectorMode.BOX,
                )
            ),
            vol.Required(CONF_IMPORT_GROUPS, default=True): BooleanSelector(),
        }
        for option in (CONF_IGNORE_POSITION, CONF_INVERT_POSITION, CONF_INVERT_SWITCH):
            fields[vol.Required(option, default=False)] = BooleanSelector()
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(fields), options
            ),
        )
