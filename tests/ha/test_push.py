"""Test that lost UDP ports for change notices are opened again."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
import logging
import socket
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.selve_home_server import push
from custom_components.selve_home_server.push import (
    BROADCAST_PORT,
    MULTICAST_PORT,
    ChangeListener,
)
from homeassistant.core import HomeAssistant

from .common import Setup

PORTS = {MULTICAST_PORT, BROADCAST_PORT}


async def wait_until(is_true: Callable[[], bool]) -> None:
    """Wait for something that happens in the background."""
    for _ in range(200):
        if is_true():
            return
        await asyncio.sleep(0.01)
    pytest.fail("it did not happen")


@pytest.fixture
async def listener(
    hass: HomeAssistant, setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[ChangeListener]:
    """Return a listener that opens lost ports again almost at once."""
    monkeypatch.setattr(push, "RECONNECT_DELAY", 0.02)
    listener = ChangeListener(hass, (await setup()).runtime_data)
    await listener.async_start()
    assert listener._transports.keys() == PORTS
    yield listener
    listener.async_stop()
    await asyncio.sleep(0.01)


def lose(listener: ChangeListener, *ports: int) -> None:
    """Close ports without the listener wanting it."""
    for port in ports:
        listener._transports[port].abort()


async def test_lost_port_is_opened_again(
    hass: HomeAssistant, listener: ChangeListener
) -> None:
    """The server may have another address by then, which counts for both ports."""
    lost, kept = (listener._transports[p] for p in (BROADCAST_PORT, MULTICAST_PORT))
    found = [(socket.AF_INET, socket.SOCK_DGRAM, 0, "", ("127.0.0.3", 0))]
    with patch.object(hass.loop, "getaddrinfo", AsyncMock(return_value=found)):
        lose(listener, BROADCAST_PORT)
        await wait_until(lambda: BROADCAST_PORT not in listener._transports)
        await wait_until(lambda: BROADCAST_PORT in listener._transports)
    assert listener._transports[BROADCAST_PORT] is not lost
    assert listener._transports[MULTICAST_PORT] is kept
    assert not kept.is_closing()
    await wait_until(lambda: listener._task is not None and listener._task.done())
    with patch.object(listener._refresh, "async_schedule_call") as schedule:
        for sender in ("127.0.0.1", "127.0.0.3"):
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.bind((sender, 0))
                sock.sendto(b"XC_EVT", ("127.0.0.1", BROADCAST_PORT))
            await asyncio.sleep(0.05)
            assert schedule.called is (sender == "127.0.0.3")


async def test_one_task_opens_all_lost_ports(
    hass: HomeAssistant, listener: ChangeListener
) -> None:
    """There is one socket for each port afterwards, and nothing is left running."""
    create = push._create_socket
    with patch.object(push, "_create_socket", side_effect=create) as opened:
        lose(listener, *PORTS)
        await wait_until(lambda: listener._task is not None)
        task = listener._task
        await wait_until(lambda: listener._transports.keys() == PORTS)
        await asyncio.sleep(0.1)
    assert listener._task is task
    assert task is not None
    assert task.done()
    assert sorted(call.args[0] for call in opened.call_args_list) == sorted(PORTS)


@pytest.mark.parametrize("reason", ["port", "address"])
async def test_attempts_never_end(
    hass: HomeAssistant,
    listener: ChangeListener,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    reason: str,
) -> None:
    """A network that is back after hours must not need a reload.

    After the quick attempts, there are only a few, and this is logged once.
    """
    caplog.set_level(logging.DEBUG, push.__name__)
    monkeypatch.setattr(push, "MAX_RECONNECTS", 3)
    monkeypatch.setattr(push, "RECOVERY_DELAY", 0.03)
    delays: list[float] = []
    delay_of = push.reconnect_delay

    def note(attempt: int) -> float:
        delays.append(delay_of(attempt))
        return delays[-1]

    monkeypatch.setattr(push, "reconnect_delay", note)
    failing: Any = (
        patch.object(push, "_create_socket", side_effect=OSError("in use"))
        if reason == "port"
        else patch.object(hass.loop, "getaddrinfo", side_effect=OSError("unknown"))
    )
    with failing as attempts:
        lose(listener, BROADCAST_PORT)
        await wait_until(lambda: attempts.call_count >= 6)
        task = listener._task
        assert task is not None
        assert not task.done()
        assert listener._transports.keys() == {MULTICAST_PORT}
    await wait_until(lambda: listener._transports.keys() == PORTS)
    await wait_until(task.done)
    # The same task did all of it
    assert listener._task is task
    assert delays[:6] == [0.02, 0.04, 0.08, 0.03, 0.03, 0.03]
    assert caplog.text.count("less often") == 1


async def test_port_that_is_lost_again_and_again(
    hass: HomeAssistant, listener: ChangeListener, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A port that opens, but does not stay open, does not start the count again."""
    monkeypatch.setattr(push, "MAX_RECONNECTS", 2)
    monkeypatch.setattr(push, "RECOVERY_DELAY", 60)
    for _ in range(2):
        lose(listener, BROADCAST_PORT)
        await wait_until(lambda: BROADCAST_PORT not in listener._transports)
        await wait_until(lambda: BROADCAST_PORT in listener._transports)
    lose(listener, BROADCAST_PORT)
    await asyncio.sleep(0.2)
    assert BROADCAST_PORT not in listener._transports
    task = listener._task
    # After a long time without a problem, it does. This also ends the long pause, and
    # there is still only one task.
    listener._opened -= push.MAX_RECONNECT_DELAY + 1
    lose(listener, MULTICAST_PORT)
    await wait_until(lambda: listener._transports.keys() == PORTS)
    assert listener._task is task


