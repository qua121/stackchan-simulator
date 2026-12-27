"""The device's client for MCP servers with the older HTTP+SSE transport.

It connects to ``http://<host>:<port>/sse`` anew for the list of tools and for each call,
takes the first ``data:`` line for the path to post to, the second for the answer to
``initialize`` and the next one with the word "result" for the answer to its request. The
LLM gets that whole line as the result.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import Any

import httpx

from .. import arduino_json

_log = logging.getLogger(__name__)

MAX_TOOLS = 20
_LINE_S = 0.1  # the device reads one line at a time
# The device waits without end, which here would only look like a broken simulator.
_TIMEOUT_S = 60.0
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


class McpClient:
    """One server; ``connect`` reads its tools."""

    def __init__(self, name: str, host: str, port: int):
        self.name = name
        self._host = host
        self._port = port
        self.connected = False
        self.tools: list[dict] = []  # in the form that the LLM takes for functions
        self._names: list[str] = []

    def has(self, tool: str) -> bool:
        return tool in self._names

    async def connect(self) -> None:
        answer = await self._request({"method": "tools/list", "jsonrpc": "2.0", "id": 1})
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
        self._names = [str(tool.get("name")) for tool in self.tools]

    async def call(self, tool: str, args: Any) -> str:
        """The server's answer as it came; empty if there is no connection."""
        params = {"name": tool, "arguments": args}
        return await self._request(
            {"method": "tools/call", "params": params, "jsonrpc": "2.0", "id": 1}
        )

    async def _request(self, message: dict) -> str:
        try:
            async with asyncio.timeout(_TIMEOUT_S):
                return await self._exchange(message)
        except (OSError, ValueError, asyncio.IncompleteReadError):  # also a timeout
            return ""

    async def _exchange(self, message: dict) -> str:
        reader, writer = await asyncio.open_connection(
            self._host, self._port, limit=2**20
        )
        try:
            writer.write(
                f"GET /sse HTTP/1.1\r\nHost: {self._host}\r\n"
                "Accept: text/event-stream\r\nConnection: keep-alive\r\n\r\n".encode()
            )
            async with httpx.AsyncClient(timeout=_TIMEOUT_S) as client:
                path = await self._next_data(reader)
                url = f"http://{self._host}:{self._port}{path}"
                await self._post(client, url, _INITIALIZE)
                await self._next_data(reader)
                await self._post(client, url, _INITIALIZED)
                await self._post(client, url, message)
                while "result" not in (data := await self._next_data(reader)):
                    pass
                return data
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    @staticmethod
    async def _post(client: httpx.AsyncClient, url: str, message: dict) -> None:
        # The answers come over the other connection; the device ignores errors here.
        with contextlib.suppress(httpx.HTTPError, httpx.InvalidURL):
            await client.post(url, json=message)

    @staticmethod
    async def _next_data(reader: asyncio.StreamReader) -> str:
        while line := await reader.readline():
            text = line.decode(errors="replace")
            if text.startswith("data: "):
                return text[6:].strip()
            await asyncio.sleep(_LINE_S)
        raise asyncio.IncompleteReadError(b"", None)
