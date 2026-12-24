"""Listen for change notices that the Home Server sends to the local network.

The gateway announces changes over UDP, for example when a hand-held transmitter
is used. The notices are not part of SELVE's API documentation. They only serve
as a hint to fetch the state earlier, so the integration works without them.
"""

from __future__ import annotations

import asyncio
import logging
import socket
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.debounce import Debouncer

from .coordinator import SelveCoordinator

_LOGGER = logging.getLogger(__name__)

MULTICAST_GROUP = "239.255.255.250"
MULTICAST_PORT = 1901
BROADCAST_PORT = 1902
EVENT_MARKER = b"XC_EVT"


class _ChangeProtocol(asyncio.DatagramProtocol):
    """Ask for a refresh when the gateway reports an event."""

    def __init__(self, address: str, refresh: Debouncer[Any]) -> None:
        self._address = address
        self._refresh = refresh

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        """Handle a datagram from the network."""
        if addr[0] == self._address and EVENT_MARKER in data:
            self._refresh.async_schedule_call()


def _create_socket(port: int, group: str | None) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setblocking(False)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("", port))
        if group:
            membership = socket.inet_aton(group) + socket.inet_aton("0.0.0.0")
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
    except OSError:
        sock.close()
        raise
    return sock


async def async_listen_for_changes(
    hass: HomeAssistant, coordinator: SelveCoordinator
) -> CALLBACK_TYPE:
    """Start listening and return a function that stops it."""
    transports: list[asyncio.DatagramTransport] = []
    refresh: Debouncer[Any] = Debouncer(
        hass,
        _LOGGER,
        cooldown=2.0,
        immediate=True,
        function=coordinator.async_refresh,
    )

    @callback
    def stop() -> None:
        refresh.async_shutdown()
        for transport in transports:
            transport.close()

    host = coordinator.client.host.rsplit(":", 1)[0]
    try:
        found = await hass.loop.getaddrinfo(host, None, family=socket.AF_INET)
        address = found[0][4][0]
    except OSError as err:
        _LOGGER.debug("Change notices are off, %s has no IPv4 address: %s", host, err)
        return stop

    for port, group in ((MULTICAST_PORT, MULTICAST_GROUP), (BROADCAST_PORT, None)):
        try:
            transport, _ = await hass.loop.create_datagram_endpoint(
                lambda: _ChangeProtocol(address, refresh),
                sock=_create_socket(port, group),
            )
        except OSError as err:
            _LOGGER.debug("Change notices on UDP port %s are off: %s", port, err)
        else:
            transports.append(transport)
    return stop
