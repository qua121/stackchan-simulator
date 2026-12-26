"""AI_StackChan2-compatible HTTP layer.

Independent implementation of the same HTTP routes that the AI_StackChan2 device
firmware (robo8080/AI_StackChan2) exposes on port 80, written with reference to its
published source code so external apps that drive a real
"AIスタックチャン" over Wi-Fi can talk to this simulator unchanged. No firmware
source code is copied.

Routes and the device behaviour they emulate:

    GET  /            -> 200 text/html   "hello" page
    GET  /inline      -> 200 text/plain  "this works as well"
    GET  /speech      -> 200 text/plain  "OK"   args: say, voice
    GET  /face        -> 200 text/plain  "OK"   arg: expression (0-5)
    GET  /chat        -> 200 text/html   ChatGPT reply  args: text, voice
    GET  /apikey      -> 200 text/html   API-key form
    POST /apikey_set  -> 200 text/plain  "OK"   args: openai, voicevox, sttapikey
    GET  /role        -> 200 text/html   role form
    POST /role_set    -> 200 text/html   raw body = role; chat JSON in <pre>
    GET  /role_get    -> 200 text/html   chat JSON in <pre>
    GET  /setting     -> 200 text/plain  "OK"   args: volume, speaker, led
    (404)             -> 404 text/html   request echo

Routes listed as GET accept any method on the device; the two POST routes answer
404 to anything else. Arguments may come from the query string, a urlencoded body
or a multipart body (read by :mod:`.esp32_http`). Any other body arrives as the
argument ``plain``, which is what ``/role_set`` reads: a urlencoded ``/role_set``
therefore *clears* the role, exactly as on the device. Content types carry no charset,
and bodies are not HTML-escaped, also as on the device.

`/face` index mapping (0=neutral,1=happy,2=sleepy,3=doubt,4=sad,5=angry) matches
the AI_StackChan2 `/face` behaviour and lives in
:data:`contract.EXPRESSION_BY_INDEX`.

The handlers mutate a shared :class:`~stackchan_sim.web.simloop.SimLoop`; the
avatar/speech state then propagates to the browser via the dashboard's telemetry
stream. No audio is produced here. Without an LLM, `/chat` echoes the input as its
"reply"; this is a documented stub, not device-identical text.

The device's web server is single-threaded and is not polled during playback, so
requests are handled one at a time and wait until the current speech has ended. A
request is handled even if its sender has given up by then.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re

from fastapi import FastAPI, Request
from fastapi.responses import Response

from . import contract, llm
from .conversation import converse, request_messages
from .esp32_http import CLOSE, KNOWN_METHODS, Args, Unreadable, read_args
from .llm import ChatBackend
from .simloop import SimLoop
from .traffic import CHANNEL_HTTP, LogHttp


# Methods accepted by routes the firmware registers without naming a method.
_ANY_METHOD = list(KNOWN_METHODS)

# Volume the device falls back to when /setting is called without ``volume``.
_DEFAULT_VOLUME = 180
_MAX_VOLUME = 255
_MAX_SPEAKER = 60

_BODY_WAIT_S = 1.0

# Model name the device reports in its chat JSON (/role_set, /role_get).
_DEVICE_CHAT_MODEL = "gpt-4o-mini"

# The start of the device's pages, to the letter.
_HEAD = """
<!DOCTYPE html>
<html lang="ja">
<head>
  <meta charset="UTF-8">
  <title>AIｽﾀｯｸﾁｬﾝ</title>
</head>"""
# Like the device, some pages contain text from the request as it is. This keeps a
# browser from running scripts in it.
_NO_SCRIPTS = {"content-security-policy": "sandbox"}


def _page(title: str, content: str, script: str) -> str:
    return f"""<!DOCTYPE html>
<html>
<head><meta charset="UTF-8"><title>{title}</title></head>
<body><h1>{title}</h1>{content}<script>{script}</script></body>
</html>"""


# The settings pages, with the same fields and requests as the device's. Neither shows
# the current values.
_APIKEY_PAGE = _page(
    "APIキー設定",
    """
