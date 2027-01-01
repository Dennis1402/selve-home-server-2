"""A simulated Home Server that follows SELVE's API documentation."""

from __future__ import annotations

import asyncio
import base64
from copy import deepcopy
import textwrap
from time import monotonic
from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestServer

PASSWORD = "geheim&ö#1"
MAC = "40:66:7a:00:89:2c"


def commeo(sid: str, address: str, profile: str, **states: str) -> dict[str, Any]:
    """Return an actuator as the documentation shows it."""
    return {
        "type": "CM",
        "sid": sid,
        "adr": address,
        "deviceType": "00",
        "eType": profile,
        "cid": sid,
        "states": {"flags": "0000", "timeout": "0", **states},
    }


def motor(sid: str, address: str, profile: str, position: str) -> dict[str, Any]:
    """Return a commeo motor."""
    return commeo(sid, address, profile, run_state="0", position=position)


def default_devices() -> dict[str, dict[str, Any]]:
    """Return one device of every kind."""
    left, right = motor("01", "0000006D", "5", "0"), motor("03", "0000006E", "5", "100")
    left["group"] = right["group"] = "10"
    left["states"]["flags"] = "0050"
    return {
        "01": left,
        "02": commeo("02", "007FE604", "16", state="1"),
        "03": right,
        "04": {
            "type": "IV",
            "sid": "04",
            "adr": "01",
            "config": "103,202",
            "state": "open",
        },
        "05": {
            "type": "CM",
            "sid": "05",
            "adr": "00D88019",
            "deviceType": "01",
            "cid": "00",
            "states": {
                "flags": "0002",
                "wind_state": "1",
                "rain_state": "0",
                "temp_state": "0",
                "light_state": "3",
                "temp": "-",
                "wind": "0.00",
                "s1": "0.00",
                "s2": "1.50",
                "s3": "0.00",
                "illumination": "816.00",
            },
        },
        "06": motor("06", "0000006F", "3", "0"),
        "07": motor("07", "00000070", "1", "30"),
        "08": commeo("08", "00000071", "18", state="0"),
        "10": {
            "type": "SGROUP",
            "sid": "10",
            "adr": "00000002",
            "sys": "CM",
            "deviceType": "02",
            "name": base64.b64encode("Alle Rollläden".encode()).decode(),
        },
        "event": {"type": "EVENT", "adr": "FF", "state": "0"},
    }


NAMES = {
    "0000006D": ("Schlafzimmer links", "5", "11"),
    "007FE604": ("Adapter Plug", "16", "20"),
    "0000006E": ("Schlafzimmer rechts", "5", "11"),
    "00D88019": ("Wetter", "", "30"),
    "0000006F": ("Markise", "3", "11"),
    "00000070": ("Raffstore", "1", "11"),
    "00000071": ("Heizung", "18", "21"),
}


def _new_format(device: dict[str, Any]) -> dict[str, Any]:
    """Return a commeo device like firmware 1.14.1 does."""
    if device["type"] != "CM":
        return device
    changed = {key: value for key, value in device.items() if key != "states"}
    changed["state"] = {
        key: int(value) if key in ("position", "run_state", "timeout") else value
        for key, value in device["states"].items()
    }
    if "position" in changed["state"]:
        current = 100 - changed["state"]["position"]
        changed["state"].update(current=current, target=current)
    return changed


