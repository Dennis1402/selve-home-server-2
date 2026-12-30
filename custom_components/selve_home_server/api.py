"""Client for the local HTTP API of the SELVE Home Server 2."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import IntEnum
from http import HTTPStatus
from ipaddress import IPv4Address, IPv6Address, ip_address
from itertools import product
import json
import logging
import re
from typing import Any

import aiohttp

from .const import CMD_STEP_DOWN, CMD_STEP_UP, CMD_STOP
from .models import (
    MAX_TEXT,
    DeviceDetails,
    GatewayInfo,
    SelveSystem,
    clean_text,
    parse_details,
    parse_gateway_info,
)

_LOGGER = logging.getLogger(__name__)

# The connection has its own, shorter limit. Only then does aiohttp tell a connection
# that was never built apart from an answer that did not arrive in time.
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=10, connect=5)
# A Home Server with many devices sends less than a tenth of this
MAX_RESPONSE_SIZE = 1024 * 1024
# An error text is searched for the password before it is shortened to MAX_TEXT. This is
# enough for the text that is left, even if the server repeats the password many times.
MAX_ERROR_SIZE = 16 * 1024
MAX_PORT = 65535
# The ids of devices and groups have two hexadecimal digits, so this is plenty, also
# with tasks and devices of other systems. Each device gets about a dozen entities.
MAX_ENTRIES = 1024

# Python has codecs that take half a minute for an answer of the maximum size, such as
# "punycode". So the server cannot choose any other than these.
CHARSETS = frozenset(
    {
        *("utf-8", "utf8", "utf-8-sig", "utf-16", "ascii", "us-ascii"),
        *("iso-8859-1", "latin-1", "iso-8859-15", "windows-1252"),
    }
)

# Sending these twice would move the motor twice
NOT_REPEATABLE = frozenset({CMD_STEP_UP, CMD_STEP_DOWN})

_SUCCESS = "XC_SUC"
_ERROR = "XC_ERR"
# Firmware 1.14.1 sends this when it gets several commands in a row (issue 4)
_REJECTED = "010000"
_AUTH_HINTS = ("auth", "password", "passwort", "access denied", "unauthorized")
# How much of an answer that is not valid JSON goes into the debug log
_OUTLINE_SIZE = 200
# Only these words of it are shown. They belong to the format, or to an error page.
_OUTLINE_WORDS = frozenset(
    {
        *(_SUCCESS, _ERROR, "XC_FNC", "CM", "IV", "SGROUP", "EVENT", "GROUP"),
        *("type", "sid", "adr", "cid", "sys", "name", "group", "deviceType", "eType"),
        *("state", "states", "position", "run_state", "current", "target", "flags"),
        *("timeout", "code", "msg", "true", "false", "null"),
        *("html", "head", "title", "body", "HTTP", "Error", "error", "Not", "Found"),
    }
)
# The backslash that starts an escape in JSON. Each level of JSON doubles it.
_ESCAPE = r"\\{1,4}"


class SelveError(Exception):
    """The Home Server did not do what was asked."""


class SelveHostError(SelveError):
    """The address is not a valid IP address or host name."""


class SelveConnectionError(SelveError):
    """The Home Server cannot be reached.

    ``outcome_unknown`` is True if the request was sent and may have been carried
    out, for example because the answer did not arrive in time.
    """

    def __init__(self, message: str, *, outcome_unknown: bool = False) -> None:
        """Note whether the request may have been carried out."""
        super().__init__(message)
        self.outcome_unknown = outcome_unknown


class SelveTimeoutError(SelveConnectionError):
    """A request was sent once, and its answer did not arrive in time."""


class SelveAuthError(SelveError):
    """The Home Server rejects the password."""


class SelveResponseError(SelveError):
    """The Home Server answered with an error or with something unexpected."""


class SelveRejectedError(SelveResponseError):
    """The Home Server rejected a command that it may accept a little later."""


class SelveSupersededError(SelveError):
    """A command was not sent, because a newer one has replaced it."""


class Priority(IntEnum):
    """Order in which waiting requests are sent. The lowest value goes first."""

    STOP = 0
    COMMAND = 1
    POLL = 2


@dataclass(slots=True, eq=False)
class Waiter:
    """A task that waits for the lock."""

    priority: Priority
    turn: asyncio.Future[None]
    handed_over: bool = False


class PriorityLock:
    """A lock that goes to the most urgent waiter, and to the oldest among equals."""

    def __init__(self) -> None:
        """Start unlocked."""
        self._locked = False
        # In the order of their arrival, and only as long as they have to wait
        self._waiters: list[Waiter] = []

    @asynccontextmanager
    async def hold(self, priority: Priority) -> AsyncIterator[None]:
        """Wait for the lock, and hold it inside the context."""
        await self._async_acquire(priority)
        try:
            yield
        finally:
            self._release()

    async def _async_acquire(self, priority: Priority) -> None:
        if not self._locked:
            self._locked = True
            return
        waiter = Waiter(priority, asyncio.get_running_loop().create_future())
        self._waiters.append(waiter)
        try:
            await waiter.turn
        except asyncio.CancelledError:
            if waiter.handed_over:
                # It will never hold the lock, so the next one has to get it
                self._release()
            else:
                self._waiters.remove(waiter)
            raise

    def _release(self) -> None:
        """Hand the lock over. It stays locked, so nobody can get in between."""
        # A cancelled waiter stays in the list until its task resumes
        waiting = [waiter for waiter in self._waiters if not waiter.turn.done()]
        if not waiting:
            self._locked = False
            return
        # The first one of several with the same priority
        waiter = min(waiting, key=lambda waiter: waiter.priority)
        self._waiters.remove(waiter)
        waiter.handed_over = True
        waiter.turn.set_result(None)


def normalize_host(value: str) -> str:
    """Reduce user input such as ``http://192.168.1.5/`` to host and port.

    The result becomes part of a URL that also carries the password. So anything
    that is not clearly a host is refused, such as ``192.168.1.5@example.com``.
    """
    scheme, separator, text = value.strip().rpartition("://")
    if separator and scheme.lower() != "http":
        # The local API has no encryption, so do not pretend that it does
        raise SelveHostError("only http is possible")
    text = text.split("/", 1)[0].strip()
    if _is_ipv6(text):
        return f"[{text}]"
    match = re.fullmatch(r"(\[[^\[\]]+\]|[^:\[\]]+)(?::([0-9]{1,5}))?", text)
    if match is None:
        raise SelveHostError("not an address")
    host, port = match.groups()
    if port is not None and not 0 < int(port) <= MAX_PORT:
        raise SelveHostError("not a port")
    if not (_is_ipv6(host[1:-1]) if host.startswith("[") else _is_ipv4_or_name(host)):
        raise SelveHostError("not an address")
    return text


def _is_ipv6(text: str) -> bool:
    try:
        return _is_usable(IPv6Address(text)) and re.search(r"[^\w.:%-]", text) is None
    except ValueError:
        return False


def _is_ipv4_or_name(text: str) -> bool:
    try:
        return _is_usable(ip_address(text))
    except ValueError:
        pass
    try:
        name = text.encode("idna").decode("ascii").removesuffix(".")
    except UnicodeError:
        return False
    labels = name.split(".")
    # A name that ends in a number, such as "3232235777", is a disguised address
    return (
        len(name) <= 253
        and all(re.fullmatch(r"(?!-)[A-Za-z0-9_-]{1,63}(?<!-)", x) for x in labels)
        and re.fullmatch(r"[0-9]+|0[xX][0-9A-Fa-f]*", labels[-1]) is None
    )


def _is_usable(address: IPv4Address | IPv6Address) -> bool:
    """Return True if a single device can have this address."""
    return not (
        address.is_unspecified
        or address.is_multicast
        or (address.version == 4 and address.is_reserved)
    )


def parse_response(text: str) -> Any:
    """Return the payload of an answer or raise if it is an error.

    Current firmware wraps the payload as ``{"XC_SUC": ...}``. Older gateways of
    the same platform send ``{XC_SUC}...`` instead, so both forms are accepted.
    """
    text = text.strip().lstrip("\ufeff")
    for marker in (_SUCCESS, _ERROR):
        prefix = f"{{{marker}}}"
        if text.startswith(prefix):
            body = text[len(prefix) :].strip()
            if marker == _ERROR:
                raise _error_from(body)
            return _load_json(body) if body else {}

    payload = _load_json(text)
    if isinstance(payload, Mapping):
        if _ERROR in payload:
            raise _error_from(payload[_ERROR])
        if _SUCCESS in payload:
            return payload[_SUCCESS]
    return payload


def _load_json(text: str) -> Any:
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as err:
        raise SelveResponseError("the answer is not valid JSON") from err


def _hide_values(text: str) -> str:
    """Replace letters and digits that could be private. The length stays the same."""

    def hide(match: re.Match[str]) -> str:
        word = match[0]
        if word in _OUTLINE_WORDS:
            return word
        return "".join("0" if char in "0123456789" else "x" for char in word)

    # U+FFFD stands for bytes that are no text, which is worth knowing
    return re.sub(r"\w+|[^\x00-\x7f\ufffd]", hide, text)


def _error_from(detail: Any) -> SelveError:
    text = detail
    try:
        if not isinstance(text, str):
            text = json.dumps(text, ensure_ascii=False)
    except (ValueError, RecursionError):
        # It could be read, but is nested too deeply to be written again
        return SelveResponseError("unknown error")
    # The client shortens it further, after it has removed the password
    message = clean_text(text[:MAX_ERROR_SIZE], MAX_ERROR_SIZE)
    if any(hint in message.lower() for hint in _AUTH_HINTS):
        return SelveAuthError(message)
    if isinstance(detail, Mapping) and detail.get("code") == _REJECTED:
        return SelveRejectedError(message)
    return SelveResponseError(message or "unknown error")


async def _async_read(response: aiohttp.ClientResponse) -> str:
    """Return the text of an answer, but do not load more than the limit."""
    data = bytearray()
    async for chunk in response.content.iter_chunked(16384):
        data += chunk
        if len(data) > MAX_RESPONSE_SIZE:
            response.close()
            raise SelveResponseError("the answer is too large")
    charset = (response.charset or "").lower()
    return data.decode(charset if charset in CHARSETS else "utf-8", errors="replace")


def _secret_pattern(secret: str) -> re.Pattern[str]:
    """Return a pattern that finds a secret in every form a server may repeat it.

    Each character can be plain, or escaped as in a URL or in JSON. Which ones are
    escaped differs between libraries, so a fixed list of forms would miss some.

    The percent sign and the backslash are exceptions, because they also start an
    escape. If a text has any escapes of a URL, then a percent sign is escaped as well.
    And a library writes each of the two signs either always as a number in JSON, or
    never. So there is one pattern for each case, and in none of them a text can be read
    in two ways. Otherwise, the time could double with each character.
    """
    # The ends of a text of the server are stripped. Several backslashes in a row are
    # one here, because each level of JSON doubles them.
    text = re.sub(r"\\+", r"\\", secret.strip() or secret)
    cases = product(
        (True, False) if "%" in text else (True,),
        ("%", f"{_ESCAPE}u0025"),
        (True, False) if "\\" in text else (False,),
    )
    return re.compile(
        "|".join(_secret_forms(text, *case) for case in cases), re.IGNORECASE
    )


def _secret_forms(
    text: str, is_percent_escaped: bool, percent: str, is_backslash_a_number: bool
) -> str:
    """Return a pattern in which each character has only one way to match.

    ``percent`` is how a percent sign is written, also in the escapes of a URL.
    """
    if is_backslash_a_number:
        # Also inside of a URL, where it is %5C
        numbers = "(?:005C|00255C)" if is_percent_escaped else "005C"
        backslash = f"{_ESCAPE}u{numbers}"
    elif is_percent_escaped and percent == "%":
        backslash = r"\\|%5C"
    else:
        # Next to a plain percent sign, the escaped form could also be the start of the
        # characters that follow
        backslash = r"\\"
    pattern = previous = ""
    for char in text:
        if char == "\\":
            pattern += f"(?:{backslash}){{1,16}}"
            previous = char
            continue
        in_url = "".join(
            f"{percent}{byte:02X}" for byte in char.encode(errors="replace")
        )
        if char == "%":
            forms = {in_url if is_percent_escaped else percent}
        else:
            in_json = {json.dumps(char)[1:-1]}
            if char.isascii():
                # Some libraries escape more than they have to
                in_json.add(f"\\u{ord(char):04x}")
            if char == "/":
                in_json.add("\\/")
            plain = {char}
            if char == " ":
                plain.add("+")
            if not char.isprintable():
                # See clean_text
                plain.add(" ")
            forms = {in_url} | {
                re.escape(form).replace(r"\\", _ESCAPE) for form in plain | in_json
            }
        if previous == "\\" and not is_backslash_a_number:
            # The one before has already matched all backslashes in a row
            forms = {form.removeprefix(_ESCAPE) for form in forms}
        pattern += f"(?:{'|'.join(sorted(forms))})"
        previous = char
    return pattern


class SelveClient:
    """Talk to one Home Server.

    Requests run one at a time because the gateway is a small embedded device. A stop
    goes before other waiting commands, and these go before queries.
    The API takes the password as a query parameter. For that reason, errors
    never contain the URL.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        password: str | None = None,
        timeout: aiohttp.ClientTimeout | None = None,
    ) -> None:
        """Set up the client."""
        self.host = normalize_host(host)
        self._session = session
        self._timeout = timeout
        self._password = password or None
        self._secret = _secret_pattern(password) if password else None
        self._lock = PriorityLock()

    async def async_get_info(self) -> GatewayInfo:
        """Return identity and network data of the gateway."""
        payload = await self._async_request("GET", "info")
        info = parse_gateway_info(payload) if isinstance(payload, Mapping) else None
        if info is None:
            raise SelveResponseError("the answer does not identify a Home Server")
        return info

    async def async_get_states(
        self, on_send: Callable[[], None] | None = None
    ) -> list[Any]:
        """Return all devices and groups with their state.

        ``on_send`` is called right before the query is sent.
        """
        payload = await self._async_request(
            "GET", "cmd", {"XC_FNC": "GetStates"}, on_send=on_send
        )
        if isinstance(payload, Mapping) and not payload:
            return []
        if not isinstance(payload, list):
            raise SelveResponseError("the device list has an unexpected format")
        if len(payload) > MAX_ENTRIES:
            raise SelveResponseError("the device list is too long")
        return payload

    async def async_get_details(self, address: str) -> DeviceDetails:
        """Return name, firmware and profile of a commeo device.

        The API does not offer this for iveo devices.
        """
        payload = await self._async_request(
            "GET",
            "cmd",
            {
                "XC_FNC": "GetConfig",
                "type": SelveSystem.COMMEO.value,
                "adr": address,
            },
        )
        return (
            parse_details(payload) if isinstance(payload, Mapping) else DeviceDetails()
        )

    async def async_send_command(
        self,
        sid: str,
        command: str,
        value: int | None = None,
        is_superseded: Callable[[], bool] | None = None,
        on_send: Callable[[], None] | None = None,
    ) -> None:
        """Send a command to a device or group.

        ``is_superseded`` is asked when it is the turn of the command. If a newer one
        has replaced it by then, it is not sent, and SelveSupersededError is raised.
        Otherwise, ``on_send`` is called right before the command is sent, and again
        before a repetition.
        """
        data: dict[str, Any] = {"cmd": command}
        if value is not None:
            data["value"] = value
        await self._async_request(
            "POST",
            "cmd",
            body={"XC_FNC": "SendGenericCmd", "id": sid, "data": data},
            repeat=command not in NOT_REPEATABLE,
            priority=Priority.STOP if command == CMD_STOP else Priority.COMMAND,
            is_superseded=is_superseded,
            on_send=on_send,
        )

    async def _async_request(
        self,
        method: str,
        path: str,
        params: Mapping[str, str] | None = None,
        body: Mapping[str, Any] | None = None,
        *,
        repeat: bool = False,
        priority: Priority = Priority.POLL,
        is_superseded: Callable[[], bool] | None = None,
        on_send: Callable[[], None] | None = None,
    ) -> Any:
        """Send a request and return the payload of the answer.

        The server closes idle connections and drops all of them when it restarts.
        If that hits a command, ``repeat`` sends it once more. aiohttp does the
        same for GET requests by itself.
        """
        query = dict(params or {})
        if self._password is not None:
            query["auth"] = self._password
        try:
            # The lock includes the repetition. Otherwise, a newer command could
            # get in between, and the repeated one would undo it.
            async with self._lock.hold(priority):
                if is_superseded is not None and is_superseded():
                    raise SelveSupersededError("a newer command has replaced it")
                if on_send is not None:
                    on_send()
                status, text = await self._async_exchange_or_repeat(
                    method,
                    path,
                    query,
                    body,
                    repeat=repeat,
                    is_superseded=is_superseded,
                    on_send=on_send,
                )
        except (TimeoutError, aiohttp.ClientError, OSError, ValueError) as err:
            # "from None", because the original error can contain the URL and with
            # it the password
            raise SelveConnectionError(type(err).__name__) from None

        if status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
            raise SelveAuthError(f"HTTP {status}")
        if status != HTTPStatus.OK:
            raise SelveResponseError(f"HTTP {status}")
        if body is not None and not text.strip():
            # The API documentation does not describe the answer to a command
            _LOGGER.debug("Command was acknowledged without an answer")
            return {}
        try:
            return parse_response(text)
        except SelveError as err:
            if isinstance(err.__cause__, json.JSONDecodeError):
                self._log_outline(err.__cause__)
            # The server could repeat the request, and with it the password or the
            # radio address. People post these texts in public issues.
            message = self._redact(str(err))
            if address := query.get("adr"):
                message = re.sub(re.escape(address), "***", message, flags=re.I)
            raise type(err)(message[:MAX_TEXT]) from None

    async def _async_exchange_or_repeat(
        self,
        method: str,
        path: str,
        query: Mapping[str, str],
        body: Mapping[str, Any] | None,
        *,
        repeat: bool,
        is_superseded: Callable[[], bool] | None,
        on_send: Callable[[], None] | None,
    ) -> tuple[int, str]:
        """Send one request, and once more if the server dropped the connection."""
        try:
            return await self._async_exchange(method, path, query, body)
        except (TimeoutError, aiohttp.ClientError, OSError) as err:
            # If a newer command waits, the repetition would only hold it up
            is_obsolete = is_superseded is not None and is_superseded()
            if is_obsolete or not (repeat and _was_dropped(err)):
                was_sent = not _never_sent(err)
                is_timeout = was_sent and isinstance(err, TimeoutError)
                error = SelveTimeoutError if is_timeout else SelveConnectionError
                raise error(type(err).__name__, outcome_unknown=was_sent) from None
        if on_send is not None:
            on_send()
        try:
            return await self._async_exchange(method, path, query, body)
        except (TimeoutError, aiohttp.ClientError, OSError) as again:
            # The first attempt was sent, and the connection dropped
            raise SelveConnectionError(
                type(again).__name__, outcome_unknown=True
            ) from None

    async def _async_exchange(
        self,
        method: str,
        path: str,
        query: Mapping[str, str],
        body: Mapping[str, Any] | None,
    ) -> tuple[int, str]:
        """Send one request and return status and text of the answer."""
        async with self._session.request(
            method,
            f"http://{self.host}/{path}",
            params=query,
            json=body,
            timeout=self._timeout or REQUEST_TIMEOUT,
            allow_redirects=False,
        ) as response:
            return response.status, await _async_read(response)

    def _log_outline(self, err: json.JSONDecodeError) -> None:
        """Show how an answer that is not valid JSON looks, without its values."""
        if not _LOGGER.isEnabledFor(logging.DEBUG):
            return
        half = _OUTLINE_SIZE // 2
        _LOGGER.debug(
            "The answer is not valid JSON at character %d of %d. It starts with %r. "
            "Around that place, it is %r. Values are replaced by x and 0",
            err.pos,
            len(err.doc),
            self._outline(err.doc, 0, _OUTLINE_SIZE),
            self._outline(err.doc, max(0, err.pos - half), err.pos + half),
        )

    def _outline(self, text: str, start: int, end: int) -> str:
        """Return a part of an answer without its values."""
        # With some text around it, so that no password or word is cut in two
        first = max(0, start - MAX_ERROR_SIZE)
        part = text[first : end + MAX_ERROR_SIZE]
        if self._secret is not None:
            part = self._secret.sub(lambda match: "x" * len(match[0]), part)
        return _hide_values(part)[start - first : end - first]

    def _redact(self, message: str) -> str:
        """Remove the password, also in the forms that a URL or JSON gives it."""
        return message if self._secret is None else self._secret.sub("***", message)


def _was_dropped(err: Exception) -> bool:
    """Return True if the server closed the connection instead of answering."""
    return isinstance(
        err, (aiohttp.ServerDisconnectedError, aiohttp.ClientOSError, ConnectionError)
    ) and not _never_sent(err)


def _never_sent(err: Exception) -> bool:
    """Return True if the request did not leave Home Assistant."""
    # A timeout while the connection is built means nothing was sent yet
    return isinstance(
        err, (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError)
    )