<form>
<label for="openai">OpenAI API Key</label>
<input type="text" id="openai" name="openai"><br>
<label for="voicevox">VoiceVox API Key</label>
<input type="text" id="voicevox" name="voicevox"><br>
<label for="sttapikey">Speech to Text API Key</label>
<input type="text" id="sttapikey" name="sttapikey"><br>
<button type="button">送信する</button>
</form>
""",
    # An empty field is left out, which clears that key like an empty value would.
    """
document.querySelector("button").onclick = async () => {
  const data = new FormData();
  for (const input of document.querySelectorAll("input")) {
    if (input.value) data.append(input.name, input.value);
  }
  let ok = false;
  try {
    ok = (await fetch("/apikey_set", { method: "POST", body: data })).ok;
  } catch { /* reported below */ }
  alert(ok ? "データを送信しました！" : "送信に失敗しました。");
};
""",
)
# Sent as text/plain, because /role_set reads only that. Its answer replaces the page.
_ROLE_PAGE = _page(
    "ロール設定",
    """
<form>
<label for="textarea">ここにロールを記述してください。:</label><br>
<textarea id="textarea" name="textarea" style="width: 80%; height: 200px"></textarea><br>
<input type="submit" value="Submit">
</form>
""",
    """
document.querySelector("form").onsubmit = async (event) => {
  event.preventDefault();
  const sent = fetch("/role_set", {
    method: "POST",
    headers: { "Content-Type": "text/plain;charset=UTF-8" },
    body: document.getElementById("textarea").value.trim(),
  });
  alert("Data sent successfully!");
  const page = await (await sent).text();
  document.open();
  document.write(page);
  document.close();
};
""",
)


def _text(body: str, status_code: int = 200) -> Response:
    return Response(body, status_code, headers={"content-type": "text/plain"})


def _html(body: str, status_code: int = 200, headers: dict | None = None) -> Response:
    headers = {"content-type": "text/html", **(headers or {})}
    return Response(body, status_code, headers=headers)


def _to_int(value: str) -> int:
    """Parse like the device: leading integer, 0 when there is none."""
    match = re.match(r"\s*([+-]?[0-9]+)", value)
    return int(match.group(1)) if match else 0


def _to_capped(value: str, maximum: int) -> int:
    """Parse as the device's unsigned size: negatives wrap, so they hit the cap."""
    number = _to_int(value)
    return maximum if number < 0 else min(number, maximum)


def _args(request: Request) -> Args:
    return request.scope["device.args"]


def _arg(args: list[tuple[str, str]], name: str) -> str:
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

    def __init__(self, app, sim: SimLoop):
        self._app = app
        self._sim = sim
        self._lock = asyncio.Lock()
        self._args: Args = []  # of the latest request

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        body = _Body(receive)
        await body.read()  # before the wait, as its sender may leave meanwhile
        async with self._lock:
            await self._sim.wait_until_free()
            await body.read()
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
            },
            receive,
            closing_send,
        )

    async def _drop(self, scope, reason: str, receive, send) -> None:
        """Close the connection without an answer, or say why where that is impossible."""
        close = scope.get("extensions", {}).get(CLOSE)
        if close is None:
            await _text(f"unreadable request: {reason}", 400)(scope, receive, send)
            return
        scope["device.dropped"] = True
        close()
        while (await receive())["type"] != "http.disconnect":
            pass


def _chat_json(sim: SimLoop) -> str:
    """The device's latest chat request document, pretty-printed."""
    messages = sim.chat_messages or request_messages(sim)
    doc = {"model": _DEVICE_CHAT_MODEL, "messages": messages}
    return json.dumps(doc, ensure_ascii=False, indent=2).replace("\n", "\r\n")


