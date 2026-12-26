"""Remote control of the official M5Stack StackChan (K151): the device side.

The product is a WebSocket *client*: while its AVATAR app is open it connects to a
server, which forwards commands from the phone app. :class:`RemoteClient` makes the
simulator connect the same way, so that a server can be tested without the robot.
Written for this project from the behaviour of ``m5stack/StackChan`` (0ba4c6b,
``firmware/main/hal/hal_ws_avatar.cpp``, ``apps/app_avatar`` and
``stackchan/json``).

A binary message is ``[type: 1 byte][payload length: 4 bytes, big endian][payload]``;
like the device, the client takes everything after the header as the payload.

The camera sends a test picture (:mod:`.m5stack_camera`). Not simulated: audio,
including that of calls, and continuous rotation of the yaw servo.
"""

from __future__ import annotations

import asyncio
import enum
import json
import logging
import math
import random
import re
import time
from collections.abc import Callable, Coroutine
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

from ..m5stack_avatar import Feature
from ..m5stack_motion import (
    DEFAULT_DAMPING,
    DEFAULT_STIFFNESS,
    read_head,
    spring_for_speed,
)
from . import contract
from .m5stack_camera import draw_picture
from .m5stack_lan import LanLink, parse_endpoint, send_in_time
from .m5stack_pictures import MAC
from .simloop import SimLoop
from .traffic import CHANNEL_REMOTE, Body

# The server's logger, so that messages appear in the same console output.
_log = logging.getLogger("uvicorn.error")

PATH = "/stackChan/ws"
#: Token of a device built from the published source; M5Stack's own is not public.
DEFAULT_TOKEN = "hi-stack-chan"

HEADER_SIZE = 5
_MAX_MESSAGE = 256 * 1024
_RETRY_S = 5.0
_RETRY_CHECK_S = 0.25
_HEARTBEAT_TIMEOUT_S = 10.0
_SEND_TIMEOUT_S = 1.0
_TICK_S = 0.02
_CAMERA_PERIOD_S = 0.35
_CAMERA_PERIOD_VIDEO_S = 0.7  # while showing received pictures
_JPEG_START = b"\xff\xd8"
_ANGLE_SYNC_S = 2.0  # commands closer together than this keep the head's momentum
_BUBBLE_S = 6.0
_TOAST_S = 12.0
_SPEAKING_S = 2.0
_HAPPY_S = 2.0
_HAPPY_WORDS = {"hello", "hi", "love"}
_HEX_NUMBER = re.compile(r"[ \t\n\v\f\r]*([+-]?)(?:0[xX](?=[0-9a-fA-F]))?([0-9a-fA-F]*)")
_MAX_SPRING = 10_000.0  # only guards against overflow; far above any useful value


class DataType(enum.IntEnum):
    """Message types of the protocol."""

    OPUS = 0x01
    JPEG = 0x02
    CONTROL_AVATAR = 0x03
    CONTROL_MOTION = 0x04
    START_CAMERA = 0x05
    STOP_CAMERA = 0x06
    TEXT_MESSAGE = 0x07
    REQUEST_CALL = 0x09
    DECLINE_CALL = 0x0A
    ACCEPT_CALL = 0x0B
    END_CALL = 0x0C
    SET_DEVICE_NAME = 0x0D
    GET_DEVICE_NAME = 0x0E
    IN_CALL = 0x0F
    PING = 0x10
    PONG = 0x11
    VIDEO_MODE_ON = 0x12
    VIDEO_MODE_OFF = 0x13
    DANCE = 0x14
    DEVICE_OFFLINE = 0x16
    DEVICE_ONLINE = 0x17
    START_AUDIO = 0x18
    STOP_AUDIO = 0x19
    AIMED_PHOTO = 0x1A
    APP_LAN_ADDRESS = 0x1B


def encode(kind: int, payload: bytes = b"") -> bytes:
    """Build a binary message."""
    return bytes([kind]) + len(payload).to_bytes(4, "big") + payload


def websocket_url(server_url: str) -> str:
    """The address the device connects to on ``server_url`` (http(s) or ws(s))."""
    base = re.sub(r"^http", "ws", server_url.rstrip("/"))
    return f"{base}{PATH}?deviceType=StackChan"


def _ints(values: Any, *names: str) -> dict[str, int]:
    """The entries of ``values`` that are integers; others are ignored."""
    if not isinstance(values, dict):
        return {}
    return {
        name: values[name]
        for name in names
        if type(values.get(name)) is int and abs(values[name]) < 2**31
    }


