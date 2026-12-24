"""Find Home Servers in the local network."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import socket

_LOGGER = logging.getLogger(__name__)

DISCOVERY_PORT = 1901
DISCOVERY_MESSAGE = b"GET\n"
DISCOVERY_TIMEOUT = 2.0


@dataclass(frozen=True, slots=True)
class FoundGateway:
    """A gateway that answered the search."""

    host: str
    mac: str
    name: str


def parse_reply(data: bytes) -> FoundGateway | None:
    """Parse an answer, which has lines such as ``IP:192.168.1.5``."""
    fields: dict[str, str] = {}
    for line in data.decode("utf-8", errors="replace").splitlines():
        name, separator, value = line.partition(":")
        if separator:
            fields[name.strip().upper()] = value.strip()
    if not fields.get("IP") or not fields.get("MAC"):
        return None
    return FoundGateway(fields["IP"], fields["MAC"], fields.get("NAME") or "SELVE")


class _DiscoveryProtocol(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.found: dict[str, FoundGateway] = {}

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        """Collect an answer."""
        if (gateway := parse_reply(data)) is not None:
            self.found[gateway.mac] = gateway


async def async_find_gateways(broadcast_addresses: list[str]) -> list[FoundGateway]:
    """Ask all gateways to report, and return those that answer in time."""
    try:
        transport, protocol = await asyncio.get_running_loop().create_datagram_endpoint(
            _DiscoveryProtocol,
            local_addr=("0.0.0.0", 0),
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
