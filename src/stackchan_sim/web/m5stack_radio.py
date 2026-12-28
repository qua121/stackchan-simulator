"""The official M5Stack StackChan's apps for wireless control: ESPNOW.REMOTE and DANCE.

The setup app, in ``m5stack_setup.py``, uses the same Bluetooth peripheral.

Written for this project from the behaviour of ``m5stack/StackChan`` (0ba4c6b,
``firmware/main/apps/app_espnow_ctrl``, ``app_dance``, ``hal/hal_espnow.cpp``,
``hal/hal_ble.cpp`` and ``hal/utils/bleprph``). A computer has no such radio for a
program to use, so WebSockets stand in for it; ``contract.py`` describes them. What they
carry are the bytes that the robot gets from its radio.

Not simulated: the screens on which the user chooses the role, channel and id (options
of the app here), pairing, and signal strength.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import logging
import uuid
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from ..m5stack_motion import read_head, spring_for_speed
from . import contract
from .m5stack_control import Control, read_json
from .m5stack_pictures import MAC
from .simloop import SimLoop
from .traffic import CHANNEL_RADIO, Body

_log = logging.getLogger("uvicorn.error")

CHANNELS = range(1, 14)
RECEIVER_IDS = range(1, 255)
TARGET_IDS = range(255)  # 0 is everybody

_PACKET_SIZE = 8
_SEND_PERIOD_S = 0.05
_SENT_SPEED = 800

# Attribute protocol errors of the Bluetooth specification.
_OK = 0x00
_WRITE_NOT_PERMITTED = 0x03
_ATTRIBUTE_NOT_FOUND = 0x0A
_INVALID_VALUE_LENGTH = 0x0D

_MAX_VALUE = 512  # longest attribute value
_MIN_PART = 20  # bytes of a notification if no longer write has come
_BATTERY_LEVEL = 96  # what the product reports, whatever its battery
_DEVICE_NAME = "StackChan"
_MAKER = b"\xe5\x02"


class RadioApp:
    """One of the product's apps; it is open for as long as :meth:`run` runs."""

    #: Whether the face blinks and breathes.
    face_alive = False

    def __init__(self, sim: SimLoop):
        self._sim = sim
        self._tasks: set[asyncio.Task] = set()
        self._control = Control(sim, self._mode_changed)

    async def run(self) -> None:
        self._sim.agent_screen = False
        self._sim.face_alive = self.face_alive
        try:
            await self._work()
        finally:
            self._sim.agent_screen = True
            self._sim.face_alive = False

    async def _work(self) -> None:
        await asyncio.Event().wait()

    def _mode_changed(self) -> None:
        task = asyncio.create_task(self._sim.broadcast_state())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


class EspNowApp(RadioApp):
    """ESPNOW.REMOTE: follows a remote control, or is one with its head as the stick.

    A packet is ``[id][yaw: int16][pitch: int16][speed: int16][laser]``, little endian,
    with angles in 0.1 degrees.
    """

    face_alive = True

    def __init__(
        self,
        sim: SimLoop,
        role: str = contract.ESPNOW_RECEIVER,
        channel: int = 1,
        robot_id: int = 1,
    ):
        """``robot_id`` is the robot's own, or for a sender that of its target."""
        super().__init__(sim)
        if role not in contract.ESPNOW_ROLES:
            raise ValueError(f"unknown role: {role!r}")
        if channel not in CHANNELS:
            raise ValueError("チャンネルは 1〜13 です")
        self._is_receiver = role == contract.ESPNOW_RECEIVER
        if robot_id not in (RECEIVER_IDS if self._is_receiver else TARGET_IDS):
            raise ValueError("番号は、受信側では 1〜254、送信側では 0〜254 です")
        self._channel = channel
        self._id = robot_id
        self._stations: dict[WebSocket, int] = {}  # and their channels
        self._control.sync_angle = False  # keeps the momentum between commands

    async def _work(self) -> None:
        if self._is_receiver:
            await super()._work()
        next_send = last_t = self._sim.t
        while True:
            await asyncio.sleep(0.005)
            if self._sim.t < last_t:
                next_send = self._sim.t  # the simulation was started again
            last_t = self._sim.t
            if self._sim.t >= next_send:
                next_send = max(next_send + _SEND_PERIOD_S, self._sim.t)
                await self._broadcast(self._pose(), self._channel)

    def _pose(self) -> bytes:
        angles = read_head(*self._sim.head_pose())
        numbers = b"".join(
            int(value).to_bytes(2, "little", signed=True)
            for value in (*angles, _SENT_SPEED)
        )
        return bytes([self._id]) + numbers + b"\0"

    async def serve(self, ws: WebSocket, channel: int) -> None:
        """Let another station on ``channel`` hear and send packets."""
        await ws.accept()
        self._stations[ws] = channel
        try:
            while True:
                message = await ws.receive()
                if message["type"] == "websocket.disconnect":
                    break
                if packet := message.get("bytes"):
                    await self._broadcast(packet, channel, sender=ws)
                    if channel == self._channel and self._is_receiver:
                        await self._receive(packet)
        finally:
            del self._stations[ws]

    async def _broadcast(
        self, packet: bytes, channel: int, sender: WebSocket | None = None
    ) -> None:
        for ws, tuned in list(self._stations.items()):
            if tuned == channel and ws is not sender:
                try:
                    await ws.send_bytes(packet)
                except (RuntimeError, WebSocketDisconnect):
                    pass  # it is leaving

    async def _receive(self, packet: bytes) -> None:
        result = self._obey(packet)
        self._sim.traffic.add(
            CHANNEL_RADIO, "ESP-NOW", request=packet.hex(" "), result=result, ok=not result
        )

    def _obey(self, packet: bytes) -> str:
        """Carry out the packet; returns why it was ignored, if so."""
        if len(packet) < _PACKET_SIZE:
            return "8 バイトより短いので無視しました"
        if packet[0] not in (0, self._id):
            return f"{packet[0]} 番に宛てたものなので無視しました"
        yaw, pitch, speed = (
            int.from_bytes(packet[i : i + 2], "little", signed=True) for i in (1, 3, 5)
        )
        self._control.turn(yaw, pitch, spring=spring_for_speed(speed))
        laser = packet[7] != 0
        if laser != self._sim.laser:
            self._sim.laser = laser
            self._mode_changed()
        return ""


