"""Test what is accepted over UDP."""

from __future__ import annotations

import pytest

from custom_components.selve_home_server.discovery import (
    MAX_GATEWAYS,
    FoundGateway,
    _DiscoveryProtocol,
    parse_reply,
)
from custom_components.selve_home_server.push import (
    MAX_UPDATES,
    SECONDS_PER_UPDATE,
    UpdateBudget,
    reconnect_delay,
)

REPLY = b"IP:192.168.1.5\r\nMAC:40-66-7a-00-89-2c\r\nNAME:SELVE-Home\r\n"


def test_reply() -> None:
    """A real answer is understood."""
    assert parse_reply(REPLY, "192.168.1.5") == FoundGateway(
        "192.168.1.5", "40-66-7a-00-89-2c", "SELVE-Home"
    )


def test_reply_cannot_name_another_address() -> None:
    """The address is the one that answered, whatever the text says."""
    forged = REPLY.replace(b"192.168.1.5", b"evil.example.com")
    found = parse_reply(forged, "192.168.1.66")
    assert found is not None
    assert found.host == "192.168.1.66"


@pytest.mark.parametrize(
    ("data", "sender"),
    [
        (b"", "192.168.1.5"),
        (b"\xff\xfe\x00", "192.168.1.5"),
        (b"IP:192.168.1.5\n", "192.168.1.5"),
        (b"IP:192.168.1.5\nMAC:not-a-mac\n", "192.168.1.5"),
        (REPLY + b"x" * 65000, "192.168.1.5"),
        (REPLY, "8.8.8.8"),
    ],
)
def test_bad_replies(data: bytes, sender: str) -> None:
    """Garbage, huge answers and answers from the internet are ignored."""
    assert parse_reply(data, sender) is None


def test_name_is_cleaned() -> None:
    """The name appears in a form, so it is short and has one line."""
    found = parse_reply(REPLY + b"NAME:a\x00b" + b"c" * 500, "192.168.1.5")
    assert found is not None
    assert found.name == "a b" + "c" * 37


def test_forged_replies_do_not_replace_the_real_one() -> None:
    """The first answer of an address counts, and the list is limited."""
    protocol = _DiscoveryProtocol()
    protocol.datagram_received(REPLY, ("192.168.1.5", 1901))
    for number in range(200):
        protocol.datagram_received(
            REPLY.replace(b"SELVE-Home", b"Forged"), (f"192.168.1.{number}", 1901)
        )
    assert protocol.found["192.168.1.5"].name == "SELVE-Home"
    assert len(protocol.found) == MAX_GATEWAYS


def test_pauses_before_a_lost_port_is_opened_again() -> None:
    """They double up to a limit. Afterwards, there is one attempt every 15 minutes."""
    pauses = [reconnect_delay(attempt) for attempt in range(12)]
    assert pauses == [5, 10, 20, 40, 80, 160, 300, 300, 300, 300, 900, 900]


def test_update_budget() -> None:
    """Many notices cause a limited number of updates."""
    budget = UpdateBudget(0)
    assert sum(budget.use(0.001 * n) for n in range(100_000)) == MAX_UPDATES + 16
    # After a pause, the full budget is back, but not more
    assert sum(budget.use(10_000) for _ in range(100)) == MAX_UPDATES
    assert not budget.use(10_000 + SECONDS_PER_UPDATE / 2)
    assert budget.use(10_001 + SECONDS_PER_UPDATE)
