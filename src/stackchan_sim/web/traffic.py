"""Log of the messages that external apps exchange with the simulated device.

Covers the AI_StackChan2-compatible HTTP API, the MCP tools and the connection to a
remote control server, so that a developer can see what their app sent and what came
back. The dashboard's own messages are not logged. API keys and passwords are never kept.
"""

from __future__ import annotations

import json
import re
import time
from collections import deque
from urllib.parse import unquote_plus, urlsplit

CAPACITY = 200  # entries kept
_MAX_BODY = 4000  # bytes kept of each body
_MAX_PARSED = 200_000  # bytes of a body looked at to describe it

# A password or an API key setting, also when misspelt: the path, or an argument in a URL, a
# urlencoded body, a multipart body, JSON or the page of an unknown path, which also
# lists those of an earlier request.
_API_KEY = re.compile(
    r"password(\\?[\"']|&quot;)?\s*[=:]|api[_-]?key|(openai|voicevox|sttapikey)[\"']?\s*[=:]"
    r"|name=\"?(openai|voicevox|sttapikey)\b",
    re.IGNORECASE,
)
# Settings of AI_StackChan_Ex; the answer to a GET holds the keys too.
_SETTINGS_PATH = "/config"

_URL = re.compile(r"\b[a-z][a-z0-9+.-]*:/+[^\s'\"<>]+", re.IGNORECASE)

CHANNEL_HTTP = "http"
CHANNEL_MCP = "mcp"
CHANNEL_REMOTE = "remote"
CHANNEL_AGENT = "agent"
CHANNEL_RADIO = "radio"
CHANNEL_LLM = "llm"  # only its failures


def public_url(url: str) -> str:
    """``url`` without what may be a secret: the user, the password and the query."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "***"
    if "@" in parts.path + parts.query + parts.fragment:
        return "***"  # not written as a URL should be: a password may be anywhere
    host = parts.netloc.rpartition("@")[2]
    return parts._replace(netloc=host, query="***" if parts.query else "", fragment="").geturl()


def public_text(text: str, url: str = "") -> str:
    """``text`` with only the :func:`public_url` of ``url`` and of all others in it."""
    if url:
        text = text.replace(url, public_url(url))
    return _URL.sub(lambda match: public_url(match[0]), text)


class TrafficLog:
    """The latest entries, in the shape described in :mod:`web.contract`."""

    def __init__(self) -> None:
        self._entries: deque[dict] = deque(maxlen=CAPACITY)
        self._last_id = 0
        self._announced = 0

    @property
    def entries(self) -> list[dict]:
        return list(self._entries)

    def add(
        self,
        channel: str,
        title: str,
        *,
        request: str = "",
        response: str = "",
        result: str = "",
        ok: bool = True,
        started: float | None = None,
    ) -> None:
        """Add an entry; ``started`` is the ``time.time()`` when it began, if not now."""
        self._last_id += 1
        texts = {
            "title": title,
            "result": result,
            "request": request,
            "response": response,
        }
        self._entries.append(
            {
                "id": self._last_id,
                "time": time.time() if started is None else started,
                "channel": channel,
                "ok": ok,
                # JSON can hold lone surrogates, which cannot be sent as UTF-8.
                **{k: v.encode("utf-8", "replace").decode() for k, v in texts.items()},
            }
        )

    def clear(self) -> None:
        self._entries.clear()

    def take_new(self) -> list[dict]:
        """The entries added since the previous call."""
        new = [entry for entry in self._entries if entry["id"] > self._announced]
        self._announced = self._last_id
        return new


class Body:
    """Collects the start of a body for the log."""

    def __init__(self, data: bytes = b"") -> None:
        self._start = b""
        self._size = 0
        self.add(data)

    def add(self, data: bytes) -> None:
        self._start += data[: _MAX_PARSED - len(self._start)]
        self._size += len(data)

    @property
    def text(self) -> str:
        """The body for parsing, without the log's length limit."""
        return self._start.decode("utf-8", "replace")

    def __str__(self) -> str:
        cut = self._size > _MAX_BODY
        try:
            # Cutting can split the last character.
            text = self._start[:_MAX_BODY].decode(
                "utf-8", "ignore" if cut else "strict"
            )
        except UnicodeDecodeError:
            return f"（文字ではないデータ、{self._size} バイト）"
        return f"{text}…（全 {self._size} バイト）" if cut else text


class LogHttp:
    """ASGI middleware that logs the HTTP requests to ``path``, or all of them."""

    def __init__(self, app, log: TrafficLog, channel: str, path: str | None = None):
        self._app = app
        self._log = log
        self._channel = channel
        self._path = path

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or self._path not in (
            None,
            scope["path"].rstrip("/"),
        ):
            await self._app(scope, receive, send)
            return
        request, response = Body(), Body()
        status = 0  # until the app responds
        left = False
        started, clock = time.time(), time.perf_counter()

        async def logged_receive():
            nonlocal left
            message = await receive()
            request.add(message.get("body", b""))
            left = left or (message["type"] == "http.disconnect" and not status)
            return message

        async def logged_send(message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            response.add(message.get("body", b""))
            await send(message)

        try:
            await self._app(scope, logged_receive, logged_send)
        finally:
            url = scope["path"]
            if scope["query_string"]:
                url += "?" + unquote_plus(scope["query_string"].decode("latin-1"))
            sent, returned = str(request), str(response)
            status = status or 500  # sent by the server when the app fails
            ok = status < 400 and not left
            if (
                scope["path"] == _SETTINGS_PATH
                or _API_KEY.search(url)
                or _API_KEY.search(request.text)
                or _API_KEY.search(response.text)
            ):
                url = re.split(r"[?&=]", url)[0]
                sent = returned = "（API キーかパスワードを含むことがあるため記録しません）"
            elif self._channel == CHANNEL_MCP:
                url = f"{url} {_rpc_name(request.text)}".rstrip()
                if scope["method"] in ("GET", "DELETE"):
                    # Clients try these; 405 tells them that the server has no
                    # event stream or session.
                    ok = status == 405
                else:
                    ok = ok and "error" not in _json_object(response.text)
            outcome = "応答の前に相手が切断" if left else str(status)
            if scope.get("device.dropped"):
                outcome, ok = "読めない要求のため、実機と同じく応答せずに切断", False
            self._log.add(
                self._channel,
                f"{scope['method']} {url}",
                request=sent,
                response=returned,
                result=f"{outcome}、{(time.perf_counter() - clock) * 1000:.0f} ms",
                ok=ok,
                started=started,
            )


def _json_object(text: str) -> dict:
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _rpc_name(request: str) -> str:
    """What a JSON-RPC request asks for: the tool's name, or else the method."""
    message = _json_object(request)
    params = message.get("params")
    name = params.get("name") if isinstance(params, dict) else None
    return str(name or message.get("method", ""))
