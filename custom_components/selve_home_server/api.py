"""Client for the local HTTP API of the SELVE Home Server 2."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from http import HTTPStatus
import json
import logging
from typing import Any

import aiohttp

from .models import (
    DeviceDetails,
    GatewayInfo,
    SelveSystem,
    parse_details,
    parse_gateway_info,
)

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=10)

_SUCCESS = "XC_SUC"
_ERROR = "XC_ERR"
_AUTH_HINTS = ("auth", "password", "passwort", "access denied", "unauthorized")


class SelveError(Exception):
    """The Home Server did not do what was asked."""


class SelveConnectionError(SelveError):
    """The Home Server cannot be reached."""


class SelveAuthError(SelveError):
    """The Home Server rejects the password."""


class SelveResponseError(SelveError):
    """The Home Server answered with an error or with something unexpected."""


def normalize_host(value: str) -> str:
    """Reduce user input such as ``http://192.168.1.5/`` to host and port."""
    host = value.strip()
    if "://" in host:
        host = host.split("://", 1)[1]
    return host.split("/", 1)[0].strip()


def parse_response(text: str) -> Any:
    """Return the payload of an answer or raise if it is an error.

    Current firmware wraps the payload as ``{"XC_SUC": ...}``. Older gateways of
    the same platform send ``{XC_SUC}...`` instead, so both forms are accepted.
    """
    text = text.strip().lstrip("\ufeff")
    for marker in (_SUCCESS, _ERROR):
        prefix = f"{{{marker}}}"
        if text.startswith(prefix):
            body = text[len(prefix) :].strip()
            if marker == _ERROR:
                raise _error_from(body)
            return _load_json(body) if body else {}

    payload = _load_json(text)
    if isinstance(payload, Mapping):
        if _ERROR in payload:
            raise _error_from(payload[_ERROR])
        if _SUCCESS in payload:
            return payload[_SUCCESS]
    return payload


def _load_json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError as err:
        raise SelveResponseError("the answer is not valid JSON") from err


def _error_from(detail: Any) -> SelveError:
    message = detail if isinstance(detail, str) else json.dumps(detail)
    if any(hint in message.lower() for hint in _AUTH_HINTS):
        return SelveAuthError(message)
    return SelveResponseError(message or "unknown error")


class SelveClient:
    """Talk to one Home Server.

    Requests run one at a time because the gateway is a small embedded device.
    The API takes the password as a query parameter. For that reason, errors
    never contain the URL.
    """

    def __init__(
        self, session: aiohttp.ClientSession, host: str, password: str | None = None
    ) -> None:
        """Set up the client."""
        self.host = normalize_host(host)
        self._session = session
        self._password = password or None
        self._lock = asyncio.Lock()

    async def async_get_info(self) -> GatewayInfo:
        """Return identity and network data of the gateway."""
        payload = await self._async_request("GET", "info")
        info = parse_gateway_info(payload) if isinstance(payload, Mapping) else None
        if info is None:
            raise SelveResponseError("the answer does not identify a Home Server")
        return info

    async def async_get_states(self) -> list[Any]:
        """Return all devices and groups with their state."""
        payload = await self._async_request("GET", "cmd", {"XC_FNC": "GetStates"})
        if isinstance(payload, Mapping) and not payload:
            return []
        if not isinstance(payload, list):
            raise SelveResponseError("the device list has an unexpected format")
        return payload

    async def async_get_details(self, address: str) -> DeviceDetails:
        """Return name, firmware and profile of a commeo device.

        The API does not offer this for iveo devices.
        """
        payload = await self._async_request(
            "GET",
            "cmd",
            {
                "XC_FNC": "GetConfig",
                "type": SelveSystem.COMMEO.value,
                "adr": address,
            },
        )
        return (
            parse_details(payload) if isinstance(payload, Mapping) else DeviceDetails()
        )

    async def async_send_command(
        self, sid: str, command: str, value: int | None = None
    ) -> None:
        """Send a command to a device or group."""
        data: dict[str, Any] = {"cmd": command}
        if value is not None:
            data["value"] = value
        await self._async_request(
            "POST",
            "cmd",
            body={"XC_FNC": "SendGenericCmd", "id": sid, "data": data},
        )

    async def _async_request(
        self,
        method: str,
        path: str,
        params: Mapping[str, str] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> Any:
        query = dict(params or {})
        if self._password is not None:
            query["auth"] = self._password
        try:
            async with (
                self._lock,
                self._session.request(
                    method,
                    f"http://{self.host}/{path}",
                    params=query,
                    json=body,
                    timeout=REQUEST_TIMEOUT,
                    allow_redirects=False,
                ) as response,
            ):
                status = response.status
                text = await response.text(errors="replace")
        except (TimeoutError, aiohttp.ClientError, OSError, ValueError) as err:
            # "from None", because the original error can contain the URL and with
            # it the password
            raise SelveConnectionError(type(err).__name__) from None

        if status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
            raise SelveAuthError(f"HTTP {status}")
        if status != HTTPStatus.OK:
            raise SelveResponseError(f"HTTP {status}")
        if body is not None and not text.strip():
            # The API documentation does not describe the answer to a command
            _LOGGER.debug("Command was acknowledged without an answer")
            return {}
        return parse_response(text)