async def test_stopping_during_the_long_pause(
    hass: HomeAssistant, listener: ChangeListener, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After unloading, even the rare attempts are over."""
    monkeypatch.setattr(push, "MAX_RECONNECTS", 0)
    monkeypatch.setattr(push, "RECOVERY_DELAY", 60)
    lose(listener, *PORTS)
    await wait_until(lambda: listener._lost == PORTS)
    task = listener._task
    assert task is not None
    await asyncio.sleep(0)
    assert not task.done()
    listener.async_stop()
    await asyncio.wait({task}, timeout=2)
    assert task.cancelled()
    assert listener._transports == {}


async def test_stopping_ends_the_attempts(
    hass: HomeAssistant, listener: ChangeListener, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After unloading, no port may be opened again."""
    monkeypatch.setattr(push, "RECONNECT_DELAY", 60)
    lose(listener, BROADCAST_PORT)
    await wait_until(lambda: listener._task is not None)
    task = listener._task
    assert task is not None
    listener.async_stop()
    await asyncio.sleep(0.01)
    assert task.cancelled()
    assert listener._transports == {}
    # Its own closing is no loss
    assert listener._task is task


async def test_stopping_while_a_port_is_opened(
    hass: HomeAssistant, listener: ChangeListener
) -> None:
    """The new socket is not left behind."""
    sockets: list[socket.socket] = []
    create = push._create_socket
    entered = asyncio.Event()

    def remember(port: int, group: str | None) -> socket.socket:
        sockets.append(create(port, group))
        return sockets[-1]

    async def hang(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        await asyncio.sleep(60)

    with (
        patch.object(push, "_create_socket", remember),
        patch.object(hass.loop, "create_datagram_endpoint", hang),
    ):
        lose(listener, BROADCAST_PORT)
        await asyncio.wait_for(entered.wait(), 2)
        listener.async_stop()
        await asyncio.sleep(0.01)
    assert [sock.fileno() for sock in sockets] == [-1]
    assert listener._transports == {}


async def test_port_that_opens_after_the_stop(
    hass: HomeAssistant, listener: ChangeListener
) -> None:
    """Its transport is closed at once, because nobody else would do it."""
    listener.async_stop()
    await asyncio.sleep(0.01)
    transport, _ = await hass.loop.create_datagram_endpoint(
        lambda: push._ChangeProtocol(listener, 1), local_addr=("127.0.0.1", 0)
    )
    assert transport.is_closing()
    await asyncio.sleep(0.01)
    assert listener._transports == {}