def create_compat_app(
    sim: SimLoop,
    chat_backend: ChatBackend | None = None,
) -> FastAPI:
    """Build the AI_StackChan2-compatible FastAPI app around a shared ``sim``.

    ``chat_backend`` is an optional async ``(messages) -> str | None`` used by
    ``/chat``. When omitted it is built from the environment via
    :func:`llm.from_env`; if that is also unconfigured, ``/chat`` echoes its
    input (the device-compatible interface still works without any LLM).
    """
    app = FastAPI(title="AI_StackChan2 compatible API", redirect_slashes=False)
    app.state.sim = sim
    app.add_middleware(_DeviceServer, sim=sim)
    # Outside of the above, so that the logged time includes the wait.
    app.add_middleware(LogHttp, log=sim.traffic, channel=CHANNEL_HTTP)
    if chat_backend is None:
        chat_backend = llm.from_env()

    @app.api_route("/", methods=_ANY_METHOD)
    async def root() -> Response:
        return _html(
            '<html><head><meta charset="UTF-8"/></head><body><pre>'
            "hello from stackchan simulator!\n"
            "AI_StackChan2-compatible endpoints: "
            "/speech /face /chat /setting /role /role_get /apikey"
            "</pre></body></html>"
        )

    @app.api_route("/inline", methods=_ANY_METHOD)
    async def inline() -> Response:
        return _text("this works as well")

    @app.api_route("/speech", methods=_ANY_METHOD)
    async def speech(request: Request) -> Response:
        args = _args(request)
        sim.speak(_arg(args, "say"), _arg(args, "voice") or None)
        return _text("OK")

    @app.api_route("/face", methods=_ANY_METHOD)
    async def face(request: Request) -> Response:
        idx = _to_int(_arg(_args(request), "expression"))
        if 0 <= idx < len(contract.EXPRESSION_BY_INDEX):
            sim.set_expression(idx)
        return _text("OK")

    @app.api_route("/chat", methods=_ANY_METHOD)
    async def chat(request: Request) -> Response:
        args = _args(request)
        if voice := _arg(args, "voice"):
            sim.set_voice(voice)
        reply = await converse(sim, chat_backend, _arg(args, "text"))
        return _html(f"{_HEAD}<body>{reply}</body>", headers=_NO_SCRIPTS)

    @app.api_route("/setting", methods=_ANY_METHOD)
    async def setting(request: Request) -> Response:
        args = _args(request)
        volume, speaker, led = (_arg(args, k) for k in ("volume", "speaker", "led"))
        sim.set_setting(
            volume=_to_capped(volume, _MAX_VOLUME) if volume else _DEFAULT_VOLUME,
            speaker=_to_capped(speaker, _MAX_SPEAKER) if speaker else None,
            led=(led == "on") if led else None,
        )
        return _text("OK")

    @app.api_route("/role", methods=_ANY_METHOD)
    async def role_form() -> Response:
        return _html(_ROLE_PAGE)

    @app.post("/role_set")
    async def role_set(request: Request) -> Response:
        sim.set_role(_arg(_args(request), "plain"))
        return _html(
            f"<html><body><pre>{_chat_json(sim)}</pre></body></html>",
            headers=_NO_SCRIPTS,
        )

    @app.api_route("/role_get", methods=_ANY_METHOD)
    async def role_get() -> Response:
        return _html(
            f"{_HEAD}<html><body><pre>{_chat_json(sim)}</pre></body></html>",
            headers=_NO_SCRIPTS,
        )

    @app.api_route("/apikey", methods=_ANY_METHOD)
    async def apikey_form() -> Response:
        return _html(_APIKEY_PAGE)

    @app.post("/apikey_set")
    async def apikey_set(request: Request) -> Response:
        args = _args(request)
        sim.set_api_keys(
            **{name: _arg(args, name) for name in ("openai", "voicevox", "sttapikey")}
        )
        return _text("OK")

    @app.exception_handler(404)
    @app.exception_handler(405)  # the device has no 405: unmatched means not found
    async def not_found(request: Request, _exc: Exception) -> Response:
        args = _args(request)
        lines = [
            "File Not Found\n",
            f"URI: {request.scope['path']}",
            f"Method: {'GET' if request.method == 'GET' else 'POST'}",
            f"Arguments: {len(args)}",
            *(f" {key}: {value}" for key, value in args),
        ]
        body = "\n".join(lines) + "\n"
        return _html(f"{_HEAD}<body>{body}</body>", 404, _NO_SCRIPTS)

    return app
