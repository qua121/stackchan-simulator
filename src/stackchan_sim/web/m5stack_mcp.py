"""MCP tools of the official M5Stack StackChan (K151), served over HTTP.

The tool names, descriptions, arguments and results follow ``m5stack/StackChan``
(0ba4c6b, ``firmware/main/hal/hal_mcp.cpp``); the JSON-RPC behaviour follows
``78/xiaozhi-esp32`` v2.5.2 (``main/mcp_server.cc``), which the firmware embeds.
The descriptions are the original texts, because they decide how an LLM uses the
tools (MIT License, see THIRD_PARTY_NOTICES.md). The rest is implemented here
independently.

Differences from the device:

* The device exchanges these JSON-RPC messages with its xiaozhi server over that
  service's own connection. Here a client on the PC connects with MCP's Streamable
  HTTP transport instead: ``POST /mcp``, one JSON response per request.
* Only the six robot tools exist, not xiaozhi's general ones (volume, camera, ...).
* Messages the device silently drops get HTTP 400, and string ids are accepted.

Like the device, the server speaks protocol version 2024-11-05. Clients of the
later revisions without ``initialize`` (2026-07-28 on) fall back to it when their
first request gets a 400 that is not one of the new JSON-RPC errors.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from ..m5stack_motion import read_head, spring_for_speed
from .simloop import SimLoop

PATH = "/mcp"
PROTOCOL_VERSION = "2024-11-05"
_FIRST_VERSION_WITHOUT_INITIALIZE = "2026-07-28"
_UNCHANGED = -9999  # default yaw/pitch of set_head_angles: leave that axis alone

INVALID_PARAMS = -32602
METHOD_NOT_FOUND = -32601


class _RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def _integer(default: int, minimum: int | None = None, maximum: int | None = None) -> dict:
    prop = {"type": "integer", "default": default, "minimum": minimum, "maximum": maximum}
    return {k: v for k, v in prop.items() if v is not None}


def _get_head_angles(sim: SimLoop) -> str:
    yaw, pitch = read_head(*sim.head_pose())
    # The device divides the 0.1 deg reading as an integer (toward zero).
    return json.dumps({"yaw": int(yaw / 10), "pitch": int(pitch / 10)})


def _set_head_angles(sim: SimLoop, yaw: int, pitch: int, speed: int) -> bool:
    sim.move_head(
        None if yaw == _UNCHANGED else yaw * 10,
        None if pitch == _UNCHANGED else pitch * 10,
        spring_for_speed(speed),
    )
    return True


def _set_led_color(sim: SimLoop, red: int, green: int, blue: int) -> bool:
    sim.set_leds((red, green, blue), (red, green, blue))
    return True


def _create_reminder(
    sim: SimLoop, duration_seconds: int, message: str, repeat: bool
) -> int:
    return sim.create_reminder(duration_seconds, message or "Time's up!", repeat)


def _get_reminders(sim: SimLoop) -> str:
    return json.dumps(
        [
            {
                "id": r.id,
                "duration_ms": r.duration_ms,
                "message": r.message,
                "repeat": r.repeat,
            }
            for r in sim.reminders.active
        ],
        ensure_ascii=False,
    )


def _stop_reminder(sim: SimLoop, id: int) -> bool:
    sim.reminders.stop(id)
    return True


# name -> (handler, description, properties)
_TOOLS: dict[str, tuple[Callable[..., bool | int | str], str, dict[str, dict]]] = {
    "self.robot.get_head_angles": (
        _get_head_angles,
        "Returns current yaw/pitch in degrees. Neutral position is {yaw:0, pitch:0}.",
        {},
    ),
    "self.robot.set_head_angles": (
        _set_head_angles,
        "Adjust head position. GUIDELINES: "
        "1. For natural interaction, stay within +/- 45 degrees. "
        "2. Only use values > 70 if the user explicitly asks to look far away/behind. "
        "3. Max ranges: Yaw(-128 to 128, -128 as your left), Pitch(0 to 90, 90 as your up). "
        "Speed(100-1000, 150 is natural).",
        {
            "yaw": _integer(_UNCHANGED, _UNCHANGED, 128),
            "pitch": _integer(_UNCHANGED, _UNCHANGED, 90),
            "speed": _integer(150, 100, 1000),
        },
    ),
    "self.robot.set_led_color": (
        _set_led_color,
        "Set the color of the robot's INTERNAL onboard LED. This is NOT for room lights. "
        "Values: 0-168 (safe range). Red=168,0,0; Green=0,168,0; Blue=0,0,168; "
        "White=100,100,100; Off=0,0,0.",
        {c: _integer(0, 0, 168) for c in ("red", "green", "blue")},
    ),
    "self.robot.create_reminder": (
        _create_reminder,
        "Create a reminder. Duration is in seconds. Message is what to say when time is "
        "up. Set repeat to true to repeat the reminder.",
        {
            "duration_seconds": _integer(60, 1, 86400),
            "message": {"type": "string", "default": "Time's up!"},
            "repeat": {"type": "boolean", "default": False},
        },
    ),
    "self.robot.get_reminders": (
        _get_reminders,
        "Get list of active reminders.",
        {},
    ),
    "self.robot.stop_reminder": (
        _stop_reminder,
        "Stop a reminder by ID.",
        {"id": _integer(-1)},
    ),
}


def _arguments(properties: dict[str, dict], given: dict) -> dict[str, Any]:
    """Check ``given`` like the device; unknown arguments are ignored."""
    result = {}
    for name, prop in properties.items():
        if name not in given:
            result[name] = prop["default"]
            continue
        value = given[name]
        is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
        if not {
            "integer": is_number,
            "string": isinstance(value, str),
            "boolean": isinstance(value, bool),
        }[prop["type"]]:
            raise _RpcError(INVALID_PARAMS, f"Invalid type for argument: {name}")
        if prop["type"] == "integer":
            # Fractions are cut off and values are limited to 32 bits.
            value = int(min(max(value, -(2**31)), 2**31 - 1))
            for key, bad, text in (
                ("minimum", value < prop.get("minimum", value), "is below minimum"),
                ("maximum", value > prop.get("maximum", value), "exceeds maximum"),
            ):
                if bad:
                    raise _RpcError(
                        INVALID_PARAMS,
                        f"Property '{name}': value {value} {text} {prop[key]}",
                    )
        result[name] = value
    return result


def _call(sim: SimLoop, params: dict | None) -> dict:
    if params is None:
        raise _RpcError(INVALID_PARAMS, "Missing params")
    name = params.get("name")
    if not isinstance(name, str):
        raise _RpcError(INVALID_PARAMS, "Missing tool name")
    given = params.get("arguments", {})
    if not isinstance(given, dict):
        raise _RpcError(INVALID_PARAMS, "Invalid arguments: expected object")
    if name not in _TOOLS:
        raise _RpcError(INVALID_PARAMS, f"Unknown tool: {name}")
    handler, _description, properties = _TOOLS[name]
    value = handler(sim, **_arguments(properties, given))
    text = value if isinstance(value, str) else json.dumps(value)
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _result(sim: SimLoop, method: str, params: dict | None) -> dict:
    if method == "initialize":
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "stackchan-simulator", "version": "0.1.0"},
        }
    if method == "tools/list":
        return {
            "tools": [
                {
                    "name": name,
                    "description": description,
                    "inputSchema": {"type": "object", "properties": properties},
                }
                for name, (_handler, description, properties) in _TOOLS.items()
            ]
        }
    if method == "tools/call":
        return _call(sim, params)
    raise _RpcError(METHOD_NOT_FOUND, f"Method not implemented: {method}")


def is_local_origin(origin: str) -> bool:
    try:
        return urlsplit(origin).hostname in ("localhost", "127.0.0.1", "::1")
    except ValueError:
        return False


def create_router(sim: SimLoop) -> APIRouter:
    """Routes that serve the tools at :data:`PATH`, driving ``sim``."""
    router = APIRouter()

    @router.post(PATH)
    async def mcp(request: Request) -> Response:
        # MCP requires this check: it keeps other web sites from driving the robot.
        origin = request.headers.get("origin")
        if origin is not None and not is_local_origin(origin):
            return PlainTextResponse("forbidden origin", status_code=403)
        version = request.headers.get("mcp-protocol-version", "")
        if version >= _FIRST_VERSION_WITHOUT_INITIALIZE:
            return PlainTextResponse("send initialize first", status_code=400)

        try:
            message = json.loads(await request.body())
        except ValueError:
            message = None
        if (
            not isinstance(message, dict)
            or message.get("jsonrpc") != "2.0"
            or not isinstance(message.get("method"), str)
        ):
            return PlainTextResponse("invalid JSON-RPC message", status_code=400)
        method, params = message["method"], message.get("params")
        if method.startswith("notifications"):
            return Response(status_code=202)
        message_id = message.get("id")
        if (
            isinstance(message_id, bool)
            or not isinstance(message_id, (int, str))
            or not (params is None or isinstance(params, dict))
        ):
            return PlainTextResponse("invalid id or params", status_code=400)

        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message_id}
        try:
            reply["result"] = _result(sim, method, params)
        except _RpcError as exc:
            reply["error"] = {"code": exc.code, "message": str(exc)}
        await sim.broadcast_state()
        return JSONResponse(reply)

    @router.api_route(PATH, methods=["GET", "DELETE"])
    async def not_offered() -> Response:
        return Response(status_code=405, headers={"Allow": "POST"})

    return router
