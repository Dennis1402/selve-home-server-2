"""Test addresses and answers without a server."""

import pytest

from custom_components.selve_home_server.api import (
    SelveHostError,
    SelveResponseError,
    normalize_host,
    parse_response,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("192.168.1.5", "192.168.1.5"),
        (" http://192.168.1.5/ ", "192.168.1.5"),
        ("HTTP://192.168.1.5:8080/info?x=1", "192.168.1.5:8080"),
        ("selve-home.fritz.box", "selve-home.fritz.box"),
        ("selve_home.local.", "selve_home.local."),
        ("rollläden.local", "rollläden.local"),
        ("fd00::5", "[fd00::5]"),
        ("[fd00::5]:80", "[fd00::5]:80"),
        ("fe80::1%eth0", "[fe80::1%eth0]"),
        ("127.0.0.1:1234", "127.0.0.1:1234"),
    ],
)
def test_valid_hosts(value: str, expected: str) -> None:
    """Everything that worked before still works."""
    assert normalize_host(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        " ",
        "192.168.1.5@example.com",
        "user:password@example.com",
        "192.168.1.5#example.com",
        "192.168.1.5?x=1",
        "192.168.1.5\\example.com",
        "192.168.1.5\r\nHost: example.com",
        "192.168.1.5 example.com",
        "https://192.168.1.5",
        "file:///etc/passwd",
        "http://http://192.168.1.5",
        "192.168.1.5:0",
        "192.168.1.5:65536",
        "192.168.1.5:port",
        "192.168.1.5:",
        "0.0.0.0",
        "255.255.255.255",
        "224.0.0.1",
        "::",
        "ff02::1",
        "[192.168.1.5]",
        "[fd00::5",
        "192.168.1.256",
        "192.168.1",
        "3232235777",
        "0xC0A80105",
        "-selve.local",
        "selve..local",
        "a" * 64,
        ".".join(["a" * 60] * 5),
    ],
)
def test_invalid_hosts(value: str) -> None:
    """Nothing gets into the URL that is not clearly a host."""
    with pytest.raises(SelveHostError):
        normalize_host(value)


@pytest.mark.parametrize("text", ["", "[", "{XC_SUC}[", "[" * 200_000, "\x00", "OK"])
def test_broken_answers(text: str) -> None:
    """A broken answer is a clean error."""
    with pytest.raises(SelveResponseError):
        parse_response(text)


def test_error_text_is_one_line() -> None:
    """An error text cannot forge a line of the log."""
    with pytest.raises(SelveResponseError) as error:
        parse_response('{"XC_ERR": "busy\\r\\n2026-12-24 ERROR forged\\u001b[31m"}')
    assert str(error.value) == "busy  2026-12-24 ERROR forged [31m"
