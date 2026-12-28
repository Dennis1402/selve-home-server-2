"""Test hostile and damaged answers without a server."""

from __future__ import annotations

import asyncio
from itertools import product
import json
from time import perf_counter
from typing import Any
from urllib.parse import quote

import aiohttp
import pytest
from yarl import URL

from custom_components.selve_home_server.api import (
    MAX_ERROR_SIZE,
    SelveClient,
    SelveError,
    _error_from,
    _secret_pattern,
    parse_response,
)
from custom_components.selve_home_server.models import (
    device_key,
    parse_flags,
    parse_gateway_info,
    parse_states,
    to_float,
    to_int,
)

# What orjson, and with it the storage of Home Assistant, refuses to write
SURROGATE = json.loads(r'"a\ud800"')
UNUSABLE = [SURROGATE, "a\nb", "a\x00", "a" * 101]


@pytest.mark.parametrize("value", UNUSABLE)
@pytest.mark.parametrize("field", ["sid", "adr"])
@pytest.mark.parametrize(
    "device",
    [
        {"type": "CM", "deviceType": "00", "eType": "5"},
        {"type": "IV"},
        {"type": "SGROUP", "sys": "CM", "deviceType": "02"},
    ],
)
def test_unusable_ids_are_skipped(
    device: dict[str, Any], field: str, value: str
) -> None:
    """They would become part of a registry, which could not be saved anymore."""
    good = {**device, "sid": "01", "adr": "0000006D"}
    bad = {**device, "sid": "02", "adr": "0000006E", field: value}
    assert [found.sid for found in parse_states([bad, good]).values()] == ["01"]


def test_unusable_address_has_no_key() -> None:
    """So nobody asks for the name of such a device either."""
    assert device_key({"type": "CM", "adr": SURROGATE}) is None
    assert device_key({"type": "CM", "adr": " 0000006D "}) == "cm_0000006d"


@pytest.mark.parametrize("value", UNUSABLE)
def test_unusable_id_of_the_server(value: str) -> None:
    """The id of the server ends up in the list of all integrations."""
    assert parse_gateway_info({"sid": value}) is None
    info = parse_gateway_info({"sid": value, "mac": "40-66-7a-00-89-2c"})
    assert info is not None
    assert info.unique_id == "40:66:7a:00:89:2c"


@pytest.mark.parametrize(
    ("value", "expected"), [("-1", 0), ("-7FF", 0), ("-", 0), ("0050", 0x50)]
)
def test_negative_flags(value: str, expected: int) -> None:
    """A negative number would set all bits, and with them all alarms."""
    assert parse_flags(value) == expected


@pytest.mark.parametrize("value", ["1e306", "-1e306", 10**300, "nan", "inf"])
def test_senseless_numbers(value: Any) -> None:
    """They would become infinite when they are converted to another unit."""
    assert to_float(value) is None
    assert to_int(value) is None


@pytest.mark.parametrize(
    "password",
    [
        "simple",
        "pa!ss ö",
        'pa"ss-ö',
        "back\\slash-ö",
        "two\\\\slashes\\",
        "tab\tpass",
        "a\u00a0b",
        " spaces ",
        "100%+a/b?c=d&e",
        "\U0001f600x",
        # Its own characters look like escapes
        "pa\\%5Cx",
        "100%25",
        '\\"\\"x',
        "\\ö\\ö",
        # Long, and with everything at once
        'aA1!\\"%ö &' * 13,
    ],
)
def test_password_is_redacted_in_every_form(password: str) -> None:
    """The server may repeat it plain, in a URL, in an object, or in a mixture."""
    url = str(URL("http://host/cmd").with_query({"auth": password}))
    payloads: list[Any] = [
        f"bad <{password}>",
        f"bad <{url}>",
        f"bad <{url.lower()}>",
        {"msg": f"<{password}>"},
        {"msg": f"<{url}>"},
        {"msg": f"<{json.dumps(password)[1:-1]}>"},
    ]

    async def check() -> None:
        async with aiohttp.ClientSession() as session:
            client = SelveClient(session, "192.0.2.1", password)
            for payload in payloads:
                with pytest.raises(SelveError) as error:
                    parse_response(json.dumps({"XC_ERR": payload}))
                message = client._redact(str(error.value))
                shown = message.partition("<")[2].partition(">")[0]
                assert (
                    shown.removeprefix("http://host/cmd?auth=").strip(" +") == "***"
                ), message

    # Plain pytest without an async plugin runs this test as well
    asyncio.run(check())


