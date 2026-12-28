"""Direct connection of the official M5Stack StackChan to its app over the LAN.

Under remote control the server may pass on where the app listens; the device then
also connects to the app itself, prefers that connection for what it sends, and falls
back to the server when it is lost. Written for this project from the behaviour of
``m5stack/StackChan`` (0ba4c6b, ``firmware/main/hal/utils/local_network``).

A message is ``"SC", version 1, type, 2 zero bytes, session (8), sequence number (4),
payload length (2), payload``, big endian. Commands to the device that also exist with
an address on the server start with the device's MAC as 12 hexadecimal digits.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import time
from collections.abc import Awaitable, Callable

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

_log = logging.getLogger("uvicorn.error")

HEADER_SIZE = 20
MAX_PAYLOAD = 0xFFFF
_START = b"SC\x01"
_KNOWN_TYPES = {*range(0x01, 0x08), *range(0x09, 0x0F), *range(0x10, 0x1C)}
_ADDRESSED_TYPES = {*range(0x02, 0x07), 0x12, 0x13}
_MAC_DIGITS = 12
_CONNECT_TIMEOUT_S = 2.0
_RETRY_S = 2.0
_SEND_TIMEOUT_S = 0.2


def encode(kind: int, payload: bytes, session: int, sequence: int) -> bytes:
    """Build a message; ``payload`` has at most :data:`MAX_PAYLOAD` bytes."""
    return b"".join(
        (
            _START,
            bytes([kind, 0, 0]),
            session.to_bytes(8, "big"),
            sequence.to_bytes(4, "big"),
            len(payload).to_bytes(2, "big"),
            payload,
        )
    )


def decode(message: bytes, mac: str) -> tuple[int, bytes] | None:
    """(type, payload) of a message for the device ``mac``, or None if it is not one."""
    if len(message) < HEADER_SIZE or not message.startswith(_START):
        return None
    kind, payload = message[3], message[HEADER_SIZE:]
    if kind not in _KNOWN_TYPES or int.from_bytes(message[18:20], "big") != len(payload):
        return None
    if kind in _ADDRESSED_TYPES:
        address, payload = payload[:_MAC_DIGITS], payload[_MAC_DIGITS:]
        if address.lower() != mac.replace(":", "").lower().encode():
            return None
    return kind, payload


def parse_endpoint(payload: bytes) -> tuple[list[str], int] | None:
    """(addresses, port) that the app has announced, or None if it is unusable."""
    try:
        content = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    if not isinstance(content, dict):
        return None
    port, hosts = content.get("port"), content.get("ip")
    if (
        type(port) is not int
        or not 0 < port <= 0xFFFF
        or not isinstance(hosts, list)
        or not all(isinstance(host, str) for host in hosts)
    ):
        return None
    hosts = [host for host in hosts if host]
    return (hosts, port) if hosts else None


async def send_in_time(
    ws: ClientConnection, message: str | bytes, timeout: float
) -> bool:
    """Send, or give the connection up if the other side does not take the message."""
    try:
        await asyncio.wait_for(ws.send(message), timeout)
    except TimeoutError:
        ws.transport.abort()
        return False
    except WebSocketException:
        return False
    return True


class LanLink:
    """Keeps a connection to the app once it is known where the app listens."""

    def __init__(
        self,
        mac: str,
        token: str,
        receive: Callable[[int, bytes], Awaitable[None]],
    ):
        self._mac = mac
        self._token = token
        self._receive = receive
        self._endpoint: tuple[list[str], int] | None = None
        self._announced = asyncio.Event()
        self._ws: ClientConnection | None = None  # while connected
        #: Changes with each connection and each loss of one.
        self.generation = 0
        self._session = self._sequence = 0
        self._attempted = 0.0  # when it last connected or failed to

    def set_endpoint(self, endpoint: tuple[list[str], int]) -> None:
        """Use a new announcement; a connection that works is kept."""
        self._endpoint = endpoint
        self._announced.set()

    async def run(self) -> None:
        """Connect to the latest announced endpoint, again and again, until cancelled."""
        await self._announced.wait()
        while True:
            self._announced.clear()
            hosts, port = self._endpoint
            for host in hosts:
                if await self._use(f"ws://{host}:{port}/ws"):
                    break
            wait = self._attempted + _RETRY_S - time.perf_counter()
            with contextlib.suppress(TimeoutError):  # at once if there is a new one
                await asyncio.wait_for(self._announced.wait(), max(wait, 0.0))

    async def _use(self, url: str) -> bool:
        """Serve one connection; return whether there was one."""
        try:
            ws = await connect(
                url,
                additional_headers={"Authorization": self._token},
                open_timeout=_CONNECT_TIMEOUT_S,
                ping_interval=None,  # the app checks the connection
                max_size=None,
                proxy=None,
            )
        except (OSError, ValueError, WebSocketException):  # TimeoutError is an OSError
            return False
        finally:
            self._attempted = time.perf_counter()
        async with ws:
            _log.info("アプリに直接つながりました: %s", url)
            self._session = secrets.randbits(63)
            self._sequence = 0
            self._ws = ws
            self.generation += 1
            try:
                async for message in ws:
                    if isinstance(message, bytes) and (
                        content := decode(message, self._mac)
                    ):
                        await self._receive(*content)
            except WebSocketException:
                pass
            finally:
                self._ws = None
                self.generation += 1
        return True

    async def send(self, kind: int, payload: bytes) -> bool:
        """Send to the app; False if there is no connection to it."""
        ws = self._ws
        if ws is None or len(payload) > MAX_PAYLOAD:
            return False
        self._sequence += 1
        message = encode(kind, payload, self._session, self._sequence)
        if await send_in_time(ws, message, _SEND_TIMEOUT_S):
            return True
        if self._ws is ws:
            self._ws = None
        return False
