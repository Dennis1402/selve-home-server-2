"""Listen for change notices that the Home Server sends to the local network.

The gateway announces changes over UDP, for example when a hand-held transmitter
is used. The notices are not part of SELVE's API documentation. They only serve
as a hint to fetch the state earlier, so the integration works without them.
"""

from __future__ import annotations

import asyncio
import logging
import re
import socket
from time import monotonic
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.debounce import Debouncer

from .coordinator import SelveCoordinator

_LOGGER = logging.getLogger(__name__)

MULTICAST_GROUP = "239.255.255.250"
MULTICAST_PORT = 1901
BROADCAST_PORT = 1902
EVENT_MARKER = b"XC_EVT"
MAX_NOTICE_SIZE = 8192

# Sender addresses can be forged. So notices may cause this many updates in a row,
# and then one more every few seconds. Regular polling goes on in any case.
MAX_UPDATES = 10
SECONDS_PER_UPDATE = 6.0


class UpdateBudget:
    """Limit how often notices lead to a request."""

    def __init__(self, now: float) -> None:
        """Start with the full budget."""
        self._left = float(MAX_UPDATES)
        self._time = now

    def use(self, now: float) -> bool:
        """Take one update from the budget. Return False if there is none left."""
        gained = (now - self._time) / SECONDS_PER_UPDATE
        self._left, self._time = min(MAX_UPDATES, self._left + gained), now
        if self._left < 1:
            return False
        self._left -= 1
        return True


class _ChangeProtocol(asyncio.DatagramProtocol):
    """Ask for a refresh when the gateway reports an event."""

    def __init__(
        self,
        address: str,
        refresh: Debouncer[Any],
        transports: set[asyncio.BaseTransport],
    ) -> None:
        self._address = address
        self._refresh = refresh
        # The open ones of all ports, which this one belongs to until it is closed
        self._transports = transports
        self._transport: asyncio.BaseTransport | None = None
        self._has_failed = False

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Note the transport, so that it can be closed."""
        self._transport = transport
        self._transports.add(transport)

    def error_received(self, exc: Exception) -> None:
        """Note an error of the network. The port stays open."""
        if not self._has_failed:
            # Only the first one, because they can come in large numbers
            self._has_failed = True
            _LOGGER.debug("Receiving change notices failed: %s", exc)

    def connection_lost(self, exc: Exception | None) -> None:
        """Forget the transport. Regular polling goes on without the notices."""
        if self._transport is not None:
            self._transports.discard(self._transport)
            self._transport = None
        if exc is not None:
            _LOGGER.debug("Change notices on one UDP port ended: %s", exc)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        """Handle a datagram from the network."""
        if (
            addr[0] == self._address
            and len(data) <= MAX_NOTICE_SIZE
            and EVENT_MARKER in data
        ):
            self._refresh.async_schedule_call()


def _create_socket(port: int, group: str | None) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setblocking(False)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # Broadcasts only arrive if the socket is not bound to a single address
        sock.bind(("", port))
        if group:
            any_interface = socket.inet_aton("0.0.0.0")  # nosec B104
            membership = socket.inet_aton(group) + any_interface
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
    except OSError:
        sock.close()
        raise
    return sock


async def async_listen_for_changes(
    hass: HomeAssistant, coordinator: SelveCoordinator
) -> CALLBACK_TYPE:
    """Start listening and return a function that stops it."""
    transports: set[asyncio.BaseTransport] = set()
    budget = UpdateBudget(monotonic())

    async def update() -> None:
        if coordinator.is_busy:
            # Try again after the cooldown
            refresh.async_schedule_call()
        elif budget.use(monotonic()):
            await coordinator.async_refresh()

    refresh: Debouncer[Any] = Debouncer(
        hass,
        _LOGGER,
        cooldown=2.0,
        immediate=True,
        function=update,
    )

    @callback
    def stop() -> None:
        refresh.async_shutdown()
        for transport in tuple(transports):
            transport.close()

    host = re.sub(r":[0-9]+$", "", coordinator.client.host)
    try:
        found = await hass.loop.getaddrinfo(host, None, family=socket.AF_INET)
        address = str(found[0][4][0])
    except OSError as err:
        _LOGGER.debug("Change notices are off, %s has no IPv4 address: %s", host, err)
        return stop

    for port, group in ((MULTICAST_PORT, MULTICAST_GROUP), (BROADCAST_PORT, None)):
        sock: socket.socket | None = None
        try:
            sock = _create_socket(port, group)
            await hass.loop.create_datagram_endpoint(
                lambda: _ChangeProtocol(address, refresh, transports), sock=sock
            )
        except OSError as err:
            if sock is not None:
                sock.close()
            _LOGGER.debug("Change notices on UDP port %s are off: %s", port, err)
        except asyncio.CancelledError:
            # The caller never gets the function that closes them
            if sock is not None:
                sock.close()
            stop()
            raise
    return stop