def _spring_value(values: dict, name: str, default: float) -> float:
    value = values.get(name)
    if type(value) not in (int, float) or not math.isfinite(value):
        return default
    return float(min(max(value, 0.0), _MAX_SPRING))


def _color(value: Any) -> tuple[int, int, int]:
    """``"#RRGGBB"`` -> rgb; off unless the length and the ``#`` are right.

    As with C's ``strtoul``, the digits before the first other character count.
    """
    if not isinstance(value, str) or not value.startswith("#"):
        return (0, 0, 0)
    if len(value.encode(errors="replace")) != 7:
        return (0, 0, 0)
    sign, digits = _HEX_NUMBER.match(value, 1).groups()
    number = int(digits or "0", 16) * (-1 if sign == "-" else 1)
    return (number >> 16) & 0xFF, (number >> 8) & 0xFF, number & 0xFF


def _reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


_JSON_DECODER = json.JSONDecoder(strict=False, parse_constant=_reject_constant)


def _read_json(payload: bytes) -> Any:
    """The first JSON value; like the device, ignore what follows it."""
    text = payload.partition(b"\0")[0].decode(errors="replace")
    return _JSON_DECODER.raw_decode(text.lstrip(" \t\r\n"))[0]


class Effects:
    """Temporary effects, numbered like the device's: the number freed last is used first."""

    def __init__(self, start: Callable[[Coroutine], asyncio.Task]):
        self._start = start
        self._running: list[asyncio.Task | None] = []
        self._free: list[int] = []

    def add(self, coroutine: Coroutine) -> int:
        task = self._start(coroutine)
        if self._free:
            number = self._free.pop()
            self._running[number] = task
        else:
            number = len(self._running)
            self._running.append(task)
        task.add_done_callback(lambda _: self._release(number, task))
        return number

    def remove(self, number: int) -> None:
        """Stop the effect that has this number now, if any, without tidying up after it."""
        if task := self._running[number]:
            task.cancel()
            self._release(number, task)

    def _release(self, number: int, task: asyncio.Task) -> None:
        if self._running[number] is task:
            self._running[number] = None
            self._free.append(number)


