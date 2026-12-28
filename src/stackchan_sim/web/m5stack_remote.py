"""Remote control of the official M5Stack StackChan (K151): the device side.

The product is a WebSocket *client*: while its AVATAR app is open it connects to a
server, which forwards commands from the phone app. :class:`RemoteClient` makes the
simulator connect the same way, so that a server can be tested without the robot.
Written for this project from the behaviour of ``m5stack/StackChan`` (0ba4c6b,
``firmware/main/hal/hal_ws_avatar.cpp``, ``apps/app_avatar`` and
``stackchan/json``).

A binary message is ``[type: 1 byte][payload length: 4 bytes, big endian][payload]``;
like the device, the client takes everything after the header as the payload.

The camera sends a file or a test picture (:mod:`.m5stack_camera`). Not simulated: audio,
including that of calls.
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

from ..m5stack_motion import read_head, spring_for_speed
from . import contract
from .m5stack_camera import can_show
from .m5stack_control import Control, ints, parse_color, read_json
from .m5stack_lan import LanLink, parse_endpoint, send_in_time
from .m5stack_pictures import MAC
from .proxy import proxy_for
from .simloop import SimLoop
from .traffic import CHANNEL_REMOTE, Body, public_text, public_url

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
_MAX_QUEUED = 16  # messages waiting for the next tick; the device drops more
_MAX_QUEUED_BYTES = 256 * 1024
_CAMERA_PERIOD_S = 0.35
_CAMERA_PERIOD_VIDEO_S = 0.7  # while showing received pictures
_BUBBLE_S = 6.0
_TOAST_S = 12.0
_SPEAKING_S = 2.0
_HAPPY_S = 2.0
_HAPPY_WORDS = {"hello", "hi", "love"}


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
        self._camera_on = False  # stays on over a reconnection
        self._ws: ClientConnection | None = None  # while connected
        # Not the token for the server: that must not reach other machines.
        self._lan = LanLink(MAC, DEFAULT_TOKEN, self._receive_from_app)
        self._call_over_lan = False  # whether the last call came from the app itself
        # And for those over the LAN, during which connection (else None).
        self._queue: list[tuple[bytes | str, int | None]] = []
        self._last_heard = -math.inf  # when a message was last carried out
        self._last_picture = -math.inf
        self._toasts = 0  # shown so far
        self._tasks: set[asyncio.Task] = set()
        self._effects = Effects(self._start)
        self._control = Control(sim, lambda: self._start(sim.broadcast_state()))
        self._dance: int | None = None  # its number, kept when the dance has ended

    # -- connection -------------------------------------------------------- #
    async def run(self) -> None:
        """Stay connected, retrying every few seconds, until cancelled."""
        self._sim.agent_screen = False
        self._start(self._lan.run())
        self._start(self._work())
        try:
            while True:
                try:
                    await self._session()
                except (OSError, ValueError, WebSocketException) as exc:  # ValueError: address
                    reason = public_text(str(exc), websocket_url(self._server_url))
                    _log.warning("遠隔操作サーバーとの接続が切れています: %s", reason)
                    if self._connected is not False:  # not on every retry
                        self._connected = False
                        self._sim.traffic.add(
                            CHANNEL_REMOTE,
                            "サーバーとの接続が切れています",
                            response=reason,
                            ok=False,
                        )
                # Counted from the last attempt, not from the loss of the connection.
                wait = self._last_attempt + _RETRY_S - time.perf_counter()
                await asyncio.sleep(max(wait, _RETRY_CHECK_S))
        finally:
            for task in self._tasks:
                task.cancel()
            self._sim.agent_screen = True

    async def _session(self) -> None:
        try:
            url = websocket_url(self._server_url)
            connection = await connect(
                url,
                additional_headers={"Authorization": self._make_token()},
                ping_interval=None,  # the server checks the connection, not the device
                max_size=None,
                proxy=proxy_for(url),
            )
        finally:
            self._last_attempt = time.perf_counter()
        async with connection as ws:
            _log.info("遠隔操作サーバーに接続しました: %s", public_url(self._server_url))
            hello = '{"type":"hello", "msg":"Hello from StackChan!"}'
            await ws.send(hello)
            self._connected = True
            self._sim.traffic.add(
                CHANNEL_REMOTE, "サーバーに接続しました", response=hello
            )
            self._last_heard = time.perf_counter()
            self._ws = ws
            try:
                await self._receive(ws)
            finally:
                self._ws = None

    async def _receive(self, ws: ClientConnection) -> None:
        while True:
            data = await ws.recv()
            if 0 < len(data) <= _MAX_MESSAGE:
                self._put(data, over_lan=False)

    async def _receive_from_app(self, kind: int, payload: bytes) -> None:
        self._put(encode(kind, payload), over_lan=True)

    def _put(self, data: bytes | str, over_lan: bool) -> None:
        """Keep a message for the next tick, whichever way it came."""
        queued = sum(len(waiting) for waiting, _ in self._queue)
        if len(self._queue) < _MAX_QUEUED and queued + len(data) <= _MAX_QUEUED_BYTES:
            self._queue.append((data, self._lan.generation if over_lan else None))
        else:
            _log.warning("遠隔操作の命令がたまりすぎたため、1つ捨てました")

    async def _work(self) -> None:
        """Carry out the messages, look for silence and send pictures, one by one."""
        while True:
            await asyncio.sleep(_TICK_S)
            messages, self._queue = self._queue, []
            for data, generation in messages:
                over_lan = generation is not None
                if over_lan and generation != self._lan.generation:
                    continue  # like the device, once that connection is lost
                self._last_heard = time.perf_counter()
                if isinstance(data, bytes):
                    await self._reply(self._carry_out(data, over_lan), over_lan)
            silence = time.perf_counter() - self._last_heard
            if self._ws is not None and silence > _HEARTBEAT_TIMEOUT_S:
                self._last_heard = time.perf_counter()
                _log.warning("サーバーから 10 秒間、何も届いていません")
                self._start(self._show_toast("Heartbeat Timeout"))
            await self._send_picture()

    async def _reply(self, reply: bytes | str | None, over_lan: bool) -> None:
        if reply is None:
            return
        if not over_lan:
            await self._send_to_server(reply)
        elif isinstance(reply, bytes):  # the app takes no text
            await self._lan.send(reply[0], reply[HEADER_SIZE:])

    def _carry_out(self, data: bytes, over_lan: bool) -> bytes | str | None:
        if data[0] == DataType.REQUEST_CALL and len(data) >= HEADER_SIZE:
            self._call_over_lan = over_lan
        try:
            reply = self.handle(data)
        except Exception:  # a bad message must not end the connection
            _log.exception("遠隔操作の命令を処理できませんでした")
            self._log_message(data, None, over_lan, ok=False)
            return None
        self._log_message(data, reply, over_lan)
        return reply

    async def _send_to_server(self, message: bytes | str) -> bool:
        return self._ws is not None and await send_in_time(
            self._ws, message, _SEND_TIMEOUT_S
        )

    async def _send_picture(self) -> None:
        """Send a picture if one is due, to the app itself if possible."""
        period = _CAMERA_PERIOD_VIDEO_S if self._sim.video_shown else _CAMERA_PERIOD_S
        if not self._camera_on or time.perf_counter() - self._last_picture < period:
            return
        yaw, pitch = (angle / 10 for angle in read_head(*self._sim.head_pose()))
        jpeg = self._sim.camera.take(self._sim.t, yaw, pitch)
        if not await self._lan.send(DataType.JPEG, jpeg):
            await self._send_to_server(encode(DataType.JPEG, jpeg))
        self._last_picture = time.perf_counter()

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
            name = payload.partition(b"\0")[0]  # stored as a C string
            self._sim.memory.store(device_name=name.decode(errors="replace"))
        elif kind == DataType.REQUEST_CALL:
            if self._sim.caller is None:
                self._sim.caller = payload.decode(errors="replace")
                self._sim.speech_text = ""
                self._start(self._sim.broadcast_state())
        elif kind == DataType.JPEG:
            if can_show(payload):
                self._start(self._sim.set_video_frame(payload))
        elif kind == DataType.APP_LAN_ADDRESS:
            if endpoint := parse_endpoint(payload):
                self._lan.set_endpoint(endpoint)
        elif kind in _JSON_COMMANDS:
            if kind == DataType.CONTROL_MOTION:  # counts even if it can't be read
                self._control.motion_arrived()
            try:
                content = read_json(payload)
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
        elif area == contract.AREA_TOAST:
            await self._close_toast()
        elif area == contract.AREA_ACCEPT and ringing:
            sim.call_accepted_at = sim.t
            sim.speech_text = ""
            await sim.broadcast_state()
            await self._answer(DataType.ACCEPT_CALL)
        elif area == contract.AREA_DECLINE and ringing:
            self._close_call()
            await self._answer(DataType.DECLINE_CALL)
        elif area == contract.AREA_END_CALL and sim.call_accepted_at is not None:
            self._close_call(clear=False)
            await self._answer(DataType.END_CALL)

    def _close_call(self, clear: bool = True) -> None:
        """End the call. The device leaves the bubble if its own button ended it."""
        if self._sim.caller is None:
            return
        self._sim.caller = self._sim.call_accepted_at = None
        if clear:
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
            await self._close_toast()

    async def _close_toast(self) -> None:
        self._sim.toast = ""
        await self._sim.broadcast_state()

    # -- text messages ------------------------------------------------------ #
    def _text_message(self, content: Any) -> None:
        values = content if isinstance(content, dict) else {}
        name, text = (
            value if isinstance(value, str) else ""
            for value in (values.get("name"), values.get("content"))
        )
        self._effects.add(self._show_bubble(f"{name} says: {text}"))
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
        self._control.turn(yaw, pitch, spring=spring_for_speed(random.randint(100, 200)))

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
            duration = ints(values, "durationMs").get("durationMs", 0)
            await asyncio.sleep(max(duration, 0) / 1000)

    def _show_keyframe(self, keyframe: dict) -> None:
        """Apply a whole keyframe: unlike in other commands, missing values are 0."""
        names = ("x", "y", "rotation", "weight", "size")
        for feature, values in self._control.features(keyframe):
            feature.set(**(dict.fromkeys(names, 0) | ints(values, *names)))
        for axis, name in (("yaw", "yawServo"), ("pitch", "pitchServo")):
            servo = ints(keyframe.get(name), "angle", "speed")
            spring = spring_for_speed(servo.get("speed", 0))
            self._control.turn(**{axis: servo.get("angle", 0)}, spring=spring)
        self._sim.set_leds(
            parse_color(keyframe.get("leftRgbColor")), parse_color(keyframe.get("rightRgbColor"))
        )


_JSON_COMMANDS = {
    DataType.CONTROL_AVATAR: lambda client, content: client._control.move_face(content),
    DataType.CONTROL_MOTION: lambda client, content: client._control.move_head(content),
    DataType.TEXT_MESSAGE: RemoteClient._text_message,
    DataType.DANCE: RemoteClient._start_dance,
}
