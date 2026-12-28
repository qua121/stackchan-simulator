"""Tests for the client of MCP servers of AI_StackChan_Ex (MCPClient.cpp of the device)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable

import pytest
from virtual_time import run

from stackchan_sim.web.ai_stackchan_ex import mcp_client
from stackchan_sim.web.ai_stackchan_ex.mcp_client import McpClient

pytestmark = pytest.mark.usefixtures("dead_proxy")

_ENDPOINT = "event: endpoint\r\ndata: /messages/?session_id=1\r\n\r\n"


def _event(message: object) -> str:
    text = message if isinstance(message, str) else json.dumps(message, ensure_ascii=False)
    return f"event: message\r\ndata: {text}\r\n\r\n"


def _result(result: object) -> str:
    return _event({"jsonrpc": "2.0", "id": 1, "result": result})


class Server:
    """An MCP server; ``answers`` are what it sends on /sse after each POST."""

    def __init__(self, *answers: str, greeting: str = _ENDPOINT, status: str = "202 Accepted"):
        self.answers = {"initialize": _result({"capabilities": {}})}
        for method, answer in zip(("tools/list", "tools/call"), (*answers, *answers[-1:])):
            self.answers[method] = answer
        self._greeting, self._status = greeting, status
        self.posts: list[tuple[str, dict]] = []  # first line, message
        self.raw: list[str] = []
        self.at: list[float] = []
        self.sse = ""  # the last request for events
        self.open = 0  # connections for events
        self._events: asyncio.StreamWriter | None = None

    async def __call__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while head := (await reader.readuntil(b"\r\n\r\n")).decode():
                if head.startswith("GET"):
                    self.sse, self._events = head, writer
                    self.open += 1
                    writer.write(f"HTTP/1.1 200 OK\r\n\r\n{self._greeting}".encode())
                    await reader.read()  # until the device closes it
                    self.open -= 1
                    return
                headers = dict(
                    line.lower().split(": ", 1) for line in head.splitlines()[1:] if line
                )
                assert headers["content-type"] == "application/json"
                body = (await reader.readexactly(int(headers["content-length"]))).decode()
                self.raw.append(body)
                self.at.append(time.perf_counter())
                message = json.loads(body)
                self.posts.append((head.splitlines()[0], message))
                writer.write(f"HTTP/1.1 {self._status}\r\nContent-Length: 0\r\n\r\n".encode())
                if answer := self.answers.get(message["method"]):
                    self._events.write(answer.encode())
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()


def _use(server: Server, scenario: Callable[[McpClient], Awaitable[None]]) -> None:
    async def main() -> None:
        async with await asyncio.start_server(server, "127.0.0.1", 0) as listening:
            port = listening.sockets[0].getsockname()[1]
            await scenario(McpClient("m", "127.0.0.1", port, time.perf_counter))
            async with asyncio.timeout(30):  # it connects anew each time
                while server.open:  # the end may be on its way
                    await asyncio.sleep(0.1)

    run(main())


def _tools(server: Server) -> list[dict]:
    """The tools that the device takes from ``server``, which it finds connected."""
    found = []

    async def scenario(client: McpClient) -> None:
        await client.connect()
        assert client.connected
        found.extend(client.tools)

    _use(server, scenario)
    return found


def test_the_tools_are_read_in_the_form_for_the_llm() -> None:
    schema = {"type": "object", "properties": {}}
    tool = {"name": "weather", "description": "see inputSchema", "inputSchema": schema,
            "outputSchema": {}, "_meta": {}, "title": "T"}
    server = Server(_result({"tools": [tool]}))
    assert _tools(server) == [
        {"name": "weather", "description": "see parameters", "parameters": schema, "title": "T"}
    ]
    assert server.sse.startswith("GET /sse HTTP/1.1\r\nHost: 127.0.0.1\r\n")
    assert "Accept: text/event-stream\r\n" in server.sse
    assert {line for line, _ in server.posts} == {"POST /messages/?session_id=1 HTTP/1.1"}
    assert [message for _, message in server.posts] == [
        {
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"sampling": {}, "roots": {"listChanged": True}},
                "clientInfo": {"name": "mcp", "version": "0.1.0"},
            },
            "jsonrpc": "2.0",
            "id": 0,
        },
        {"method": "notifications/initialized", "jsonrpc": "2.0"},
        {"method": "tools/list", "jsonrpc": "2.0", "id": 1},
    ]
    # One line each 0.1 s: the rest of the first event, and the name of the second.
    assert server.at[1] - server.at[0] == pytest.approx(0.3, abs=0.03)
    assert server.at[2] - server.at[1] < 0.02


@pytest.mark.parametrize("count, taken", [(0, 0), (20, 20), (21, 20)])
def test_at_most_20_tools_are_taken(count, taken) -> None:
    tools = [{"name": f"t{i}"} for i in range(count)]

    async def scenario(client: McpClient) -> None:
        await client.connect()
        assert client.tools == tools[:taken]
        assert [client.has(tool["name"]) for tool in tools] == [i < taken for i in range(count)]
        assert not client.has("other")

    _use(Server(_result({"tools": tools})), scenario)


def test_a_tool_without_a_name_is_called_null() -> None:
    async def scenario(client: McpClient) -> None:
        await client.connect()
        assert [client.has(name) for name in ("null", "5", "None")] == [True, True, False]

    _use(Server(_result({"tools": [{"description": "x"}, {"name": 5}]})), scenario)


@pytest.mark.parametrize(
    "answer",
    [
        _event('{"result": '),  # no JSON
        _event('["result"]'),
        _event('{"result": null}'),
        _event('{"result": {"tools": null}}'),
        _event('{"result": {"tools": {"a": {}}}}'),
        _event('{"result": {"tools": [1, null, "x"]}}'),
        _event({"error": {"message": "no result"}}),  # the word is enough
    ],
)
def test_an_answer_without_tools_still_counts_as_connected(answer) -> None:
    assert _tools(Server(answer)) == []


def test_only_lines_with_data_count() -> None:
    noise = ": ping\r\n\r\ndata:{\"result\": 1}\r\nretry: 5\r\n" + _event({"method": "x"})
    server = Server(
        noise + _result({"tools": [{"name": "a"}]}),
        greeting=": hello\r\n\r\n" + _ENDPOINT,
        status="500 Internal Server Error",  # is not looked at
    )
    assert [tool["name"] for tool in _tools(server)] == ["a"]


def test_a_call_gives_the_whole_answer() -> None:
    answer = '{"jsonrpc":"2.0", "id":1, "result":{"content":[{"type":"text","text":"25度"}]}}'

    async def scenario(client: McpClient) -> None:
        assert await client.call("weather", {"place": "函館", "days": 2}) == answer

    server = Server("", _event(f" {answer} "))
    _use(server, scenario)
    assert server.raw[-1] == """{
  "method": "tools/call",
  "params": {
    "name": "weather",
    "arguments": {
      "place": "函館",
      "days": 2
    }
  },
  "jsonrpc": "2.0",
  "id": 1
}""".replace("\n", "\r\n")


@pytest.mark.parametrize("host, port", [("127.0.0.1", 1), ("127.0.0.1", 99999), ("a b", 80)])
def test_without_a_server_there_is_no_connection(host, port) -> None:
    async def scenario() -> None:
        client = McpClient("m", host, port, time.perf_counter)
        await client.connect()
        assert (client.connected, client.tools) == (False, [])
        assert await client.call("weather", {}) == ""

    run(scenario())


@pytest.mark.parametrize("greeting", [_ENDPOINT, ""])
def test_a_silent_server_is_given_up(greeting) -> None:
    async def scenario(client: McpClient) -> None:
        # One build waits for ever; the simulator for a minute.
        for limit in (5.0, None):
            client.timeout_s = limit
            start = time.perf_counter()
            await client.connect()
            assert (client.connected, client.tools) == (False, [])
            assert time.perf_counter() - start == pytest.approx(limit or 60, abs=0.05)
            assert await client.call("a", {}) == (mcp_client.TIMED_OUT if limit else "")

    _use(Server("", greeting=greeting), scenario)


def test_a_server_that_hangs_up_is_waited_for() -> None:
    async def hang_up(reader, writer) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 503 x\r\n\r\n")
        writer.close()

    async def main() -> None:
        async with await asyncio.start_server(hang_up, "127.0.0.1", 0) as listening:
            port = listening.sockets[0].getsockname()[1]
            client = McpClient("m", "127.0.0.1", port, time.perf_counter)
            client.timeout_s = 5.0
            start = time.perf_counter()
            assert await client.call("a", {}) == mcp_client.TIMED_OUT
            assert time.perf_counter() - start == pytest.approx(5, abs=0.05)

    run(main())