class RemoteClient:
    """Connects ``sim`` to a server as the device and carries out its commands."""

    def __init__(
        self,
        sim: SimLoop,
        server_url: str,
        make_token: Callable[[], str] = lambda: DEFAULT_TOKEN,
    ):
        """``make_token`` is called for each connection: tokens can be short-lived."""
        self._sim = sim
        self._server_url = server_url
        self._make_token = make_token
        self._connected: bool | None = None  # None before the first attempt
        self._last_attempt = -math.inf  # when it last connected or failed to
        self._last_motion = -math.inf
        self._sync_angle = True
        self._camera_on = False  # stays on over a reconnection
        self._ws: ClientConnection | None = None  # while connected
        # Not the token for the server: that must not reach other machines.
        self._lan = LanLink(MAC, DEFAULT_TOKEN, self._receive_from_app)
        self._call_over_lan = False  # whether the last call came from the app itself
        self._last_heard = -math.inf
        self._toasts = 0  # shown so far
        self._tasks: set[asyncio.Task] = set()
        self._effects = Effects(self._start)
        self._dance: int | None = None  # its number, kept when the dance has ended

    # -- connection -------------------------------------------------------- #
    async def run(self) -> None:
        """Stay connected, retrying every few seconds, until cancelled."""
        self._sim.agent_screen = False
        self._start(self._lan.run())
        self._start(self._stream_camera())
        try:
            while True:
                try:
                    await self._session()
                except (OSError, WebSocketException) as exc:
                    _log.warning("遠隔操作サーバーとの接続が切れています: %s", exc)
                    if self._connected is not False:  # not on every retry
                        self._connected = False
                        self._sim.traffic.add(
                            CHANNEL_REMOTE,
                            "サーバーとの接続が切れています",
                            response=str(exc),
                            ok=False,
                        )
                # Counted from the last attempt, not from the loss of the connection.
                wait = self._last_attempt + _RETRY_S - time.monotonic()
                await asyncio.sleep(max(wait, _RETRY_CHECK_S))
        finally:
            for task in self._tasks:
                task.cancel()
            self._sim.agent_screen = True

    async def _session(self) -> None:
        try:
            connection = await connect(
                websocket_url(self._server_url),
                additional_headers={"Authorization": self._make_token()},
                ping_interval=None,  # the server checks the connection, not the device
                max_size=None,
            )
        finally:
            self._last_attempt = time.monotonic()
        async with connection as ws:
            _log.info("遠隔操作サーバーに接続しました: %s", self._server_url)
            hello = '{"type":"hello", "msg":"Hello from StackChan!"}'
            await ws.send(hello)
            self._connected = True
            self._sim.traffic.add(
                CHANNEL_REMOTE, "サーバーに接続しました", response=hello
            )
            self._last_heard = time.monotonic()
            self._ws = ws
            try:
                await self._receive(ws)
            finally:
                self._ws = None

    async def _receive(self, ws: ClientConnection) -> None:
        while True:
            silence = time.monotonic() - self._last_heard
            try:
                data = await asyncio.wait_for(
                    ws.recv(), max(_HEARTBEAT_TIMEOUT_S - silence, 0.0)
                )
            except TimeoutError:
                if time.monotonic() - self._last_heard < _HEARTBEAT_TIMEOUT_S:
                    continue  # the app has been heard over the LAN
                self._last_heard = time.monotonic()
                _log.warning("サーバーから 10 秒間、何も届いていません")
                self._start(self._show_toast("Heartbeat Timeout"))
                continue
            if not 0 < len(data) <= _MAX_MESSAGE:
                continue
            self._last_heard = time.monotonic()
            if isinstance(data, str):
                continue
            reply = self._carry_out(data, over_lan=False)
            if reply is not None:
                await send_in_time(ws, reply, _SEND_TIMEOUT_S)

    async def _receive_from_app(self, kind: int, payload: bytes) -> None:
        """Handle a message of the direct connection like one from the server."""
        self._last_heard = time.monotonic()
        reply = self._carry_out(encode(kind, payload), over_lan=True)
        if isinstance(reply, bytes):  # the app takes no text
            await self._lan.send(reply[0], reply[HEADER_SIZE:])

    def _carry_out(self, data: bytes, over_lan: bool) -> bytes | str | None:
        if data[0] == DataType.REQUEST_CALL:
            self._call_over_lan = over_lan
        try:
            reply = self.handle(data)
        except Exception:  # a bad message must not end the connection
            _log.exception("遠隔操作の命令を処理できませんでした")
            self._log_message(data, None, over_lan, ok=False)
            return None
        self._log_message(data, reply, over_lan)
        return reply

    async def _send_to_server(self, message: bytes) -> bool:
        return self._ws is not None and await send_in_time(
            self._ws, message, _SEND_TIMEOUT_S
        )

    async def _stream_camera(self) -> None:
        """Send pictures while the camera is on, to the app itself if possible."""
        last = -math.inf
        while True:
            await asyncio.sleep(_TICK_S)
            period = _CAMERA_PERIOD_VIDEO_S if self._sim.video_shown else _CAMERA_PERIOD_S
            if not self._camera_on or time.monotonic() - last < period:
                continue
            last = time.monotonic()
            yaw, pitch = (angle / 10 for angle in read_head(*self._sim.head_pose()))
            jpeg = draw_picture(self._sim.t, yaw, pitch)
            if not await self._lan.send(DataType.JPEG, jpeg):
                await self._send_to_server(encode(DataType.JPEG, jpeg))

    def _log_message(
        self, data: bytes, reply: bytes | str | None, over_lan: bool, ok: bool = True
    ) -> None:
        kind = data[0]
        if kind == DataType.PING:
            return  # comes every few seconds
        name = DataType(kind).name if kind in DataType else "不明な種類"
        if isinstance(reply, bytes):
            reply = str(Body(reply[HEADER_SIZE:]))
        self._sim.traffic.add(
            CHANNEL_REMOTE,
            f"0x{kind:02x} {name}{' (LAN)' if over_lan else ''}",
            request=str(Body(data[HEADER_SIZE:])),
            response=reply or "",
            result="" if ok else "処理できませんでした",
            ok=ok,
        )

    def _start(self, coroutine: Coroutine) -> asyncio.Task:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # -- commands ---------------------------------------------------------- #
    def handle(self, message: bytes) -> bytes | str | None:
        """Carry out one binary message and return the reply, if it has one."""
        kind, payload = message[0], message[HEADER_SIZE:]
        if kind == DataType.PING:
            return encode(DataType.PONG)
        if kind == DataType.GET_DEVICE_NAME:
            name = self._sim.memory["device_name"]
            return encode(DataType.GET_DEVICE_NAME, name.encode())
        if kind == DataType.START_CAMERA:
            self._camera_on = True
            return "camera stream started"
        if kind == DataType.STOP_CAMERA:
            self._camera_on = False
            return "camera stream stopped"
        if kind in (DataType.VIDEO_MODE_ON, DataType.VIDEO_MODE_OFF):
            self._start(self._sim.show_video(kind == DataType.VIDEO_MODE_ON))
            return None
        if kind == DataType.END_CALL:
            self._close_call()
            return None
        if len(message) < HEADER_SIZE:
            return None
        if kind == DataType.SET_DEVICE_NAME:
            self._sim.memory.store(device_name=payload.decode(errors="replace"))
        elif kind == DataType.REQUEST_CALL:
            if self._sim.caller is None:
                self._sim.caller = payload.decode(errors="replace")
                self._sim.speech_text = ""
                self._start(self._sim.broadcast_state())
        elif kind == DataType.JPEG:
            if payload.startswith(_JPEG_START):
                self._start(self._sim.set_video_frame(payload))
        elif kind == DataType.APP_LAN_ADDRESS:
            if endpoint := parse_endpoint(payload):
                self._lan.set_endpoint(endpoint)
        elif kind in _JSON_COMMANDS:
            if kind == DataType.CONTROL_MOTION:  # counts even if it can't be read
                now = time.monotonic()
                self._sync_angle = now - self._last_motion > _ANGLE_SYNC_S
                self._last_motion = now
            try:
                content = _read_json(payload)
            except (ValueError, RecursionError):
                _log.warning("遠隔操作の JSON を読めませんでした (種類 0x%02x)", kind)
                return None
            _JSON_COMMANDS[kind](self, content)
        return None

    # -- the touch screen, calls and errors --------------------------------- #
    async def press(self, area: str) -> None:
        """Press one of ``contract.REMOTE_AREAS``; ignored if it is not on screen."""
        sim = self._sim
        ringing = sim.caller is not None and sim.call_accepted_at is None
        if area == contract.AREA_FACE:
            if self._dance is not None and sim.caller is None:
                self._effects.remove(self._dance)
                self._dance = None
        elif area == contract.AREA_ACCEPT and ringing:
            sim.call_accepted_at = sim.t
            sim.speech_text = ""
            await sim.broadcast_state()
            await self._answer(DataType.ACCEPT_CALL)
        elif area == contract.AREA_DECLINE and ringing:
            self._close_call()
            await self._answer(DataType.DECLINE_CALL)
        elif area == contract.AREA_END_CALL and sim.call_accepted_at is not None:
            self._close_call()
            await self._answer(DataType.END_CALL)

    def _close_call(self) -> None:
        if self._sim.caller is None:
            return
        self._sim.caller = self._sim.call_accepted_at = None
        self._sim.speech_text = ""
        self._start(self._sim.broadcast_state())

    async def _answer(self, kind: DataType) -> None:
        if self._call_over_lan:
            sent = await self._lan.send(kind, b"")
        else:
            sent = await self._send_to_server(encode(kind))
        if sent:
            self._sim.traffic.add(
                CHANNEL_REMOTE, f"0x{kind:02x} {kind.name}", response="本体から送信"
            )

    async def _show_toast(self, text: str) -> None:
        self._toasts += 1
        number = self._toasts
        self._sim.toast = text
        await self._sim.broadcast_state()
        await asyncio.sleep(_TOAST_S)
        if number == self._toasts:  # no newer one
            self._sim.toast = ""
            await self._sim.broadcast_state()

    def _features(self, content: Any) -> list[tuple[Feature, Any]]:
        if not isinstance(content, dict):
            return []
        avatar = self._sim.avatar
        return [
            (avatar.left_eye, content.get("leftEye")),
            (avatar.right_eye, content.get("rightEye")),
            (avatar.mouth, content.get("mouth")),
        ]

    def _control_avatar(self, content: Any) -> None:
        for feature, values in self._features(content):
            position = _ints(values, "x", "y")
            if len(position) == 2:
                feature.set(**position)
            feature.set(**_ints(values, "rotation", "weight", "size"))

    def _control_motion(self, content: Any) -> None:
        if not isinstance(content, dict):
            return
        for axis, name in (("yaw", "yawServo"), ("pitch", "pitchServo")):
            servo = _ints(content.get(name), "rotate", "angle", "speed")
            if "rotate" in servo or "angle" not in servo:
                continue
            spring = content[name].get("spring")
            if "speed" in servo:
                stiffness, damping = spring_for_speed(servo["speed"])
            else:
                spring = spring if isinstance(spring, dict) else {}
                stiffness = _spring_value(spring, "stiffness", DEFAULT_STIFFNESS)
                damping = _spring_value(spring, "damping", DEFAULT_DAMPING)
            self._move(**{axis: servo["angle"]}, spring=(stiffness, damping))

    def _move(
        self,
        yaw: int | None = None,
        pitch: int | None = None,
        *,
        spring: tuple[float, float],
    ) -> None:
        mode = self._sim.mode
        self._sim.move_head(yaw, pitch, spring, sync=self._sync_angle)
        if self._sim.mode != mode:
            self._start(self._sim.broadcast_state())

    # -- text messages ------------------------------------------------------ #
    def _text_message(self, content: Any) -> None:
        values = content if isinstance(content, dict) else {}
        name, text = (
            value if isinstance(value, str) else ""
            for value in (values.get("name"), values.get("content"))
        )
        # JSON can hold half a surrogate pair, which could not be sent on.
        bubble = f"{name} says: {text}".encode(errors="replace").decode()
        self._effects.add(self._show_bubble(bubble))
        self._effects.add(self._speak())
        if _HAPPY_WORDS & set(re.split(r"[ \t\n\v\f\r]+", text.lower())):
            self._effects.add(self._look_happy())

    async def _show_bubble(self, text: str) -> None:
        self._sim.speech_text = text
        await asyncio.sleep(_BUBBLE_S)
        self._sim.speech_text = ""

    async def _speak(self) -> None:
        """Move the mouth, and once the head."""
        avatar = self._sim.avatar
        until_nod = random.uniform(1.0, _SPEAKING_S)
        avatar.talkers += 1
        try:
            await asyncio.sleep(until_nod)
            self._nod()
            await asyncio.sleep(_SPEAKING_S - until_nod)
        finally:
            avatar.talkers -= 1

    async def _look_happy(self) -> None:
        previous = self._sim.expression
        self._sim.set_expression(contract.EXPRESSION_BY_INDEX.index("happy"))
        await asyncio.sleep(_HAPPY_S + _TICK_S)  # begins a frame after speaking
        self._sim.set_expression(previous)

    def _nod(self) -> None:
        """The small head movement that goes with speaking."""
        if self._sim.head_is_moving:
            return
        yaw, pitch = read_head(*self._sim.head_pose())
        if random.randint(0, 10) < 5:
            pitch += random.randint(-20, 50)
        else:
            yaw += random.randint(-40, 40)
            pitch += random.randint(-20, 20)
        self._move(yaw, pitch, spring=spring_for_speed(random.randint(100, 200)))

    # -- dances --------------------------------------------------------------- #
    def _start_dance(self, content: Any) -> None:
        if not isinstance(content, list) or not content:
            return
        if self._dance is not None:
            # As on the device, this ends another effect if the dance is over and
            # its number was given away: a bubble then stays on the screen.
            self._effects.remove(self._dance)
        self._dance = self._effects.add(self._play_dance(content))

    async def _play_dance(self, keyframes: list) -> None:
        for keyframe in keyframes:
            values = keyframe if isinstance(keyframe, dict) else {}
            self._show_keyframe(values)
            duration = _ints(values, "durationMs").get("durationMs", 0)
            await asyncio.sleep(max(duration, 0) / 1000)

    def _show_keyframe(self, keyframe: dict) -> None:
        """Apply a whole keyframe: unlike in other commands, missing values are 0."""
        names = ("x", "y", "rotation", "weight", "size")
        for feature, values in self._features(keyframe):
            feature.set(**(dict.fromkeys(names, 0) | _ints(values, *names)))
        for axis, name in (("yaw", "yawServo"), ("pitch", "pitchServo")):
            servo = _ints(keyframe.get(name), "angle", "speed")
            spring = spring_for_speed(servo.get("speed", 0))
            self._move(**{axis: servo.get("angle", 0)}, spring=spring)
        self._sim.set_leds(
            _color(keyframe.get("leftRgbColor")), _color(keyframe.get("rightRgbColor"))
        )


_JSON_COMMANDS = {
    DataType.CONTROL_AVATAR: RemoteClient._control_avatar,
    DataType.CONTROL_MOTION: RemoteClient._control_motion,
    DataType.TEXT_MESSAGE: RemoteClient._text_message,
    DataType.DANCE: RemoteClient._start_dance,
}
