"""Test the client against a server that misbehaves."""

from __future__ import annotations

import asyncio
import logging
import traceback
from typing import Any
from unittest.mock import patch

import aiohttp
from aiohttp import web
import pytest

from custom_components.selve_home_server.api import (
    SelveAuthError,
    SelveClient,
    SelveConnectionError,
    SelveError,
    SelveResponseError,
    SelveSupersededError,
    SelveTimeoutError,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from tests.gateway import PASSWORD, Gateway

API = "custom_components.selve_home_server.api"


@pytest.fixture
async def client(hass: HomeAssistant, gateway: Gateway) -> SelveClient:
    """Return a client of the simulated server."""
    return SelveClient(async_get_clientsession(hass), gateway.host, PASSWORD)


@pytest.mark.parametrize(
    ("mode", "error"),
    [
        ("http_500", SelveResponseError),
        ("redirect", SelveResponseError),
        ("garbage", SelveResponseError),
        ("nested", SelveResponseError),
        ("huge", SelveResponseError),
        ("drop", SelveConnectionError),
        ("echo", SelveError),
    ],
)
async def test_misbehaving_server(
    gateway: Gateway, client: SelveClient, mode: str, error: type[SelveError]
) -> None:
    """Every failure is a clean error that does not contain the password."""
    gateway.mode = mode
    with pytest.raises(error) as caught:
        await client.async_get_states()
    text = "".join(traceback.format_exception(caught.value))
    assert PASSWORD not in text
    assert "auth=geheim" not in text


@pytest.mark.parametrize(
    "filler", ["", '{"type": "CM"}, ' * 1000], ids=["short", "long"]
)
async def test_outline_of_an_answer_that_is_not_json(
    gateway: Gateway,
    client: SelveClient,
    caplog: pytest.LogCaptureFixture,
    filler: str,
) -> None:
    """The debug log shows what is wrong with it, but nothing private (issue 4)."""
    text = (
        f'{{"XC_SUC": [{filler}{{"type": "CM", "adr": "00AB12CD", "name": "Küche Tom", '
        f'"ip": "192.168.1.5", "msg": "{PASSWORD}", "state": {{"position": , "run'
    )

    async def answer(name: str, request: web.Request) -> web.Response:
        return web.Response(text=text)

    gateway._result = answer  # type: ignore[method-assign]
    caplog.set_level(logging.DEBUG, API)
    with pytest.raises(SelveResponseError, match="the answer is not valid JSON"):
        await client.async_get_states()
    log = "".join(r.message for r in caplog.records if r.name == API)
    assert f"at character {text.index(', "run')} of {len(text)}" in log
    assert '{"XC_SUC": [{"type": "CM"' in log
    assert '"state": {"position": , "' in log
    for private in ("00AB12CD", "AB12", "Küche", "Tom", "192", "168", PASSWORD):
        assert private not in log


async def test_outline_hides_a_password_of_known_words(
    hass: HomeAssistant, gateway: Gateway, caplog: pytest.LogCaptureFixture
) -> None:
    """A password can consist of words that the outline would show otherwise."""

    async def answer(name: str, request: web.Request) -> web.Response:
        return web.Response(text="<html>state-error\nforged</html>")

    gateway._result = answer  # type: ignore[method-assign]
    gateway.password = "state-error"
    client = SelveClient(async_get_clientsession(hass), gateway.host, "state-error")
    caplog.set_level(logging.DEBUG, API)
    with pytest.raises(SelveResponseError):
        await client.async_get_states()
    log = "".join(r.message for r in caplog.records if r.name == API)
    assert r"<html>xxxxxxxxxxx\nxxxxxx</html>" in log
    assert "state-error" not in log


async def test_redirect_is_not_followed(gateway: Gateway, client: SelveClient) -> None:
    """The password is not sent to where the server points."""
    gateway.mode = "redirect"
    with pytest.raises(SelveResponseError):
        await client.async_get_info()
    assert gateway.requests == ["info"]


async def test_timeout(gateway: Gateway, client: SelveClient) -> None:
    """A silent server does not block for long."""
    gateway.mode = "hang"
    with (
        patch(
            "custom_components.selve_home_server.api.REQUEST_TIMEOUT",
            aiohttp.ClientTimeout(total=0.2),
        ),
        pytest.raises(SelveConnectionError, match="Timeout"),
    ):
        await client.async_get_states()


async def test_nobody_answers(hass: HomeAssistant, gateway: Gateway) -> None:
    """A closed port is a connection error."""
    host = gateway.host
    await gateway.server.close()
    client = SelveClient(async_get_clientsession(hass), host, PASSWORD)
    with pytest.raises(SelveConnectionError):
        await client.async_get_info()


@pytest.mark.parametrize("password", [None, "", "wrong"])
async def test_wrong_password(
    hass: HomeAssistant, gateway: Gateway, password: str | None
) -> None:
    """A wrong password is told apart from other errors."""
    client = SelveClient(async_get_clientsession(hass), gateway.host, password)
    with pytest.raises(SelveAuthError):
        await client.async_get_info()


async def test_parallel_commands(gateway: Gateway, client: SelveClient) -> None:
    """Commands reach the small server one after the other, and none gets lost."""
    gateway.delay = 0.01
    await asyncio.gather(
        *(client.async_send_command("01", "moveTo", n) for n in range(20)),
        client.async_get_states(),
    )
    assert gateway.most_at_once == 1
    assert [value for _, _, value in gateway.commands] == list(range(20))


async def test_dropped_command_is_sent_again(
    gateway: Gateway, client: SelveClient
) -> None:
    """A dropped command is repeated once, but not endlessly."""
    gateway.drop_next = 1
    await client.async_send_command("01", "stop")
    assert gateway.commands == [("01", "stop", None)]
    gateway.mode = "drop"
    gateway.requests.clear()
    with pytest.raises(SelveConnectionError):
        await client.async_send_command("01", "stop")
    assert len(gateway.requests) == 2


async def test_replaced_command_is_not_sent(
    gateway: Gateway, client: SelveClient
) -> None:
    """If a newer command has replaced it, it does not reach the server."""
    with pytest.raises(SelveSupersededError):
        await client.async_send_command("01", "moveUp", None, lambda: True)
    assert gateway.requests == []
    await client.async_send_command("01", "stop")
    assert gateway.commands == [("01", "stop", None)]


async def test_client_tells_when_a_command_is_sent(
    gateway: Gateway, client: SelveClient
) -> None:
    """It does so right before the request, and not for a replaced command."""
    seen: list[list[str]] = []

    def on_send() -> None:
        seen.append(list(gateway.requests))

    with pytest.raises(SelveSupersededError):
        await client.async_send_command("01", "moveUp", None, lambda: True, on_send)
    assert seen == []
    await client.async_send_command("01", "moveUp", None, lambda: False, on_send)
    assert seen == [[]]
    assert gateway.commands == [("01", "moveUp", None)]
    seen.clear()
    gateway.drop_next = 1
    await client.async_send_command("01", "moveDown", None, lambda: False, on_send)
    assert seen == [["command"], ["command"] * 2]


async def test_replaced_command_is_not_repeated(
    gateway: Gateway, client: SelveClient
) -> None:
    """A dropped command does not hold up the newer one that waits."""
    gateway.drop_next = 1
    answers = iter([False, True])
    with pytest.raises(SelveConnectionError):
        await client.async_send_command("01", "moveUp", None, lambda: next(answers))
    assert gateway.requests == ["command"]


async def test_timeout_does_not_block_the_next_request(
    gateway: Gateway, client: SelveClient
) -> None:
    """After a timeout, it is the turn of the next one."""
    gateway.mode = "hang"
    with patch(
        "custom_components.selve_home_server.api.REQUEST_TIMEOUT",
        aiohttp.ClientTimeout(total=0.2),
    ):
        results = await asyncio.wait_for(
            asyncio.gather(
                client.async_get_states(),
                client.async_send_command("01", "stop"),
                return_exceptions=True,
            ),
            2,
        )
    assert [type(result) for result in results] == [SelveTimeoutError] * 2
    gateway.mode = None
    await asyncio.wait_for(client.async_get_states(), 1)


async def test_connect_timeout_means_nothing_was_sent(
    hass: HomeAssistant, gateway: Gateway
) -> None:
    """A connection that is not built in time has not carried the command."""

    async def hang(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(30)

    session = async_get_clientsession(hass)
    # Another address, so that no open connection is reused
    client = SelveClient(
        session,
        "127.0.0.1:9",
        PASSWORD,
        aiohttp.ClientTimeout(total=2, connect=0.2),
    )
    with (
        patch.object(session.connector, "_wrap_create_connection", hang),
        pytest.raises(SelveConnectionError) as error,
    ):
        await client.async_send_command("01", "moveDown")
    assert not error.value.outcome_unknown
    assert gateway.commands == []


async def test_step_is_never_sent_twice(gateway: Gateway, client: SelveClient) -> None:
    """A step is not repeated, because the slats would turn twice."""
    gateway.drop_next = 1
    with pytest.raises(SelveConnectionError):
        await client.async_send_command("07", "stepUp")
    assert gateway.requests == ["command"]
