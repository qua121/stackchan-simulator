"""Tests for the log of external apps' messages (web/traffic.py)."""

from __future__ import annotations

import asyncio
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.server import serve
from virtual_time import run

from stackchan_sim.web import contract
from stackchan_sim.web.compat import create_compat_app
from stackchan_sim.web.m5stack_remote import DataType, RemoteClient, encode
from stackchan_sim.web.server import create_app
from stackchan_sim.web.simloop import SimLoop
from stackchan_sim.web.traffic import (
    CAPACITY,
    Body,
    LogHttp,
    TrafficLog,
    public_text,
    public_url,
)


async def _noop(_msg: dict) -> None:
    return None


@pytest.fixture
def sim() -> SimLoop:
    return SimLoop(_noop)


def test_http_request_and_response_are_logged(sim) -> None:
    client = TestClient(create_compat_app(sim))
    client.get("/face", params={"expression": "1"})
    client.post("/role_set", content="猫になりきって")
    client.get("/nothing", params={"a": "あ b"})
    face, role, missing = sim.traffic.entries
    assert (face["channel"], face["title"]) == ("http", "GET /face?expression=1")
    assert face["response"] == "OK" and face["ok"]
    assert face["result"].startswith("200、")
    assert role["request"] == "猫になりきって" and "猫になりきって" in role["response"]
    assert missing["title"] == "GET /nothing?a=あ b" and not missing["ok"]


def test_api_keys_are_not_logged(sim) -> None:
    client = TestClient(create_compat_app(sim))
    client.post("/apikey_set", data={"openai": "sk-secret"})
    client.get("/apikey_set", params={"openai": "sk-secret"})  # 404 echoes arguments
    client.get("/apikey_set&openai=sk-secret")
    client.get("/setting", params={"openai": "sk-secret"})
    client.post("/api_set", files={"openai": (None, "sk-secret")})
    client.post("/apikey_set", data={"openai": "sk-secret"})
    client.post("/role_sett")  # 404 lists the arguments of the request before
    client.post("/setkeys", json={"openai": "sk-secret"})
    assert len(sim.traffic.entries) == 8
    assert "sk-secret" not in repr(sim.traffic.entries)


def test_failure_of_the_app_is_logged() -> None:
    async def broken(_scope, _receive, _send) -> None:
        raise RuntimeError("bug")

    log = TrafficLog()
    app = LogHttp(broken, log, "http")
    with pytest.raises(RuntimeError):
        TestClient(app).get("/face")
    (entry,) = log.entries
    assert entry["result"].startswith("500、") and not entry["ok"]


def test_mcp_calls_are_named_and_errors_marked(sim) -> None:
    client = TestClient(create_app(sim))
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    client.post("/mcp", json=call)
    call |= {"method": "tools/call", "params": {"name": "self.robot.fly"}}
    client.post("/mcp", json=call)
    client.get("/healthz")  # the dashboard's own requests are not logged
    listed, called = client.get("/api/traffic.json").json()["entries"]
    assert (listed["channel"], listed["title"]) == ("mcp", "POST /mcp tools/list")
    assert listed["ok"]
    assert called["title"] == "POST /mcp self.robot.fly" and not called["ok"]


def test_unusual_mcp_requests(sim) -> None:
    client = TestClient(create_app(sim))
    client.get("/mcp")  # a client looking for an event stream
    lone = r'{"jsonrpc":"2.0","method":"notifications/x","params":{"name":"\ud800"}}'
    client.post("/mcp", content=lone)
    client.post("/mcp", content="[1]")
    long_name = "x" * 5000
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
    client.post("/mcp", json=call | {"params": {"a": long_name, "name": long_name}})
    stream, surrogate, invalid, unknown = client.get("/api/traffic.json").json()[
        "entries"
    ]
    assert stream["ok"] and surrogate["title"].endswith("?")
    assert not invalid["ok"] and not unknown["ok"]
    assert "全 " in unknown["request"]


def test_other_sites_cannot_open_the_dashboard_socket(sim) -> None:
    client = TestClient(create_app(sim))
    for origin in ("http://testserver", "http://localhost:3000"):
        with client.websocket_connect("/ws", headers={"origin": origin}) as ws:
            assert ws.receive_json()["type"] == contract.MSG_STATE
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers={"origin": "http://evil.example"}):
            pass


def test_remote_control_messages_are_logged(sim) -> None:
    async def scenario() -> None:
        done = asyncio.Event()

        async def server(ws) -> None:
            await ws.recv()
            for message in (
                encode(DataType.PING),
                encode(DataType.CONTROL_MOTION, b'{"yawServo":{"angle":100}}'),
                encode(DataType.JPEG, b"\xff\xd8\xff"),
                encode(DataType.GET_DEVICE_NAME),
            ):
                await ws.send(message)
            await ws.recv()  # pong
            await ws.recv()  # name
            done.set()

        async with serve(server, "127.0.0.1", 0) as running:
            port = running.sockets[0].getsockname()[1]
            task = asyncio.create_task(RemoteClient(sim, f"http://127.0.0.1:{port}").run())
            await asyncio.wait_for(done.wait(), 5)
            task.cancel()

    run(scenario())
    connected, motion, picture, name = sim.traffic.entries[:4]
    assert connected["title"] == "サーバーに接続しました"
    assert motion["title"] == "0x04 CONTROL_MOTION"
    assert motion["request"] == '{"yawServo":{"angle":100}}'
    assert "3 バイト" in picture["request"]
    assert name["response"] == "StackChan"