class Fragments:
    """Joins the parts of a message that is too long for one write."""

    _MAGIC = b"\xaa\x55\xc3\x01"
    _HEADER = 10
    _MAX_TOTAL = 2048

    @classmethod
    def split(cls, data: bytes, longest: int) -> list[bytes]:
        """The parts of ``data``, each of at most ``longest`` bytes; itself if short."""
        if len(data) <= longest:
            return [data]
        size = longest - cls._HEADER
        parts = [data[i : i + size] for i in range(0, len(data), size)]
        return [
            cls._MAGIC
            + b"".join(n.to_bytes(2, "big") for n in (index, len(parts), len(data)))
            + part
            for index, part in enumerate(parts)
        ]

    def __init__(self) -> None:
        self._forget()

    def _forget(self) -> None:
        self._data = b""
        self._next = 0  # the part to come; 0 while there is no message
        self._shape = (0, 0)  # number of parts, bytes of the message

    def add(self, data: bytes) -> bytes | None:
        """The whole message if this completes one. Data without a header is one."""
        if len(data) <= self._HEADER or not data.startswith(self._MAGIC):
            self._forget()
            return data
        index, count, total = (
            int.from_bytes(data[i : i + 2], "big") for i in (4, 6, 8)
        )
        if not count or not 0 < total <= self._MAX_TOTAL:
            self._forget()
            return None
        if index == 0:  # also when it is sent again
            self._forget()
            self._shape = (count, total)
        elif self._next == 0:
            return None
        elif index != self._next or (count, total) != self._shape:
            self._forget()
            return None
        self._data += data[self._HEADER :]
        self._next += 1
        complete = self._next == count
        if len(self._data) == total and complete:
            message = self._data
            self._forget()
            return message
        if complete or len(self._data) >= total:
            self._forget()
        return None


def _characteristic(number: int) -> str:
    return f"e2e5e5e{number}-1234-5678-1234-56789abcdef0"


SERVICE = _characteristic(0)
SETUP_SERVICE = "e2e5e5ff-1234-5678-1234-56789abcdef0"
MOTION, AVATAR, CONFIG, RGB = (_characteristic(number) for number in range(1, 5))
BATTERY = "00002a19-0000-1000-8000-00805f9b34fb"
_NAMES = {MOTION: "Motion", AVATAR: "Avatar", CONFIG: "Config", RGB: "RGB", BATTERY: "Battery"}


