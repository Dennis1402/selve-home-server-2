"""Listen for change notices that the Home Server sends to the local network.

The gateway announces changes over UDP, for example when a hand-held transmitter
is used. The notices are not part of SELVE's API documentation. They only serve
as a hint to fetch the state earlier, so the integration works without them.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import socket
from time import monotonic
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.debounce import Debouncer

from .const import DOMAIN
from .coordinator import SelveCoordinator

_LOGGER = logging.getLogger(__name__)

MULTICAST_GROUP = "239.255.255.250"
MULTICAST_PORT = 1901
BROADCAST_PORT = 1902
# Each port with the group that it joins
PORTS = {MULTICAST_PORT: MULTICAST_GROUP, BROADCAST_PORT: None}
EVENT_MARKER = b"XC_EVT"
MAX_NOTICE_SIZE = 8192

# Sender addresses can be forged. So notices may cause this many updates in a row,
# and then one more every few seconds. Regular polling goes on in any case.
MAX_UPDATES = 10
SECONDS_PER_UPDATE = 6.0

# Seconds before a lost port is opened again. The pause doubles up to the maximum. After
# this many attempts in a row, about 25 minutes, there is only one every 15 minutes.
RECONNECT_DELAY = 5.0
MAX_RECONNECT_DELAY = 300.0
MAX_RECONNECTS = 10
RECOVERY_DELAY = 900.0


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
    """Tell the listener what happens on one port."""

    def __init__(self, listener: ChangeListener, port: int) -> None:
        self._listener = listener
        self._port = port
        self._transport: asyncio.BaseTransport | None = None
        self._has_failed = False

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Note the transport, so that it can be closed."""
        self._transport = transport
        self._listener.async_opened(self._port, transport)

    def error_received(self, exc: Exception) -> None:
        """Note an error of the network. The port stays open."""
        if not self._has_failed:
            # Only the first one, because they can come in large numbers
            self._has_failed = True
            _LOGGER.debug("Receiving change notices failed: %s", exc)

    def connection_lost(self, exc: Exception | None) -> None:
        """Forget the transport. Regular polling goes on without the notices."""
        if exc is not None:
            _LOGGER.debug("Change notices on UDP port %s ended: %s", self._port, exc)
        if self._transport is not None:
            transport, self._transport = self._transport, None
            self._listener.async_closed(self._port, transport)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        """Handle a datagram from the network."""
        self._listener.async_received(data, addr[0])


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


def reconnect_delay(attempt: int) -> float:
    """Return the seconds before an attempt, which is counted from 0."""
    if attempt >= MAX_RECONNECTS:
        return RECOVERY_DELAY
    return min(RECONNECT_DELAY * 2**attempt, MAX_RECONNECT_DELAY)