@pytest.mark.parametrize("password", ["simple", "a/b<c>&'d", "back\\slash/u1"])
def test_password_with_needless_escapes(password: str) -> None:
    """Some libraries escape more than Python does, such as a slash."""
    slashes = json.dumps(password)[1:-1].replace("/", "\\/")
    everything = "".join(
        "\\\\" if char == "\\" else f"\\u{ord(char):04X}" for char in password
    )
    pattern = _secret_pattern(password)
    for text in (slashes, everything, json.dumps(everything)[1:-1]):
        # The older format, whose text is not decoded
        with pytest.raises(SelveError) as error:
            parse_response(f"{{XC_ERR}}bad <{text}>")
        assert pattern.sub("***", str(error.value)) == "bad <***>"


@pytest.mark.parametrize(
    "password",
    [
        "back\\slash-ö",
        "100%safe",
        "\\%",
        "%\\",
        "a\\\\b%%c",
        "\\ü%/\"'",
        # Its own characters look like the escape
        "x\\u005c%u0025y",
        "\\%5C\\",
    ],
)
@pytest.mark.parametrize(
    ("escaped", "is_url"),
    [
        *product(["\\", "%", "\\%"], [False, True]),
        # Nobody would do this with the digits of a URL
        ("everything", False),
    ],
)
@pytest.mark.parametrize("upper", [False, True])
def test_password_with_escaped_backslash_or_percent_sign(
    password: str, escaped: str, is_url: bool, upper: bool
) -> None:
    """Some libraries write these two as a number as well, also inside of a URL."""
    text = quote(password, safe="") if is_url else password
    shown = "".join(
        f"\\u{ord(char):04{'X' if upper else 'x'}}"
        if escaped == "everything" or char in escaped
        else json.dumps(char)[1:-1]
        for char in text
    )
    pattern = _secret_pattern(password)
    for form in (shown, json.dumps(shown)[1:-1]):
        assert pattern.sub("***", f"bad <{form}>") == "bad <***>"


@pytest.mark.parametrize(
    ("password", "part"),
    [
        pytest.param("\\u005c" * 21 + "!", "\\u005c", id="escaped backslashes"),
        pytest.param("\\u005c" * 21 + "!", "\\u005cu005c", id="mixed backslashes"),
        pytest.param("\\u00255C" * 16 + "!", "\\u00255C", id="backslashes of a URL"),
        pytest.param("%" * 128 + "!", "\\u0025", id="escaped percent signs in JSON"),
        pytest.param("\\%" * 64 + "!", "\\u005c\\u0025", id="both in turn"),
        pytest.param("\\%" * 64 + "!", "\\\\\\\\u0025", id="both side by side"),
        pytest.param("%u0025" * 21 + "!", "\\u0025u0025", id="similar letters"),
        pytest.param("a" * 128 + "!", "a", id="almost the password"),
        pytest.param('\\"' * 64 + "!", "\\" * 5 + '"', id="escaped quotes"),
        pytest.param("\\ö" * 64 + "!", "\\" * 5 + "u00f6", id="escaped umlauts"),
        pytest.param("\\u0075" * 32 + "!", "\\u0075", id="escaped letters"),
        pytest.param("\\%5C" * 32 + "!", "%5C", id="plain and escaped backslashes"),
        pytest.param("%25" * 43 + "!", "%25", id="escaped percent signs"),
        pytest.param("%33" * 43 + "!", "%33", id="escaped digits"),
        pytest.param("\\" * 128 + "!", "\\", id="backslashes"),
        pytest.param('a!\\"%ö &' * 16, 'a!\\\\\\"%25%C3%B6+', id="everything"),
    ],
)
def test_search_for_the_password_is_fast(password: str, part: str) -> None:
    """The server knows the password, and could send what takes longest to compare.

    If a text could be read in two ways, the time would double with each repetition,
    and this would never end.
    """
    pattern = _secret_pattern(password)
    text = part * (MAX_ERROR_SIZE // len(part))
    started = perf_counter()
    assert pattern.sub("***", text) == text
    assert perf_counter() - started < 5


def test_long_error_text_is_cut_before_the_search() -> None:
    """The time of the search depends on its length."""
    with pytest.raises(SelveError) as error:
        parse_response(json.dumps({"XC_ERR": "x" * 500_000}))
    assert len(str(error.value)) == MAX_ERROR_SIZE


def test_error_that_cannot_be_written_as_text() -> None:
    """It is an error like any other."""
    detail: list[Any] = []
    for _ in range(200_000):
        detail = [detail]
    assert str(_error_from({"msg": detail})) == "unknown error"