class BleApp(RadioApp):
    """An app that is a Bluetooth peripheral; :meth:`_obey` gets what is written."""

    #: The service that is advertised.
    service = SERVICE

    def __init__(self, sim: SimLoop):
        super().__init__(sim)
        self._values = dict.fromkeys((MOTION, AVATAR, CONFIG, RGB), b"{}")
        self._fragments = {name: Fragments() for name in self._values}
        self._central: WebSocket | None = None
        self._subscribed: set[str] = set()
        self._is_on = True
        # Notifications are as long as the longest write so far, whoever wrote it.
        self._longest = _MIN_PART

    @property
    def is_connected(self) -> bool:
        return self._central is not None

    async def serve(self, ws: WebSocket) -> None:
        """Be connected to a central, unless there is one already."""
        if self.is_connected or not self._is_on:  # it does not advertise then
            await ws.close(code=1013)
            return
        self._central = ws
        try:
            await ws.accept()
            await ws.send_json(
                contract.ble_advertisement(
                    _DEVICE_NAME, [self.service], _MAKER + bytes.fromhex(MAC.replace(":", ""))
                )
            )
            while True:
                await ws.send_json(self._answer(await ws.receive_json()))
        except (KeyError, ValueError, RecursionError):  # binary, or not JSON
            await ws.close(code=1003)
        except (WebSocketDisconnect, RuntimeError):  # RuntimeError: closed from here
            pass
        finally:
            self._central = None
            self._subscribed.clear()

    async def _switch_off(self) -> None:
        """End the connection, and take no other."""
        self._is_on = False
        if self._central is not None:
            with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                await self._central.close(code=1012)

    async def _notify(self, name: str, data: bytes) -> None:
        """Change the value and tell the central, if it asked for that."""
        for part in Fragments.split(data, self._longest):
            self._values[name] = part
            if self._central is not None and name in self._subscribed:
                with contextlib.suppress(RuntimeError, WebSocketDisconnect):  # leaving
                    await self._central.send_json(contract.ble_notification(name, part))
        self._sim.traffic.add(
            CHANNEL_RADIO, f"BLE {_NAMES[name]} の通知", response=str(Body(data))
        )

    def _answer(self, request: Any) -> dict:
        request = request if isinstance(request, dict) else {}
        op, name = request.get("op"), request.get("characteristic")
        try:
            name = str(uuid.UUID(name))
        except (AttributeError, TypeError, ValueError):
            name = str(name)
        value = None
        if op == contract.BLE_READ:
            status, value = self._read(name)
        elif op == contract.BLE_WRITE:
            try:
                data = base64.b64decode(request.get("value"), validate=True)
            except (TypeError, binascii.Error, ValueError):
                return contract.ble_error("value は base64 の文字列にしてください")
            status = self._write(name, data)
            self._sim.traffic.add(
                CHANNEL_RADIO,
                f"BLE {_NAMES.get(name, name)}",
                # Settings hold the Wi-Fi password.
                request=f"{len(data)} バイト" if name == CONFIG else str(Body(data)),
                result="" if status == _OK else f"エラー 0x{status:02x}",
                ok=status == _OK,
            )
        elif op in (contract.BLE_SUBSCRIBE, contract.BLE_UNSUBSCRIBE):
            status = _OK if name in _NAMES else _ATTRIBUTE_NOT_FOUND
            if op == contract.BLE_UNSUBSCRIBE:
                self._subscribed.discard(name)
            elif status == _OK:
                self._subscribed.add(name)
        else:
            names = "、".join(contract.BLE_OPS)
            return contract.ble_error(f"op は {names} のどれかにしてください")
        return contract.ble_answer(op, name, status, value)

    def _read(self, name: str) -> tuple[int, bytes | None]:
        if name == BATTERY:
            return _OK, bytes([_BATTERY_LEVEL])
        if name not in self._values:
            return _ATTRIBUTE_NOT_FOUND, None
        return _OK, self._values[name]

    def _write(self, name: str, data: bytes) -> int:
        if name == BATTERY:
            return _WRITE_NOT_PERMITTED
        if name not in self._values:
            return _ATTRIBUTE_NOT_FOUND
        if len(data) > _MAX_VALUE:
            return _INVALID_VALUE_LENGTH
        self._values[name] = data
        self._longest = max(self._longest, len(data))
        if message := self._fragments[name].add(data):
            self._obey(name, message)
        return _OK

    def _obey(self, name: str, message: bytes) -> None:
        raise NotImplementedError


class DanceApp(BleApp):
    """DANCE: the characteristics take commands for the face, head and LEDs."""

    def _obey(self, name: str, message: bytes) -> None:
        if name == CONFIG:  # only the setup app listens to it
            return
        if name == MOTION:
            self._control.motion_arrived()
        try:
            content = read_json(message)
        except (ValueError, RecursionError):
            _log.warning("BLE で届いた JSON を読めませんでした (%s)", _NAMES[name])
            return
        act = {
            MOTION: self._control.move_head,
            AVATAR: self._control.move_face,
            RGB: self._control.light,
        }
        act[name](content)
