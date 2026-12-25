"""Find Home Servers in the local network."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from ipaddress import ip_address
import logging
import re
import socket

from .models import clean_text

_LOGGER = logging.getLogger(__name__)

DISCOVERY_PORT = 1901
DISCOVERY_MESSAGE = b"GET\n"
DISCOVERY_TIMEOUT = 2.0
MAX_REPLY_SIZE = 2048
MAX_GATEWAYS = 16


@dataclass(frozen=True, slots=True)
class FoundGateway:
    """A gateway that answered the search."""

    host: str
    mac: str
    name: str


def parse_reply(data: bytes, sender: str) -> FoundGateway | None:
    """Parse an answer, which has lines such as ``IP:192.168.1.5``.

    Anyone in the network can answer, and the user is about to enter a password.
    So the address is the one that has really answered, not the one in the text.
    """
    if len(data) > MAX_REPLY_SIZE or ip_address(sender).is_global:
        return None
    fields: dict[str, str] = {}
    for line in data.decode("utf-8", errors="replace").splitlines():
        name, separator, value = line.partition(":")
        if separator:
            fields[name.strip().upper()] = value.strip()
    mac = re.sub(r"[-:.]", "", fields.get("MAC", ""))
    if not fields.get("IP") or re.fullmatch(r"[0-9A-Fa-f]{12}", mac) is None:
        return None
    return FoundGateway(
        sender, fields["MAC"], clean_text(fields.get("NAME"), 40) or "SELVE"
    )


class _DiscoveryProtocol(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.found: dict[str, FoundGateway] = {}

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        """Collect an answer."""
        if len(self.found) >= MAX_GATEWAYS:
            return
        if (gateway := parse_reply(data, addr[0])) is not None:
            # By address, so that a forged answer cannot replace a real one
            self.found.setdefault(gateway.host, gateway)


async def async_find_gateways(broadcast_addresses: list[str]) -> list[FoundGateway]:
    """Ask all gateways to report, and return those that answer in time."""
    try:
        transport, protocol = await asyncio.get_running_loop().create_datagram_endpoint(
            _DiscoveryProtocol,
            # Any free port, and only for the two seconds of the search
            local_addr=("0.0.0.0", 0),  # nosec B104
            family=socket.AF_INET,
            allow_broadcast=True,
        )
    except OSError as err:
        _LOGGER.debug("The network search is not possible: %s", err)
        return []
    try:
        for address in broadcast_addresses:
            transport.sendto(DISCOVERY_MESSAGE, (address, DISCOVERY_PORT))
        await asyncio.sleep(DISCOVERY_TIMEOUT)
    except OSError as err:
        _LOGGER.debug("The network search failed: %s", err)
    finally:
        transport.close()
    return list(protocol.found.values())