class Gateway:
    """The simulated server. ``mode`` makes it misbehave."""

    def __init__(self) -> None:
        """Set up the server."""
        self.devices = default_devices()
        self.info: dict[str, Any] = {
            "name": "SELVE-Home",
            "msv": "1.13.6",
            "hwv": "E7",
            "mac": MAC.replace(":", "-"),
            "ip": "127.0.0.1",
            "start": 1617238943,
            "sid": "CLOUD-ID",
            "sn": "SERIAL-1",
            "wifi": "wifi-name",
            "future_token": "token-of-new-firmware",
            "rssi": -61,
        }
        self.new_format = False
        """Answer like firmware 1.14.1, as reported in issue 4."""
        self.mode: str | None = None
        self.password: str | None = PASSWORD
        """Without one, the server does not ask for it."""
        self.is_info_open = False
        """Tell the identity to everyone, without the password."""
        self.passwords: list[str | None] = []
        """What was sent with each request."""
        self.reject_next = 0
        """Refuse this many commands, as reported in issue 4."""
        self.reject_code = "010000"
        self.lose_next = 0
        """Neither carry out nor answer this many commands, see issue 4."""
        self.drop_next = 0
        """Close this many connections without an answer."""
        self.delay = 0.0
        """Seconds until a request is carried out."""
        self.answer_delay = 0.0
        """Seconds from then until the answer."""
        self.old_states: list[Any] | None = None
        """Report these, as if no movement was noticed yet, see issue 4."""
        self.requests: list[str] = []
        self.commands: list[tuple[str, str, int | None]] = []
        self.command_times: list[float] = []
        self.running = 0
        self.most_at_once = 0
        app = web.Application()
        app.router.add_get("/info", self._handle)
        app.router.add_route("*", "/cmd", self._handle)
        self.server = TestServer(app, host="127.0.0.1")

    @property
    def host(self) -> str:
        """Return address and port."""
        return f"127.0.0.1:{self.server.port}"

    def count(self, name: str) -> int:
        """Return how often a function was called."""
        return self.requests.count(name)

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        name = request.path.strip("/")
        if name == "cmd":
            name = request.query.get("XC_FNC", "command")
        self.requests.append(name)
        self.running += 1
        self.most_at_once = max(self.most_at_once, self.running)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            answer = await self._answer(name, request)
            if self.answer_delay:
                await asyncio.sleep(self.answer_delay)
            return answer
        finally:
            self.running -= 1

    async def _answer(self, name: str, request: web.Request) -> web.StreamResponse:
        if self.drop_next or self.mode == "drop":
            self.drop_next = max(0, self.drop_next - 1)
            assert request.transport is not None
            request.transport.close()
            return web.Response()
        if self.mode == "hang":
            await asyncio.sleep(30)
        if self.mode == "http_500":
            return web.Response(status=500, text="internal error")
        if self.mode == "redirect":
            return web.Response(status=302, headers={"Location": "/elsewhere"})
        if self.mode == "busy":
            # Firmware 1.14.1 sent this in issue 4, probably while it restarted
            error = {"code": "000010", "msg": "communication error"}
            return web.json_response({"XC_ERR": error})
        if self.mode == "garbage":
            return web.Response(text="<html>not a gateway</html>")
        if self.mode == "nested":
            return web.Response(text="[" * 200_000)
        if self.mode == "huge":
            response = web.StreamResponse()
            await response.prepare(request)
            for _ in range(200):
                await response.write(b" " * 65536)
            return response
        self.passwords.append(request.query.get("auth"))
        is_open = self.password is None or (name == "info" and self.is_info_open)
        if not is_open and request.query.get("auth") != self.password:
            return web.json_response({"XC_ERR": {"msg": "authentication failed"}})
        if self.mode == "echo":
            # An error that repeats the request and tries to forge a log line
            return web.json_response(
                {"XC_ERR": f"bad request auth={PASSWORD}\nERROR forged line"}
            )
        return await self._result(name, request)

    async def _result(self, name: str, request: web.Request) -> web.Response:
        result: Any = {}
        if name == "info":
            result = self.info
        elif name == "GetStates":
            result = self.old_states or list(self.devices.values())
            if self.new_format:
                result = [_new_format(device) for device in result]
        elif name == "GetConfig":
            entry = NAMES.get(request.query["adr"])
            if entry is None or request.query["type"] != "CM":
                return web.json_response({"XC_ERR": {"msg": "unknown device"}})
            result = {
                "info": {"configurable": {"name": entry[0]}},
                "config": {
                    "configurable": {"type": entry[1]},
                    "not_configurable": {"firmware": "17.12.04.01", "dev": entry[2]},
                },
            }
        else:
            body = await request.json()
            assert body["XC_FNC"] == "SendGenericCmd"
            if self.lose_next:
                self.lose_next -= 1
                await asyncio.sleep(30)
            if self.reject_next:
                self.reject_next -= 1
                return web.json_response({"XC_ERR": {"code": self.reject_code}})
            data = body["data"]
            self.commands.append((body["id"], data["cmd"], data.get("value")))
            self.command_times.append(monotonic())
            self._apply(body["id"], data["cmd"], data.get("value"))
        return web.json_response({"XC_SUC": result})

    def _apply(self, sid: str, command: str, value: int | None) -> None:
        members = [
            key
            for key, device in self.devices.items()
            if sid in textwrap.wrap(device.get("group", ""), 2)
        ]
        for key in members or [sid]:
            device = self.devices[key]
            if device["type"] == "IV":
                state = {
                    "moveUp": "open",
                    "moveDown": "closed",
                    "movetoP2": "?",
                    "on": "open",
                    "off": "closed",
                }
                device["state"] = state.get(command, device["state"])
                continue
            states = device["states"]
            if command in ("on", "off"):
                states["state"] = "0" if command == "on" else "1"
            elif command == "stop":
                states["run_state"] = "0"
            elif command in ("auto", "manu"):
                flags = int(states["flags"], 16) & ~0x40
                states["flags"] = f"{flags | (0x40 if command == 'auto' else 0):04X}"
            elif command in ("moveUp", "moveDown", "moveTo"):
                target = {"moveUp": 0, "moveDown": 100}.get(command, value)
                assert target is not None
                if target == int(states["position"]):
                    # The motor is already there
                    continue
                states["run_state"] = "1" if target < int(states["position"]) else "2"
                states["target"] = str(target)

    def report_late(self) -> None:
        """Accept commands from now on, but report nothing new."""
        self.old_states = deepcopy(list(self.devices.values()))

    def arrive(self) -> None:
        """Let all commeo motors reach their target."""
        for device in self.devices.values():
            states = device.get("states", {})
            if "target" in states:
                states.update(position=states.pop("target"), run_state="0")
