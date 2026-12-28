"""The web server that AI_StackChan2 and AI_StackChan_Ex have in common.

Both run ESP32WebServer in their main loop: requests are handled one at a time and wait
until the current speech has ended. A request is handled even if its sender has given up
by then. See :mod:`.esp32_http` for how a request is read. Content types carry no
charset, and bodies are not HTML-escaped, also as on the device.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import Response

from . import contract
from .esp32_http import CLOSE, KNOWN_METHODS, TURN, Args, Unreadable, read_args
from .simloop import SimLoop
from .traffic import CHANNEL_HTTP, LogHttp

# Methods accepted by routes the firmware registers without naming a method.
ANY_METHOD = list(KNOWN_METHODS)

_BODY_WAIT_S = 1.0

# The start of the device's pages, to the letter.
HEAD = """
<!DOCTYPE html>
<html lang="ja">
<head>
  <meta charset="UTF-8">
  <title>AIｽﾀｯｸﾁｬﾝ</title>
</head>"""
# Like the device, some pages contain text from the request as it is. This keeps a
# browser from running scripts in it.
NO_SCRIPTS = {"content-security-policy": "sandbox"}


def plain_text(body: str, status_code: int = 200) -> Response:
    return Response(body, status_code, headers={"content-type": "text/plain"})


def html_page(body: str, status_code: int = 200, headers: dict | None = None) -> Response:
    headers = {"content-type": "text/html", **(headers or {})}
    return Response(body, status_code, headers=headers)


class NoAnswer(Response):
    """Closes the connection, as when the device crashes while handling a request."""

    async def __call__(self, scope, receive, send) -> None:
        await scope["device.drop"]("the device crashed")


def to_int(value: str) -> int:
    """Parse like the device: leading integer of 32 bits, 0 when there is none."""
    match = re.match(r"\s*([+-]?)0*([0-9]{0,11})", value)
    number = int(match[1] + (match[2] or "0"))
    return min(max(number, -(2**31)), 2**31 - 1)


def request_args(request: Request) -> Args:
    return request.scope["device.args"]


def get_arg(args: list[tuple[str, str]], name: str) -> str:
    """First value of ``name``, or an empty string (as on the device)."""
    return next((value for key, value in args if key == name), "")


class _Body:
    """Reads the body of a request; the device gives up when nothing comes for a second."""

    def __init__(self, receive):
        self._receive = receive
        self.data = b""
        self.complete = False
        self._left = False

    async def read(self) -> None:
        while not (self.complete or self._left):
            try:
                message = await asyncio.wait_for(self._receive(), _BODY_WAIT_S)
            except TimeoutError:
                return
            if message["type"] != "http.request":
                self._left = True
                return
            self.data += message.get("body", b"")
            self.complete = not message.get("more_body")


class _DeviceServer:
    """ASGI middleware serving requests like the web server in the device's main loop."""

    def __init__(self, app, sim: SimLoop, is_off: Callable[[], bool]):
        self._app = app
        self._sim = sim
        self._is_off = is_off
        self._lock = asyncio.Lock()
        self._args: Args = []  # of the latest request

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        body = _Body(receive)
        await body.read()  # before the wait, as its sender may leave meanwhile
        if turn := scope.get("extensions", {}).get(TURN):
            await turn()
        async with self._lock:
            await self._sim.wait_until_free()
            await body.read()
            if self._is_off():
                await self._drop(scope, "the device is off", receive, send)
                return
            if not body.complete:
                await self._drop(scope, "the body is incomplete", receive, send)
                return
            leaving = asyncio.create_task(receive())  # lets the log notice it
            try:
                await self._serve(scope, body.data, receive, send)
            finally:
                leaving.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await leaving

    async def _serve(self, scope, body: bytes, receive, send) -> None:
        method = scope["method"] if scope["method"] in KNOWN_METHODS else "GET"
        try:
            self._args = read_args(
                method, scope["query_string"], scope["headers"], body, self._args
            )
        except Unreadable as exc:
            await self._drop(scope, str(exc), receive, send)
            return

        async def closing_send(message) -> None:
            if message["type"] == "http.response.start":
                headers = [*message.get("headers", ()), (b"connection", b"close")]
                message = {**message, "headers": headers}
            await send(message)

        # The device does not decode the path.
        path = scope.get("raw_path", scope["path"].encode()).partition(b"?")[0]
        await self._app(
            {
                **scope,
                "method": method,
                "path": path.decode("utf-8", "replace"),
                "device.args": self._args,
                "device.drop": lambda reason: self._drop(scope, reason, receive, send),
            },
            receive,
            closing_send,
        )

    async def _drop(self, scope, reason: str, receive, send) -> None:
        """Close the connection without an answer, or say why where that is impossible."""
        close = scope.get("extensions", {}).get(CLOSE)
        if close is None:
            await plain_text(f"no answer from the device: {reason}", 400)(scope, receive, send)
            return
        scope["device.dropped"] = True
        close()
        while (await receive())["type"] != "http.disconnect":
            pass


def create_device_app(
    sim: SimLoop, title: str, is_off: Callable[[], bool] = lambda: False
) -> FastAPI:
    """An app with the device's web server and the routes both firmwares share.

    While ``is_off()`` holds, requests get no answer.
    """
    app = FastAPI(title=title, redirect_slashes=False)
    app.state.sim = sim
    app.add_middleware(_DeviceServer, sim=sim, is_off=is_off)
    # Outside of the above, so that the logged time includes the wait.
    app.add_middleware(LogHttp, log=sim.traffic, channel=CHANNEL_HTTP)

    @app.api_route("/inline", methods=ANY_METHOD)
    async def inline() -> Response:
        return plain_text("this works as well")

    @app.api_route("/face", methods=ANY_METHOD)
    async def face(request: Request) -> Response:
        idx = to_int(get_arg(request_args(request), "expression"))
        if 0 <= idx < len(contract.EXPRESSION_BY_INDEX):
            sim.set_expression(idx)
        return plain_text("OK")

    @app.exception_handler(404)
    @app.exception_handler(405)  # the device has no 405: unmatched means not found
    async def not_found(request: Request, _exc: Exception) -> Response:
        args = request_args(request)
        lines = [
            "File Not Found\n",
            f"URI: {request.scope['path']}",
            f"Method: {'GET' if request.method == 'GET' else 'POST'}",
            f"Arguments: {len(args)}",
            *(f" {key}: {value}" for key, value in args),
        ]
        body = "\n".join(lines) + "\n"
        return html_page(f"{HEAD}<body>{body}</body>", 404, NO_SCRIPTS)

    return app
