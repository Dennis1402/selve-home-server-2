"""Test hostile and damaged answers without a server."""

from __future__ import annotations

import json
from typing import Any

import aiohttp
import pytest
from yarl import URL

from custom_components.selve_home_server.api import (
    SelveClient,
    SelveError,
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
    ],
)
async def test_password_is_redacted_in_every_form(password: str) -> None:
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
    async with aiohttp.ClientSession() as session:
        client = SelveClient(session, "192.0.2.1", password)
        for payload in payloads:
            with pytest.raises(SelveError) as error:
                parse_response(json.dumps({"XC_ERR": payload}))
            message = client._redact(str(error.value))
            shown = message.partition("<")[2].partition(">")[0]
            assert shown.removeprefix("http://host/cmd?auth=").strip(" +") == "***", (
                message
            )
