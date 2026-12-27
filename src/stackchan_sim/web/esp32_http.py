"""How the web server of the AI_StackChan2 device reads a request.

Independent implementation of the observable behaviour of ``Parsing.cpp`` in the
library ESP32WebServer (LGPL-2.1; no code is copied), which the firmware uses instead of
the one that comes with Arduino. It differs from common
web servers: the query is decoded before it is split, so ``%26`` separates arguments;
an argument without ``=`` does not exist; a body needs a ``Content-Length``; a request
that cannot be read gets no answer at all.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from weakref import WeakKeyDictionary

from uvicorn.protocols.http.auto import AutoHTTPProtocol
from uvicorn.server import ServerState

Args = list[tuple[str, str]]

#: Methods that the server knows; it treats every other method as GET.
KNOWN_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
BODY_METHODS = ("POST", "PUT", "PATCH", "DELETE")
#: Name of the ASGI extension that closes the connection without an answer.
CLOSE = "stackchan.close"
#: Name of the ASGI extension that waits until the device deals with the connection.
TURN = "stackchan.turn"

_DATA_WAIT_S = 1.0
_CLOSE_WAIT_S = 2.0
_POLL_S = 0.02
_HEADERS = (b"Content-Type", b"Content-Length", b"Connection")  # in this order
_MAX_FORM_ARGS = 32
_HEX = re.compile(rb"[0-9A-Fa-f]*")


class Unreadable(ValueError):
    """The device drops this request."""


def _text(data: bytes) -> str:
    return data.decode("utf-8", "replace")


def url_decode(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(data):
        char = data[i]
        i += 1
        if char == ord("%") and i + 1 < len(data):
            out.append(int(_HEX.match(data[i : i + 2]).group() or b"0", 16))
            i += 2
        else:
            out.append(ord(" ") if char == ord("+") else char)
    return bytes(out)


def split_args(decoded: bytes) -> Args:
    pairs = (piece.partition(b"=") for piece in decoded.split(b"&"))
    return [(_text(key), _text(value)) for key, equals, value in pairs if equals]


class _Lines:
    """Reads a body line by line."""

    def __init__(self, data: bytes):
        self._data = data
        self._pos = 0

    def _until(self, end: bytes) -> bytes:
        found = self._data.find(end, self._pos)
        if found < 0:
            raise Unreadable("the form ends too early")
        part = self._data[self._pos : found]
        self._pos = found + 1
        return part

    def next(self) -> bytes:
        line = self._until(b"\r")
        self._until(b"\n")
        return line

    def skip_file(self, delimiter: bytes) -> bytes:
        """Skip the content of a file; returns what follows the delimiter."""
        found = self._data.find(b"\r\n" + delimiter, self._pos)
        if found < 0:
            raise Unreadable("the file has no end")
        self._pos = found + 2 + len(delimiter)
        return self.next()


def _form_args(body: bytes, boundary: bytes) -> Args:
    # Quotes around the boundary are not removed, so that such a form is unreadable.
    delimiter = b"--" + boundary
    lines = _Lines(body)
    if lines.next() != delimiter:
        raise Unreadable("the form does not start with its boundary")
    args: Args = []
    while True:
        line = lines.next()
        if line[:19].lower() != b"content-disposition" or b"=" not in line:
            continue
        name = line.partition(b"=")[2][1:]
        is_file = b"=" in name
        name = name.partition(b'"')[0] if is_file else name[:-1]
        if lines.next()[:12].lower() == b"content-type":
            lines.next()
        if is_file:
            if lines.skip_file(delimiter) == b"--":
                return args
            continue
        value = b""
        while not (line := lines.next()).startswith(delimiter):
            # Empty lines at the start are lost.
            value = value + b"\n" + line if value else line
        args.append((_text(name), _text(value)))
        if line == delimiter + b"--":
            return args


def read_args(
    method: str, query: bytes, headers: list[tuple[bytes, bytes]], body: bytes,
    previous: Args,
) -> Args:
    """The arguments of a request, in the device's order.

    Raises :class:`Unreadable` for a request that the device drops. ``previous`` are
    those of the request before: they stay when a body is expected but empty.
    """
    query = url_decode(query)
    if method not in BODY_METHODS:
        return split_args(query)
    fields = {name.lower(): value.strip() for name, value in headers}
    kind = fields.get(b"content-type", b"")
    if b"content-length" not in fields:
        body = b""  # chunks are not read
    if kind.startswith(b"multipart/"):
        form = _form_args(body, kind.partition(b"=")[2] or kind)
        return (form + split_args(query))[:_MAX_FORM_ARGS]
    if not body:
        return previous
    if kind.startswith(b"application/x-www-form-urlencoded"):
        return split_args(query + b"&" + url_decode(body))
    return [*split_args(query), ("plain", _text(body.partition(b"\0")[0]))]


class _Line:
    """The connections of a server: the device deals with one until that has ended."""

    def __init__(self) -> None:
        self._waiting: list[DeviceHttpProtocol] = []

    def join(self, connection: DeviceHttpProtocol) -> None:
        self._waiting.append(connection)
        if len(self._waiting) == 1:
            connection.begin_turn()

    def leave(self, connection: DeviceHttpProtocol) -> None:
        if connection not in self._waiting:
            return
        was_first = self._waiting[0] is connection
        self._waiting.remove(connection)
        if was_first and self._waiting:
            self._waiting[0].begin_turn()


_lines: WeakKeyDictionary[ServerState, _Line] = WeakKeyDictionary()


def _device_head(head: bytes, http10: bool) -> bytes:
    """The status line and headers of an answer, as the device writes them."""
    status, *lines = head.split(b"\r\n")
    if http10:
        status = status.replace(b"HTTP/1.1", b"HTTP/1.0", 1)
    headers = {}
    for line in lines:
        name, _, value = line.partition(b":")
        headers[name.title()] = value.strip()
    ordered = [n for n in _HEADERS if n in headers]
    ordered += [n for n in headers if n not in _HEADERS]
    return b"\r\n".join([status, *(n + b": " + headers[n] for n in ordered)])


class _DeviceTransport:
    """The connection as the device treats it.

    It writes the headers in its own order and spelling.

    It leaves closing to the client for a while. In answers to HTTP/1.0 it writes that
    version, which uvicorn cannot.
    """

    def __init__(self, transport: asyncio.Transport, is_free: Callable[[], bool]):
        self._transport = transport
        self._is_free = is_free
        self._started = False
        self._closing: asyncio.TimerHandle | None = None
        self.http10 = False

    def write(self, data: bytes) -> None:
        if not self._started:
            head, end, body = data.partition(b"\r\n\r\n")
            data = _device_head(head, self.http10) + end + body
        self._started = True
        self._transport.write(data)

    def close(self) -> None:
        if self._closing is None and not self._transport.is_closing():
            self._close_after(_CLOSE_WAIT_S)

    def _close_after(self, seconds: float) -> None:
        loop = asyncio.get_running_loop()
        self._closing = loop.call_later(seconds, self._close_if_free)

    def _close_if_free(self) -> None:
        if self._is_free():
            self._transport.close()
        else:
            self._close_after(_POLL_S)

    def close_now(self) -> None:
        self.cancel()
        self._transport.close()

    def cancel(self) -> None:
        if self._closing is not None:
            self._closing.cancel()

    def is_closing(self) -> bool:
        return self._closing is not None or self._transport.is_closing()

    def __getattr__(self, name: str):
        return getattr(self._transport, name)


class DeviceHttpProtocol(AutoHTTPProtocol):
    """Uvicorn's HTTP protocol, for requests that only the device accepts.

    The device takes UTF-8 in the address as it is (``curl "…?say=こんにちは"``) and can
    close a connection without an answer. It answers one request per connection, in the
    HTTP version of the request, and treats HEAD and unknown methods as GET: these get a
    body too.

    It deals with one connection at a time. A client that sends no request is dropped
    after a second, one that does not close after the answer after two; until then the
    others wait. While the robot speaks, it neither accepts nor drops any.
    """

    def __init__(self, config, server_state, *args, **kwargs) -> None:
        super().__init__(config, server_state, *args, **kwargs)
        self._request_line: bytes | None = b""  # None once it was passed on
        self._line = _lines.setdefault(server_state, _Line())
        self._turn = asyncio.Event()
        self._silence: asyncio.TimerHandle | None = None
        self._requested = False
        self._handling = False
        self._lost = False
        self._accepted = False
        state = getattr(config.app, "state", None)
        self._sim = getattr(state, "sim", None)
        app = self.app

        async def device_app(scope, receive, send) -> None:
            if scope["type"] != "http":
                await app(scope, receive, send)
                return
            self._stop_timer()
            self._requested = self._handling = True
            extensions = scope.setdefault("extensions", {})
            extensions[CLOSE] = self.transport.close_now
            extensions[TURN] = self._turn.wait
            try:
                await app(scope, receive, send)
            finally:
                self._handling = False
                if self._lost:
                    self._line.leave(self)

        self.app = device_app

    def connection_made(self, transport) -> None:
        super().connection_made(_DeviceTransport(transport, self._is_free))
        self._line.join(self)

    def connection_lost(self, exc: Exception | None) -> None:
        self._stop_timer()
        self.transport.cancel()
        super().connection_lost(exc)
        self._lost = True
        # A request is handled even if its sender has left; it may be about to start.
        self.loop.call_soon(self._leave_unless_handling)

    def _is_free(self) -> bool:
        return self._sim is None or self._sim.is_free

    def _leave_unless_handling(self) -> None:
        if not self._handling:
            self._line.leave(self)

    def shutdown(self) -> None:
        super().shutdown()
        if self.transport.is_closing():
            self.transport.close_now()

    def begin_turn(self) -> None:
        self._turn.set()
        self._expect_data()

    def _expect_data(self) -> None:
        """Give up on a client that sends nothing more of its request for a while."""
        self._stop_timer()
        if self._turn.is_set() and not self._requested:
            self._watch(_DATA_WAIT_S if self._accepted else 0.0)

    def _watch(self, seconds: float) -> None:
        self._silence = self.loop.call_later(seconds, self._drop_if_silent)

    def _drop_if_silent(self) -> None:
        if not self._is_free():
            self._watch(_POLL_S)
        elif self._accepted:
            self.transport.close_now()
        else:
            self._accepted = True
            self._watch(_DATA_WAIT_S)

    def _stop_timer(self) -> None:
        if self._silence is not None:
            self._silence.cancel()
            self._silence = None

    def data_received(self, data: bytes) -> None:
        self._expect_data()
        if self._request_line is not None:
            data = self._request_line + data
            if b"\n" not in data and len(data) < 65536:
                self._request_line = data
                return
            self._request_line = None
            line, newline, rest = data.partition(b"\n")
            method, space, target = line.partition(b" ")
            if space and method.decode("latin-1") not in KNOWN_METHODS:
                line = b"GET " + target
            self.transport.http10 = line.rstrip().endswith(b"HTTP/1.0")
            line = b"".join(
                bytes([c]) if c < 0x80 else b"%%%02X" % c for c in line
            )
            data = line + newline + rest
        super().data_received(data)
