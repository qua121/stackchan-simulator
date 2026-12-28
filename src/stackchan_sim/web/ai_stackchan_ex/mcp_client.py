"""The device's client for MCP servers with the older HTTP+SSE transport.

It connects to ``http://<host>:<port>/sse`` anew for the list of tools and for each call,
takes the first ``data:`` line for the path to post to, the second for the answer to
``initialize`` and the next one with the word "result" for the answer to its request. The
LLM gets that whole line as the result.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import Any

import httpx

from .. import arduino_json

_log = logging.getLogger(__name__)

MAX_TOOLS = 20
_LINE_S = 0.1  # the device waits this long after each line
# One build waits without end, which here would only look like a broken simulator.
_TIMEOUT_S = 60.0
_POLL_S = 0.02
TIMED_OUT = (
    '{"error":"MCP request timed out; it is not known whether the action was done. '
    'Do not repeat it on your own."}'
)
_INITIALIZE = {
    "method": "initialize",
    "params": {
        "protocolVersion": "2024-11-05",
        "capabilities": {"sampling": {}, "roots": {"listChanged": True}},
        "clientInfo": {"name": "mcp", "version": "0.1.0"},
    },
    "jsonrpc": "2.0",
    "id": 0,
}
_INITIALIZED = {"method": "notifications/initialized", "jsonrpc": "2.0"}
_LIST_TOOLS = '{"method":"tools/list","jsonrpc":"2.0","id":1}'


class TimedOut(Exception):
    """The server did not answer in time."""


class McpClient:
    """One server; ``connect`` reads its tools."""

    #: Seconds in the robot's time, ``clock``, until a request is given up.
    timeout_s: float | None = None

    def __init__(self, name: str, host: str, port: int, clock: Callable[[], float]):
        self._clock = clock
        self.name = name
        self._host = host
        self._port = port
        self.connected = False
        self.tools: list[dict] = []  # in the form that the LLM takes for functions
        self._names: list[str] = []

    def has(self, tool: str) -> bool:
        return tool in self._names

    async def connect(self) -> None:
        try:
            answer = await self._request(_LIST_TOOLS)
        except TimedOut:
            answer = ""
        self.connected = bool(answer)
        if not self.connected:
            _log.warning("MCP サーバー %s につながりませんでした", self.name)
            return
        try:
            # The whole text, so that the word changes in descriptions too.
            found = arduino_json.loads(answer.replace("inputSchema", "parameters"))
            tools = found["result"]["tools"]
        except (arduino_json.DeserializationError, KeyError, TypeError):
            return
        if not isinstance(tools, list):
            return
        self.tools = [
            {k: v for k, v in tool.items() if k not in ("outputSchema", "_meta")}
            for tool in tools[:MAX_TOOLS]
            if isinstance(tool, dict)
        ]
        names = [tool.get("name") for tool in self.tools]
        self._names = [n if isinstance(n, str) else arduino_json.dumps(n) for n in names]

    async def call(self, tool: str, args: Any) -> str:
        """The server's answer as it came; empty if there is no connection."""
        params = {"name": tool, "arguments": args}
        try:
            message = {"method": "tools/call", "params": params, "jsonrpc": "2.0", "id": 1}
            return await self._request(arduino_json.dumps(message, pretty=True))
        except TimedOut:
            return TIMED_OUT

    async def _request(self, request: str) -> str:
        """The answer; empty without a connection. May raise :class:`TimedOut`."""
        try:
            async with asyncio.timeout(_TIMEOUT_S):
                if self.timeout_s is None:
                    return await self._exchange(request)
                return await self._in_time(request)
        except (OSError, ValueError, OverflowError):  # also a timeout or an odd port
            return ""

    async def _in_time(self, request: str) -> str:
        end = self._clock() + self.timeout_s
        task = asyncio.create_task(self._exchange(request))
        try:
            while not task.done():
                if self._clock() >= end:
                    raise TimedOut
                await asyncio.wait([task], timeout=_POLL_S)
            return task.result()
        finally:
            task.cancel()

    async def _exchange(self, request: str) -> str:
        reader, writer = await asyncio.open_connection(
            self._host, self._port, limit=2**20
        )
        try:
            writer.write(
                f"GET /sse HTTP/1.1\r\nHost: {self._host}\r\n"
                "Accept: text/event-stream\r\nConnection: keep-alive\r\n\r\n".encode()
            )
            # No proxy: the connection above goes to the server directly, too.
            async with httpx.AsyncClient(timeout=_TIMEOUT_S, trust_env=False) as client:
                url = ""
                initialized = False
                while True:
                    line = await reader.readline()
                    if not line:  # the device does not notice, and waits for a result
                        await asyncio.Event().wait()
                    text = line.decode(errors="replace")
                    data = text[6:].strip()
                    if not text.startswith("data: "):
                        pass
                    elif not url:
                        url = f"http://{self._host}:{self._port}{data}"
                        await self._post(client, url, arduino_json.dumps(_INITIALIZE))
                    elif not initialized:
                        initialized = True
                        await self._post(client, url, arduino_json.dumps(_INITIALIZED))
                        await self._post(client, url, request)
                    elif "result" in data:
                        return data
                    start = self._clock()  # a reset puts it back
                    while start <= self._clock() < start + _LINE_S:
                        await asyncio.sleep(_POLL_S / 4)
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    @staticmethod
    async def _post(client: httpx.AsyncClient, url: str, text: str) -> None:
        # The answers come over the other connection; the device ignores errors here.
        with contextlib.suppress(httpx.HTTPError, httpx.InvalidURL):
            await client.post(
                url,
                content=text.encode(errors="replace"),
                headers={"Content-Type": "application/json"},
            )
