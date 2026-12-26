"""How the web server of the AI_StackChan2 device reads a request.

Independent implementation of the observable behaviour of ``Parsing.cpp`` in the
library ESP32WebServer (LGPL-2.1; no code is copied), which the firmware uses instead of
the one that comes with Arduino. It differs from common
web servers: the query is decoded before it is split, so ``%26`` separates arguments;
an argument without ``=`` does not exist; a body needs a ``Content-Length``; a request
that cannot be read gets no answer at all.
"""

from __future__ import annotations

import re

from uvicorn.protocols.http.auto import AutoHTTPProtocol

Args = list[tuple[str, str]]

#: Methods that the server knows; it treats every other method as GET.
KNOWN_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
BODY_METHODS = ("POST", "PUT", "PATCH", "DELETE")
#: Name of the ASGI extension that closes the connection without an answer.
CLOSE = "stackchan.close"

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


class _Http10Transport:
    """Answers with the status line of HTTP/1.0, which uvicorn cannot."""

    def __init__(self, transport):
        self._transport = transport
        self._started = False

    def write(self, data: bytes) -> None:
        if not self._started and data.startswith(b"HTTP/1.1 "):
            data = b"HTTP/1.0" + data[8:]
        self._started = True
        self._transport.write(data)

    def __getattr__(self, name: str):
        return getattr(self._transport, name)


class DeviceHttpProtocol(AutoHTTPProtocol):
    """Uvicorn's HTTP protocol, for requests that only the device accepts.

    The device takes UTF-8 in the address as it is (``curl "…?say=こんにちは"``) and can
    close a connection without an answer. It answers one request per connection, in the
    HTTP version of the request, and treats HEAD and unknown methods as GET: these get a
    body too.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._request_line: bytes | None = b""  # None once it was passed on
        app = self.app

        async def closable(scope, receive, send) -> None:
            if scope["type"] == "http":
                scope.setdefault("extensions", {})[CLOSE] = self.transport.close
            await app(scope, receive, send)

        self.app = closable

    def data_received(self, data: bytes) -> None:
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
            if line.rstrip().endswith(b"HTTP/1.0"):
                self.transport = _Http10Transport(self.transport)
            line = b"".join(
                bytes([c]) if c < 0x80 else b"%%%02X" % c for c in line
            )
            data = line + newline + rest
        super().data_received(data)
