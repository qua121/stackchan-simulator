"""The server that tells the official M5Stack StackChan where its conversation server is.

Before its first conversation the product's AI agent sends a description of itself to a
configuration server and gets back the address of the conversation server. Written for
this project from the behaviour of ``78/xiaozhi-esp32`` v2.5.2 (``main/ota.cc``) as
changed by ``m5stack/StackChan`` (0ba4c6b, ``firmware/patches/xiaozhi-esp32.patch``).

Only a server that the user names is ever asked: the device's own default is not used.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import httpx

from . import cjson, m5stack_mcp
from .proxy import http_client
from .simloop import SimLoop

_TIMEOUT_S = 15.0
_SHORTEST_URL = 10  # characters

#: Answers to :func:`activate`.
ACTIVATED, WAITING, REFUSED = "activated", "waiting", "refused"


class ConfigError(Exception):
    """The configuration server gave no usable answer."""


@dataclass(frozen=True)
class Config:
    """What the device takes from the answer of the configuration server."""

    websocket: dict | None  # text and numbers only
    has_mqtt: bool
    needs_binding: bool  # the owner has to register the device first
    code: str  # for that; the device does not show it
    challenge: str | None
    firmware_url: str | None  # of an upgrade that is ordered
    firmware_version: str


def _headers(sim: SimLoop) -> dict[str, str]:
    return {
        "Activation-Version": "1",  # the device has no serial number
        "Device-Id": m5stack_mcp.MAC,
        "Client-Id": sim.memory.uuid,
        "User-Agent": f"{m5stack_mcp.BOARD}/{m5stack_mcp.VERSION}",
        "Accept-Language": "en-US",
        "Content-Type": "application/json",
    }


async def _post(sim: SimLoop, url: str, body: str) -> httpx.Response:
    try:
        async with http_client(url, _TIMEOUT_S) as http:
            return await http.post(url, headers=_headers(sim), content=body)
    except Exception as exc:  # an odd address fails in many ways; the device tries again
        raise ConfigError(type(exc).__name__) from exc


def _text(values: object, name: str) -> str | None:
    value = cjson.get(values, name)
    return value if isinstance(value, str) else None


def _read(answer: object) -> Config:
    websocket = cjson.get(answer, "websocket")
    if isinstance(websocket, dict):
        websocket = {
            name: cjson.to_int(value) if cjson.is_number(value) else value
            for name, value in websocket.items()
            if isinstance(value, str) or cjson.is_number(value)
        }
    else:
        websocket = None
    activation = cjson.get(answer, "activation")
    code = _text(activation, "code")
    firmware = cjson.get(answer, "firmware")
    version, url = _text(firmware, "version"), _text(firmware, "url")
    # The simulator's version is no number that others could be newer than.
    forced = cjson.get(firmware, "force")
    upgrade = None not in (version, url) and cjson.is_number(forced) and cjson.to_int(forced) == 1
    return Config(
        websocket=websocket,
        has_mqtt=isinstance(cjson.get(answer, "mqtt"), dict),
        needs_binding=code is not None,
        code=code or "",
        challenge=_text(activation, "challenge"),
        firmware_url=url if upgrade else None,
        firmware_version=version if upgrade else "",
    )


async def fetch(sim: SimLoop, url: str) -> Config:
    """Describe the device to the server at ``url`` and return what it answers."""
    if len(url) < _SHORTEST_URL:
        raise ConfigError("the address is too short")
    response = await _post(sim, url, m5stack_mcp.system_info(sim))
    if response.status_code != 200:
        raise ConfigError(f"HTTP {response.status_code}")
    try:
        answer = cjson.parse(response.content.decode("utf-8", "replace"))
    except (ValueError, RecursionError) as exc:
        raise ConfigError("the answer is not JSON") from exc
    return _read(answer)


async def activate(sim: SimLoop, url: str) -> str:
    """Answer the challenge of the server. Without a serial number that is ``{}``."""
    try:
        response = await _post(sim, url.removesuffix("/") + "/activate", json.dumps({}))
    except ConfigError:
        return REFUSED
    return {200: ACTIVATED, 202: WAITING}.get(response.status_code, REFUSED)
