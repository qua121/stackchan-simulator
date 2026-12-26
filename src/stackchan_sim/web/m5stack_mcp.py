"""MCP tools of the official M5Stack StackChan (K151), served over HTTP.

The tool names, descriptions, arguments and results follow ``m5stack/StackChan``
(0ba4c6b, ``firmware/main/hal/hal_mcp.cpp``); the JSON-RPC behaviour follows
``78/xiaozhi-esp32`` v2.5.2 (``main/mcp_server.cc``), which the firmware embeds.
The descriptions of the ``self.robot`` tools are the original texts, because they
decide how an LLM uses the tools (MIT License, see THIRD_PARTY_NOTICES.md). The
rest, including the descriptions of xiaozhi's general tools, is written here
independently.

Differences from the device:

* The device exchanges these JSON-RPC messages with its xiaozhi server over that
  service's own connection. Here a client on the PC connects with MCP's Streamable
  HTTP transport instead: ``POST /mcp``, one JSON response per request.
* The firmware upgrade downloads and checks the file but installs nothing. The network,
  the ids and the details of the chip and the firmware are placeholders.
* Messages the device silently drops get HTTP 400, and string ids are accepted.

Like the device, the server speaks protocol version 2024-11-05. Clients of the
later revisions without ``initialize`` (2026-07-28 on) fall back to it when their
first request gets a 400 that is not one of the new JSON-RPC errors.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from ..m5stack_motion import read_head, spring_for_speed
from .m5stack_firmware import upgrade_firmware
from .m5stack_pictures import (
    MAC,
    UUID,
    PictureError,
    preview_image,
    take_photo,
    upload_snapshot,
)
from .simloop import SimLoop

PATH = "/mcp"
PROTOCOL_VERSION = "2024-11-05"
_FIRST_VERSION_WITHOUT_INITIALIZE = "2026-07-28"
_UNCHANGED = -9999  # default yaw/pitch of set_head_angles: leave that axis alone

_SCREEN_SIZE = {"width": 320, "height": 240}
_SSID = "simulator"
_BOARD = "m5stack-stack-chan"
_VERSION = "0.0.0-simulator"
_REBOOT_DELAY_S = 1.0
_reboots: set[asyncio.Task] = set()

INVALID_PARAMS = -32602
METHOD_NOT_FOUND = -32601
TOOL_FAILED = -32603


class _RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def _integer(
    default: int | None, minimum: int | None = None, maximum: int | None = None
) -> dict:
    """An integer argument; it is required if ``default`` is None."""
    prop = {"type": "integer", "default": default, "minimum": minimum, "maximum": maximum}
    return {k: v for k, v in prop.items() if v is not None}


def _get_device_status(sim: SimLoop) -> str:
    return json.dumps(
        {
            "audio_speaker": {"volume": sim.output_volume},
            # The firmware accepts another theme without changing to it.
            "screen": {"brightness": sim.brightness, "theme": "light"},
            "battery": {"level": sim.battery_level, "charging": sim.battery_charging},
            "network": {"type": "wifi", "ssid": _SSID, "signal": "strong"},
        }
    )


def _set_volume(sim: SimLoop, volume: int) -> bool:
    sim.set_output_volume(volume)
    return True


def _set_brightness(sim: SimLoop, brightness: int) -> bool:
    sim.set_brightness(brightness)
    return True


def _set_theme(_sim: SimLoop, theme: str) -> bool:
    return theme in ("light", "dark")


def _get_system_info(_sim: SimLoop) -> str:
    return json.dumps(
        {
            "version": 2,
            "language": "en-US",
            "flash_size": 16 * 1024 * 1024,
            "minimum_free_heap_size": "0",
            "mac_address": MAC,
            "uuid": UUID,
            "chip_model_name": "esp32s3",
            "chip_info": {"model": 9, "cores": 2, "revision": 0, "features": 0},
            "application": {
                "name": "stack-chan",
                "version": _VERSION,
                "compile_time": "",
                "idf_version": "",
                "elf_sha256": "0" * 64,
            },
            "partition_table": [],
            "ota": {"label": "ota_0"},
            "display": {"monochrome": False, **_SCREEN_SIZE},
            "board": {
                "type": _BOARD,
                "name": _BOARD,
                "manufacturer": "m5stack",
                "ssid": _SSID,
                "rssi": -50,
                "channel": 1,
                "ip": "127.0.0.1",
                "mac": MAC,
            },
        }
    )


def reboot(sim: SimLoop) -> bool:
    """Restart the device a moment later."""
    async def later() -> None:
        await asyncio.sleep(_REBOOT_DELAY_S)
        sim.reset()
        await sim.broadcast_state()

    task = asyncio.create_task(later())
    _reboots.add(task)  # keeps it from being garbage collected
    task.add_done_callback(_reboots.discard)
    return True


def _get_screen_info(_sim: SimLoop) -> str:
    return json.dumps({**_SCREEN_SIZE, "monochrome": False})


def _set_assets_url(sim: SimLoop, url: str) -> bool:
    sim.memory.store(assets_url=url)
    return True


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
    # Like the device, this leaves quotes in a message as they are, so that the text
    # is not valid JSON then.
    listed = (
        f'{{"id": {r.id}, "duration_ms": {r.duration_ms}, "message": "{r.message}", '
        f'"repeat": {"true" if r.repeat else "false"}}}'
        for r in sim.reminders.active
    )
    return f"[{', '.join(listed)}]"


def _stop_reminder(sim: SimLoop, id: int) -> bool:
    sim.reminders.stop(id)
    return True


# name -> (handler, description, properties)
_Value = bool | int | str
_TOOLS: dict[
    str, tuple[Callable[..., _Value | Awaitable[_Value]], str, dict[str, dict]]
] = {
    "self.get_device_status": (
        _get_device_status,
        "Read the device's present state: speaker volume, screen brightness and theme, "
        "battery and network. Call it to answer questions about that state, and before "
        "changing a value relative to the present one, such as making the sound louder.",
        {},
    ),
    "self.audio_speaker.set_volume": (
        _set_volume,
        "Change the speaker volume (0-100). Read the present volume with "
        "`self.get_device_status` first if you do not know it.",
        {"volume": _integer(None, 0, 100)},
    ),
    "self.screen.set_brightness": (
        _set_brightness,
        "Change how bright the screen is (0-100).",
        {"brightness": _integer(None, 0, 100)},
    ),
    "self.screen.set_theme": (
        _set_theme,
        "Choose the screen theme: `light` or `dark`.",
        {"theme": {"type": "string"}},
    ),
    "self.camera.take_photo": (
        take_photo,
        "You can see through the robot's camera. Whenever the user wants you to look at "
        "something, call this to take a photo. `question` is what you want to know about "
        "the photo; the answer comes back as JSON.",
        {"question": {"type": "string"}},
    ),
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
    "self.get_system_info": (_get_system_info, "Details of the chip, firmware, screen and network", {}),
    "self.reboot": (reboot, "Restart the device", {}),
    "self.upgrade_firmware": (
        upgrade_firmware,
        "Download the firmware at a URL, install it and restart the device",
        # The firmware gives a description where its library takes the default value.
        {"url": {"type": "string", "default": "Where to get the firmware"}},
    ),
    "self.screen.get_info": (
        _get_screen_info,
        "Width and height of the screen, and whether it is monochrome",
        {},
    ),
    "self.screen.snapshot": (
        upload_snapshot,
        "Send a picture of what the screen shows to a URL",
        {"url": {"type": "string"}, "quality": _integer(80, 1, 100)},
    ),
    "self.screen.preview_image": (
        preview_image,
        "Show the image at a URL on the screen for a moment",
        {"url": {"type": "string"}},
    ),
    "self.assets.set_download_url": (
        _set_assets_url,
        "Store the URL that the assets are downloaded from",
        {"url": {"type": "string"}},
    ),
}
# Meant for the user, not for the LLM: listed only if the client asks for them.
_USER_TOOLS = {
    "self.get_system_info",
    "self.reboot",
    "self.upgrade_firmware",
    "self.screen.get_info",
    "self.screen.snapshot",
    "self.screen.preview_image",
    "self.assets.set_download_url",
}


def _tool_entry(name: str) -> dict:
    _handler, description, properties = _TOOLS[name]
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required := [key for key, prop in properties.items() if "default" not in prop]:
        schema["required"] = required
    entry = {"name": name, "description": description, "inputSchema": schema}
    if name in _USER_TOOLS:
        entry["annotations"] = {"audience": ["user"]}
    return entry


def _arguments(properties: dict[str, dict], given: dict) -> dict[str, Any]:
    """Check ``given`` like the device; unknown arguments are ignored."""
    result = {}
    for name, prop in properties.items():
        if name not in given:
            if "default" not in prop:
                raise _RpcError(INVALID_PARAMS, f"Missing required argument: {name}")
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


async def _call(sim: SimLoop, params: dict | None) -> dict:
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
    if inspect.isawaitable(value):
        try:
            value = await value
        except PictureError as exc:
            raise _RpcError(TOOL_FAILED, str(exc)) from exc
    text = value if isinstance(value, str) else json.dumps(value)
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _use_vision_service(sim: SimLoop, params: dict | None) -> None:
    """Keep where to send photos, which the client says when it connects."""
    capabilities = (params or {}).get("capabilities")
    vision = capabilities.get("vision") if isinstance(capabilities, dict) else None
    if isinstance(vision, dict) and isinstance(vision.get("url"), str):
        token = vision.get("token")
        sim.vision_service = (vision["url"], token if isinstance(token, str) else "")


def _list_tools(params: dict) -> list[dict]:
    """The tools from the one that ``cursor`` names, or all of them.

    The device splits lists over 8000 bytes, which this one does not reach.
    """
    names = list(_TOOLS)
    cursor = params.get("cursor")
    if isinstance(cursor, str) and cursor:
        names = names[names.index(cursor) :] if cursor in _TOOLS else []
    if params.get("withUserTools") is not True:
        names = [name for name in names if name not in _USER_TOOLS]
    if not names:
        # The device's words for any empty list; the name of the tool is missing there too.
        raise _RpcError(
            TOOL_FAILED, "Failed to add tool  because of payload size limit"
        )
    return [_tool_entry(name) for name in names]


async def _result(sim: SimLoop, method: str, params: dict | None) -> dict:
    if method == "initialize":
        _use_vision_service(sim, params)
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": _BOARD, "version": _VERSION},
        }
    if method == "tools/list":
        return {"tools": _list_tools(params or {})}
    if method == "tools/call":
        return await _call(sim, params)
    raise _RpcError(METHOD_NOT_FOUND, f"Method not implemented: {method}")


async def _reply(
    sim: SimLoop, message_id: int | str, method: str, params: dict | None
) -> dict:
    reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message_id}
    try:
        reply["result"] = await _result(sim, method, params)
    except _RpcError as exc:
        reply["error"] = {"code": exc.code, "message": str(exc)}
    return reply


async def answer(sim: SimLoop, message: Any) -> dict | None:
    """The reply to a message that came over the device's own connection, if any.

    Like the device, this drops what it does not understand.
    """
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return None
    method, params, message_id = (message.get(k) for k in ("method", "params", "id"))
    if (
        not isinstance(method, str)
        or method.startswith("notifications")
        or not (params is None or isinstance(params, dict))
        or type(message_id) is not int
    ):
        return None
    return await _reply(sim, message_id, method, params)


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

        reply = await _reply(sim, message_id, method, params)
        await sim.broadcast_state()
        return JSONResponse(reply)

    @router.api_route(PATH, methods=["GET", "DELETE"])
    async def not_offered() -> Response:
        return Response(status_code=405, headers={"Allow": "POST"})

    return router