class ChangeListener:
    """Listen on all ports, and open those again that are lost."""

    def __init__(self, hass: HomeAssistant, coordinator: SelveCoordinator) -> None:
        """Set up the listener, which does nothing before it is started."""
        self._hass = hass
        self._coordinator = coordinator
        self._budget = UpdateBudget(monotonic())
        self._refresh: Debouncer[Any] = Debouncer(
            hass,
            _LOGGER,
            cooldown=2.0,
            immediate=True,
            function=self._async_update,
        )
        self._address: str | None = None
        # The open ones, by their port
        self._transports: dict[int, asyncio.BaseTransport] = {}
        # Ports that were open, and have to be opened again
        self._lost: set[int] = set()
        self._task: asyncio.Task[None] | None = None
        self._attempts = 0
        # Ends a pause, because the attempts are counted from the start again
        self._count_restarted = asyncio.Event()
        # When a port was opened last
        self._opened = 0.0
        self._is_stopped = False

    async def _async_update(self) -> None:
        if self._coordinator.is_busy:
            # Try again after the cooldown
            self._refresh.async_schedule_call()
        elif self._budget.use(monotonic()):
            await self._coordinator.async_refresh()

    async def async_start(self) -> None:
        """Open the ports. Those that fail now are opened again later."""
        try:
            if not await self._async_resolve():
                self._lost.update(PORTS)
            else:
                for port in PORTS:
                    if not await self._async_open(port):
                        self._lost.add(port)
            if self._lost and not self._is_stopped:
                self._task = self._hass.async_create_background_task(
                    self._async_reconnect(), f"{DOMAIN} change notices"
                )
        except asyncio.CancelledError:
            # The caller never gets the chance to stop it
            self.async_stop()
            raise

    @callback
    def async_stop(self) -> None:
        """Close all ports for good."""
        self._is_stopped = True
        self._refresh.async_shutdown()
        if self._task is not None:
            self._task.cancel()
        for transport in tuple(self._transports.values()):
            transport.close()

    @callback
    def async_opened(self, port: int, transport: asyncio.BaseTransport) -> None:
        """Note an open port, so that it can be closed."""
        if self._is_stopped:
            transport.close()
            return
        self._transports[port] = transport
        self._opened = monotonic()

    @callback
    def async_closed(self, port: int, transport: asyncio.BaseTransport) -> None:
        """Forget a port, and open it again if nobody wanted to close it."""
        if self._transports.get(port) is transport:
            del self._transports[port]
        if self._is_stopped:
            return
        if monotonic() - self._opened > MAX_RECONNECT_DELAY:
            # The last problem is long over
            self._attempts = 0
            self._count_restarted.set()
        self._lost.add(port)
        # One task takes care of all ports
        if self._task is None or self._task.done():
            self._task = self._hass.async_create_background_task(
                self._async_reconnect(), f"{DOMAIN} change notices"
            )

    @callback
    def async_received(self, data: bytes, sender: str) -> None:
        """Handle a datagram from the network."""
        if (
            sender == self._address
            and len(data) <= MAX_NOTICE_SIZE
            and EVENT_MARKER in data
        ):
            self._refresh.async_schedule_call()

    async def _async_reconnect(self) -> None:
        """Open the lost ports again, with growing pauses, until it works."""
        while self._lost:
            if self._attempts == MAX_RECONNECTS:
                _LOGGER.debug("Lost UDP ports for change notices are tried less often")
            delay = reconnect_delay(self._attempts)
            self._attempts += 1
            self._count_restarted.clear()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(delay):
                    await self._count_restarted.wait()
                # Another port was lost after a long time, so this begins with a short
                # pause again
                continue
            # The network may have changed, and with it the address of the server
            if not await self._async_resolve():
                continue
            for port in tuple(self._lost):
                # Before the attempt, because the port can be lost again right after it
                self._lost.discard(port)
                if not await self._async_open(port):
                    self._lost.add(port)

    async def _async_resolve(self) -> bool:
        """Find the address that notices come from. Return False if there is none."""
        host = re.sub(r":[0-9]+$", "", self._coordinator.client.host)
        try:
            found = await self._hass.loop.getaddrinfo(host, None, family=socket.AF_INET)
        except OSError as err:
            _LOGGER.debug(
                "Change notices are off, %s has no IPv4 address: %s", host, err
            )
            return False
        self._address = str(found[0][4][0])
        return True

    async def _async_open(self, port: int) -> bool:
        """Open a port. Return False if this is not possible."""
        sock: socket.socket | None = None
        try:
            sock = _create_socket(port, PORTS[port])
            await self._hass.loop.create_datagram_endpoint(
                lambda: _ChangeProtocol(self, port), sock=sock
            )
        except OSError as err:
            if sock is not None:
                sock.close()
            _LOGGER.debug("Change notices on UDP port %s are off: %s", port, err)
            return False
        except asyncio.CancelledError:
            if sock is not None:
                sock.close()
            raise
        return True


async def async_listen_for_changes(
    hass: HomeAssistant, coordinator: SelveCoordinator
) -> CALLBACK_TYPE:
    """Start listening and return a function that stops it."""
    listener = ChangeListener(hass, coordinator)
    await listener.async_start()
    return listener.async_stop
