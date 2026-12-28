"""Local stand-in for the official M5Stack StackChan server: remote control only.

The product and its phone app both connect to a server, which passes messages
between them. This relay follows the routing rules of the published server
(``server/internal/web_socket`` in ``m5stack/StackChan``, 0ba4c6b), so that an app or
a device can be developed on one computer, without a database or keys.

Differences from the official server:

* A client is identified by the query parameter ``mac`` (12 characters, by default
  :data:`DEFAULT_MAC`), not by an encrypted ``Authorization`` token, which is ignored.
  Anyone who can reach the relay can therefore drive the robot.
* A client that connects again takes the place of its old connection, which is closed.
  The official server leaves it open, and closes the new one when the old one ends.
* The device name is the last one set through the relay, not one from a database.
* The other HTTP interfaces of the server are not provided.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from fastapi import FastAPI, WebSocket

from .m5stack_mcp import is_local_origin
from .m5stack_remote import HEADER_SIZE, PATH, DataType, encode

_log = logging.getLogger("uvicorn.error")

PORT = 12800
DEFAULT_MAC = "0" * 12

_MAC_LENGTH = 12
_PING_PERIOD_S = 5.0
_EXPIRY_PERIOD_S = 15.0
_EXPIRE_AFTER_S = 15.0
_QUEUE_SIZE = 100  # messages waiting for a slow client; further ones are dropped

_ONLINE = encode(DataType.DEVICE_ONLINE, b"Your StackChan has been launched.")
_OFFLINE = encode(DataType.DEVICE_OFFLINE, b"Your StackChan is offline.")
_RECONNECTED = encode(DataType.TEXT_MESSAGE, b"The equipment has been reconnected.")
_IN_CALL = encode(DataType.IN_CALL, b"The other party is currently in a call")

# The official server reads a message into a buffer of this size, or of the size of a
# longer message (measured with its version of Go or a later one).
_BUFFER_SIZE = 512

Message = bytes | str


class _TooLong(Exception):
    """A header gives a length that makes the official server fail."""


class _Connection:
    """An open WebSocket with its own tasks, so a slow client delays no other."""

    def __init__(self, ws: WebSocket):
        self._ws = ws
        self._queue: asyncio.Queue[Message] = asyncio.Queue(_QUEUE_SIZE)
        self._closing = asyncio.Event()

    def send(self, message: Message) -> None:
        with contextlib.suppress(asyncio.QueueFull):
            self._queue.put_nowait(message)

    def close(self) -> None:
        """Make :meth:`run` end; closing itself can take long, so do not wait."""
        self._closing.set()

    async def run(self, on_message: Callable[[Message], None]) -> None:
        """Send and receive until either side closes or sending fails."""
        receiver = asyncio.create_task(self._receive(on_message))
        sender = asyncio.create_task(self._send_queued())
        tasks = {receiver, sender, asyncio.create_task(self._closing.wait())}
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            # Not gather(): that would replace a cancellation from outside by its own.
            await asyncio.wait(tasks)
        if not sender.cancelled():
            sender.exception()  # a failed send only means that the client has gone
        if receiver.cancelled() or (error := receiver.exception()) is None:
            return
        if isinstance(error, _TooLong):
            _log.warning(
                "メッセージの長さの値が大きすぎるため、公式サーバーと同じく切断します: %s",
                error,
            )
        else:
            _log.error("命令を中継できませんでした", exc_info=error)

    async def _receive(self, on_message: Callable[[Message], None]) -> None:
        while (event := await self._ws.receive())["type"] == "websocket.receive":
            data = event.get("bytes")
            on_message(event["text"] if data is None else data)

    async def _send_queued(self) -> None:
        while True:
            message = await self._queue.get()
            if isinstance(message, str):
                await self._ws.send_text(message)
            else:
                await self._ws.send_bytes(message)


@dataclass(eq=False)
class _Client:
    """A device or app; it outlives a short loss of its connection."""

    mac: str
    connection: _Connection | None = None
    last_time: float = field(default_factory=time.perf_counter)

    @property
    def expired(self) -> bool:
        return time.perf_counter() - self.last_time > _EXPIRE_AFTER_S

    def send(self, message: Message) -> None:
        if self.connection is not None:
            self.connection.send(message)


@dataclass(eq=False)
class _App(_Client):
    device_id: str = ""


def _remove(apps: list[_App], app: _App) -> bool:
    """Take ``app`` off the list; return whether it was there."""
    was_there = app in apps
    apps[:] = [other for other in apps if other is not app]
    return was_there


@dataclass(eq=False)
class _Device(_Client):
    # The apps that get its pictures and its sound. As on the official server, one can be
    # there twice, and then gets everything twice.
    camera: list[_App] = field(default_factory=list)
    audio: list[_App] = field(default_factory=list)
    caller: _App | None = None
    photo_app: _App | None = None
    phone_screen: bool = False

    def drop_streams(self, app: _App) -> None:
        """Stop streaming to ``app``; tell the device what nobody receives."""
        for apps, stop in (
            (self.camera, DataType.STOP_CAMERA),
            (self.audio, DataType.STOP_AUDIO),
        ):
            _remove(apps, app)
            if not apps:
                self.send(encode(stop))


class Relay:
    """Connected devices and apps, and the rules for passing messages on."""

    def __init__(self) -> None:
        self._devices: dict[str, _Device] = {}
        self._apps: list[_App] = []
        self._names: dict[str, str] = {}

    # -- connections -------------------------------------------------------- #
    async def serve_device(self, ws: WebSocket, mac: str) -> None:
        await ws.accept()  # first: meanwhile, silent clients may be dropped
        device = self._devices.setdefault(mac, _Device(mac))
        _log.info("本体が接続しました: %s", mac)

        def on_open() -> None:
            if device.caller is not None:
                device.send(_RECONNECTED)
            if device.camera:
                device.send(encode(DataType.START_CAMERA))
            if device.audio:
                device.send(encode(DataType.START_AUDIO))
            self._to_apps(mac, _ONLINE)

        await self._serve(
            ws, device, on_open, lambda message: self.from_device(device, message)
        )
        _log.info("本体が切断しました: %s", mac)

    async def serve_app(self, ws: WebSocket, mac: str, device_id: str) -> None:
        await ws.accept()
        for app in self._apps_of(mac):
            if app.device_id == device_id:
                break
        else:
            app = _App(mac, device_id=device_id)
            self._apps.append(app)
        _log.info("アプリが接続しました: %s (%s)", mac, device_id)

        def on_open() -> None:
            device = self._devices.get(mac)
            online = device is not None and device.connection is not None
            app.send(_ONLINE if online else _OFFLINE)

        await self._serve(ws, app, on_open, lambda message: self.from_app(app, message))
        _log.info("アプリが切断しました: %s (%s)", mac, device_id)

    @staticmethod
    async def _serve(
        ws: WebSocket,
        client: _Client,
        on_open: Callable[[], None],
        on_message: Callable[[Message], None],
    ) -> None:
        connection, previous = _Connection(ws), client.connection
        if previous is not None:
            _log.warning("同じ番号の新しい接続に切り替えます: %s", client.mac)
            previous.close()
        client.connection = connection
        client.last_time = time.perf_counter()
        on_open()

        def receive(message: Message) -> None:
            client.last_time = time.perf_counter()
            on_message(message)

        try:
            await connection.run(receive)
        finally:
            if client.connection is connection:
                client.connection = None
        with contextlib.suppress(Exception):  # it may be closed already
            await ws.close()

    async def run_timers(self) -> None:
        """Send heartbeats and drop silent clients, until cancelled."""
        next_expiry = time.perf_counter() + _EXPIRY_PERIOD_S
        while True:
            await asyncio.sleep(_PING_PERIOD_S)
            for client in [*self._devices.values(), *self._apps]:
                client.send(encode(DataType.PING))
            if time.perf_counter() >= next_expiry:
                next_expiry = time.perf_counter() + _EXPIRY_PERIOD_S
                self.drop_expired()

    def drop_expired(self) -> None:
        dropped: list[_Client] = []
        for app in [app for app in self._apps if app.expired]:
            self._apps.remove(app)
            dropped.append(app)
            for device in self._devices.values():
                if device.caller is app:
                    device.caller = None
                for apps, stop in (
                    (device.camera, DataType.STOP_CAMERA),
                    (device.audio, DataType.STOP_AUDIO),
                ):
                    if _remove(apps, app) and not apps:
                        device.send(encode(stop))
        for device in [d for d in self._devices.values() if d.expired]:
            del self._devices[device.mac]
            dropped.append(device)
            self._to_apps(device.mac, _OFFLINE)
        for client in dropped:
            if client.connection is not None:
                client.connection.close()
                client.connection = None

    # -- routing ------------------------------------------------------------- #
    def _apps_of(self, mac: str) -> list[_App]:
        return [app for app in self._apps if app.mac == mac]

    def _to_apps(self, mac: str, message: Message) -> None:
        for app in self._apps_of(mac):
            app.send(message)

    def _send_name(self, client: _Client) -> None:
        name = self._names.get(client.mac)
        if name:
            client.send(encode(DataType.GET_DEVICE_NAME, name.encode()))

    def from_device(self, device: _Device, message: Message) -> None:
        """Pass on what the device sent."""
        if isinstance(message, str):
            self._to_apps(device.mac, message)
            return
        if not _is_complete(message):
            return
        kind, caller = message[0], device.caller
        if kind in _NOT_FROM_DEVICE:
            return
        if kind == DataType.DECLINE_CALL:
            if caller is not None:
                caller.send(message)
                device.caller = None
        elif kind == DataType.ACCEPT_CALL:
            if caller is not None:
                self._accept_call(device, caller, message)
        elif kind == DataType.END_CALL:
            # Like the official server, this keeps the caller, so that until it
            # hangs up too, or leaves, other apps are told that the line is busy.
            if caller is not None:
                caller.send(message)
                device.drop_streams(caller)
        elif kind == DataType.GET_DEVICE_NAME:
            self._send_name(device)
        elif kind == DataType.OPUS:
            self._stream(device, device.audio, message, DataType.STOP_AUDIO)
        elif kind == DataType.JPEG:
            self._stream(device, device.camera, message, DataType.STOP_CAMERA)
        elif kind == DataType.AIMED_PHOTO:
            if device.photo_app is not None:
                device.photo_app.send(message)
        else:
            self._to_apps(device.mac, message)

    @staticmethod
    def _accept_call(device: _Device, caller: _App, message: bytes) -> None:
        device.camera.append(caller)
        if len(device.camera) == 1:
            device.send(encode(DataType.START_CAMERA))
        if caller not in device.audio:
            device.audio.append(caller)
            if len(device.audio) == 1:
                device.send(encode(DataType.START_AUDIO))
        caller.send(message)

    @staticmethod
    def _stream(
        device: _Device, apps: list[_App], message: bytes, stop: DataType
    ) -> None:
        for app in apps:
            app.send(message)
        if all(app.connection is None for app in apps):
            device.send(encode(stop))

    def from_app(self, app: _App, message: Message) -> None:
        """Pass on what an app sent."""
        own_device = self._devices.get(app.mac)
        if isinstance(message, str):
            if own_device is not None:
                own_device.send(message)
            return
        if not _is_complete(message):
            return
        kind, payload = message[0], message[HEADER_SIZE:]
        if kind == DataType.PONG:
            return
        if kind == DataType.GET_DEVICE_NAME:
            self._send_name(app)
        elif kind == DataType.SET_DEVICE_NAME:
            self._names[app.mac] = payload.decode(errors="replace")
            if own_device is not None:
                own_device.send(message)
            self._to_apps(app.mac, message)
        elif kind == DataType.END_CALL:
            self._hang_up(app, message)
        elif kind in _ADDRESSED:
            if len(payload) >= _MAC_LENGTH:
                mac = payload[:_MAC_LENGTH].decode(errors="replace")
                self._addressed(app, mac, encode(kind, payload[_MAC_LENGTH:]))
        elif kind in _STREAM_SWITCHES:
            device = self._devices.get(payload.decode(errors="replace"))
            if device is not None:
                self._switch_stream(app, device, message)
        elif own_device is not None:
            if kind == DataType.AIMED_PHOTO:
                own_device.photo_app = app
            own_device.send(message)

    def _addressed(self, app: _App, mac: str, message: bytes) -> None:
        """Deliver ``message``, whose target ``mac`` has been taken off."""
        kind, device = message[0], self._devices.get(mac)
        if kind == DataType.TEXT_MESSAGE:
            self._to_apps(mac, message)
        if device is None:
            return
        if kind == DataType.REQUEST_CALL:
            if device.caller not in (None, app):
                app.send(_IN_CALL)
                return
            device.caller = app
        if kind != DataType.JPEG or device.phone_screen:
            device.send(message)

    def _hang_up(self, app: _App, message: bytes) -> None:
        for device in self._devices.values():
            if device.caller is app:
                device.caller = None
                device.send(message)
                device.drop_streams(app)
                return

    @staticmethod
    def _switch_stream(app: _App, device: _Device, message: bytes) -> None:
        kind = message[0]
        if kind in (DataType.VIDEO_MODE_ON, DataType.VIDEO_MODE_OFF):
            on = kind == DataType.VIDEO_MODE_ON
            if device.phone_screen != on:
                device.phone_screen = on
                device.send(message)
            return
        camera = kind in (DataType.START_CAMERA, DataType.STOP_CAMERA)
        apps = device.camera if camera else device.audio
        if kind in (DataType.START_CAMERA, DataType.START_AUDIO):
            is_new = app not in apps
            if is_new or not camera:
                apps.append(app)
            if is_new:
                device.send(message)
        elif _remove(apps, app) and not apps:
            device.send(message)


#: From the device: answers to a heartbeat, and commands only an app may give.
_NOT_FROM_DEVICE = {
    DataType.PONG,
    DataType.CONTROL_AVATAR,
    DataType.CONTROL_MOTION,
    DataType.START_CAMERA,
    DataType.STOP_CAMERA,
}
#: From an app: the payload starts with the MAC of the target device ...
_ADDRESSED = {
    DataType.OPUS,
    DataType.JPEG,
    DataType.CONTROL_AVATAR,
    DataType.CONTROL_MOTION,
    DataType.TEXT_MESSAGE,
    DataType.REQUEST_CALL,
}
#: ... or is nothing but that MAC.
_STREAM_SWITCHES = {
    DataType.START_CAMERA,
    DataType.STOP_CAMERA,
    DataType.VIDEO_MODE_ON,
    DataType.VIDEO_MODE_OFF,
    DataType.START_AUDIO,
    DataType.STOP_AUDIO,
}


def _is_complete(message: bytes) -> bool:
    """Whether the header is there and gives the right length.

    Raises :class:`_TooLong` where the official server reads past the end of its buffer.
    """
    if len(message) < HEADER_SIZE:
        return False
    size = int.from_bytes(message[1:HEADER_SIZE], "big")
    if HEADER_SIZE + size > max(_BUFFER_SIZE, len(message)):
        raise _TooLong(f"{size} (実際は {len(message) - HEADER_SIZE})")
    return size == len(message) - HEADER_SIZE


def create_app() -> FastAPI:
    """Build the relay's app."""
    relay = Relay()

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        timers = asyncio.create_task(relay.run_timers())
        try:
            yield
        finally:
            timers.cancel()

    app = FastAPI(title="Stack-chan remote control relay", lifespan=lifespan)

    @app.websocket(PATH)
    async def endpoint(
        ws: WebSocket, deviceType: str = "", deviceId: str = "", mac: str = DEFAULT_MAC
    ) -> None:
        origin = ws.headers.get("origin")
        if origin is not None and not is_local_origin(origin):
            await ws.close()  # keeps other web sites from driving the robot
        elif len(mac) != _MAC_LENGTH:
            await ws.close()
        elif deviceType == "StackChan":
            await relay.serve_device(ws, mac)
        elif deviceType == "App" and deviceId:
            await relay.serve_app(ws, mac, deviceId)
        else:
            await ws.close()

    return app