def test_dashboard_gets_the_log_then_new_entries() -> None:
    app = create_app()
    log = app.state.sim.traffic
    log.add("http", "before")

    def next_traffic(ws) -> dict:
        while (msg := ws.receive_json())["type"] != contract.MSG_TRAFFIC:
            pass
        return msg

    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        first = next_traffic(ws)
        assert first["all"] and [e["title"] for e in first["entries"]] == ["before"]
        log.add("http", "after")
        titles: list[str] = []
        while "after" not in titles:
            msg = next_traffic(ws)
            assert not msg["all"]
            titles += [e["title"] for e in msg["entries"]]
        ws.send_json({"type": contract.MSG_CLEAR_TRAFFIC})
        assert next_traffic(ws) == contract.traffic_message([], everything=True)
        assert log.entries == []


def test_size_is_limited() -> None:
    log = TrafficLog()
    for i in range(CAPACITY + 5):
        log.add("http", str(i))
    assert len(log.entries) == CAPACITY and log.entries[0]["title"] == "5"
    assert str(Body("あ".encode() * 2000)) == "あ" * 1333 + "…（全 6000 バイト）"


@pytest.mark.parametrize(
    "url, shown",
    [
        ("http://us:pw@h:1/v1?key=k#f", "http://h:1/v1?***"),
        ("http://h/v1", "http://h/v1"),
        ("127.0.0.1:8080/v1", "127.0.0.1:8080/v1"),
        ("us:pw@h:1/v1", "***"),
        ("http:/us:pw@h/v1", "***"),
        ("http://us:p/w@h/v1", "***"),
        ("http://us:p#w@h/v1", "***"),
        ("http://us:p?w@h/v1", "***"),
        ("http://[", "***"),
    ],
)
def test_urls_without_secrets(url, shown) -> None:
    assert public_url(url) == shown
    if "://" in url:
        assert public_text(f"for url '{url}' (x)") == f"for url '{shown}' (x)"
    assert public_text(f"{url} isn't valid", url) == f"{shown} isn't valid"


@pytest.mark.parametrize("messages, answers_first, result, ok", [
    (["http.request", "http.disconnect"], False, "応答の前に相手が切断", False),
    (["http.request", "http.disconnect", "http.request"], False, "応答の前に相手が切断", False),
    (["http.request", "http.disconnect"], True, "200、", True),  # it has its answer
    (["http.request"], False, "200、", True),
])
def test_a_client_that_leaves_before_the_answer(messages, answers_first, result, ok) -> None:
    async def app(_scope, receive, send) -> None:
        if answers_first:
            await send({"type": "http.response.start", "status": 200, "headers": []})
        for _ in messages:
            await receive()
        if not answers_first:
            await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def scenario() -> None:
        left = iter(messages)

        async def receive() -> dict:
            return {"type": next(left)}

        scope = {"type": "http", "method": "GET", "path": "/x", "query_string": b""}
        await LogHttp(app, log, "http")(scope, receive, _noop)

    log = TrafficLog()
    run(scenario())
    (entry,) = log.entries
    assert entry["result"].startswith(result) and entry["ok"] == ok


def _logged(path: str = "/x", request: bytes = b"", response: bytes = b"", seconds=0.0, **scope) -> dict:
    """The entry of a request whose answer takes some time."""

    async def app(_scope, receive, send) -> None:
        await receive()
        await asyncio.sleep(seconds)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": response})

    async def scenario() -> None:
        async def receive() -> dict:
            return {"type": "http.request", "body": request}

        whole = {"type": "http", "method": "POST", "path": path, "query_string": b"", **scope}
        await LogHttp(app, log, "http")(whole, receive, _noop)

    log = TrafficLog()
    run(scenario())
    (entry,) = log.entries
    return entry


@pytest.mark.parametrize("secret", [
    {"request": b'{"apikey": "sk-secret"}'}, {"response": b'{"apikey": "sk-secret"}'},
    {"path": "/config", "request": b"sk-secret"}, {"query_string": b"openai=sk-secret"},
])
def test_a_key_in_any_one_place_is_enough_to_log_nothing(secret: dict) -> None:
    assert "sk-secret" not in str(_logged(**secret))


def test_the_time_that_an_answer_takes() -> None:
    assert _logged(seconds=1.5)["result"] == "200、1500 ms"


def test_a_request_that_the_device_drops_has_failed() -> None:
    entry = _logged(**{"device.dropped": True})
    assert "切断" in entry["result"] and not entry["ok"]


def test_when_an_entry_began() -> None:
    log = TrafficLog()
    before = time.time()
    log.add("http", "a")
    log.add("http", "b", started=5.0)
    assert before <= log.entries[0]["time"] <= time.time()
    assert log.entries[1]["time"] == 5.0


def test_how_much_of_a_body_is_kept() -> None:
    assert str(Body(b"a" * 4000)) == "a" * 4000
    assert str(Body(b"a" * 4001)) == "a" * 4000 + "…（全 4001 バイト）"
    body = Body(b"a" * 150_000)
    body.add(b"b" * 150_000)
    body.add(b"c")
    assert body.text == "a" * 150_000 + "b" * 50_000
    assert "全 300001 バイト" in str(body)


def test_a_text_without_an_address_stays() -> None:
    assert public_text("つながりません") == "つながりません"
