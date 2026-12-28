"""Tests for the product's direct connection to its app (web/m5stack_lan.py)."""

from __future__ import annotations

import asyncio
import json
import os

import pytest
from websockets.asyncio.server import serve
from virtual_time import run

from stackchan_sim.web import contract, m5stack_lan
from stackchan_sim.web.m5stack_lan import decode, encode, parse_endpoint
from stackchan_sim.web.m5stack_remote import DataType, RemoteClient
from stackchan_sim.web.m5stack_remote import encode as encode_for_server
from stackchan_sim.web.simloop import SimLoop

MAC = "aa:bb:cc:00:11:22"
ADDRESS = b"AABBCC001122"


def test_message_format() -> None:
    message = encode(0x11, b"hi", session=258, sequence=3)
    assert message.hex() == "534301110000" + "0000000000000102" + "00000003" + "0002" + "6869"
    assert decode(message, MAC) == (0x11, b"hi")
    assert decode(encode(0x04, ADDRESS + b"{}", 0, 1), MAC) == (0x04, b"{}")


@pytest.mark.parametrize(
    "message",
    [
        b"",
        encode(0x10, b"", 0, 1)[:-1],
        encode(0x10, b"", 0, 1) + b"more",
        b"XX" + encode(0x10, b"", 0, 1)[2:],
        encode(0x08, b"", 0, 1),
        encode(0x04, b"{}", 0, 1),
        encode(0x04, b"000000000000{}", 0, 1),
    ],
)
def test_other_messages_are_ignored(message: bytes) -> None:
    assert decode(message, MAC) is None


def test_endpoint() -> None:
    good = {"path": "/ws", "ip": ["", "10.0.0.3"], "port": 45678}
    assert parse_endpoint(json.dumps(good).encode()) == (["10.0.0.3"], 45678)
    bad = ({"port": 0}, {"port": 70000}, {"port": "1"}, {"ip": []}, {"ip": [1]}, {"ip": "x"})
    for change in bad:
        assert parse_endpoint(json.dumps(good | change).encode()) is None
    assert parse_endpoint(b"[]") is parse_endpoint(b"{") is None


def test_calls_are_answered_where_they_came_from(monkeypatch) -> None:
    monkeypatch.setattr(m5stack_lan, "_RETRY_S", 0.05)

    async def noop(_message: dict) -> None:
        return None

    async def scenario() -> None:
        sim = SimLoop(noop, profile="m5stack")
        from_app: asyncio.Queue = asyncio.Queue()
        to_app: asyncio.Queue = asyncio.Queue()
        at_server: list = []

        async def app(ws) -> None:
            to_app.put_nowait(ws)
            async for message in ws:
                from_app.put_nowait(message)

        async def server(ws) -> None:
            port = apps.sockets[0].getsockname()[1]
            where = json.dumps({"port": port, "ip": ["127.0.0.1"]}).encode()
            await ws.send(encode_for_server(DataType.APP_LAN_ADDRESS, where))
            async for message in ws:
                at_server.append(message)

        async with (
            serve(app, "127.0.0.1", 0) as apps,
            serve(server, "127.0.0.1", 0) as servers,
        ):
            url = f"http://127.0.0.1:{servers.sockets[0].getsockname()[1]}"
            client = RemoteClient(sim, url, lambda: "secret")
            running = asyncio.create_task(client.run())
            ws = await asyncio.wait_for(to_app.get(), 5)
            assert ws.request.headers["Authorization"] == "hi-stack-chan"
            await ws.send(encode(DataType.REQUEST_CALL, b"Kua", 0, 1))
            await ws.send(encode(DataType.PING, b"", 0, 2))
            assert decode(await asyncio.wait_for(from_app.get(), 5), MAC)[0] == DataType.PONG
            await client.press(contract.AREA_DECLINE)
            message = await asyncio.wait_for(from_app.get(), 5)
            assert message[3] == DataType.DECLINE_CALL and message[14:18] == b"\0\0\0\x02"
            await ws.close()
            await asyncio.wait_for(to_app.get(), 5)  # it connects again
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
        assert at_server == ['{"type":"hello", "msg":"Hello from StackChan!"}']

    run(scenario())


def test_an_app_that_stops_reading_is_given_up() -> None:
    async def scenario() -> None:
        done = asyncio.Event()

        async def app(ws) -> None:
            ws.transport.pause_reading()
            await done.wait()
            ws.transport.abort()

        async def ignore(_kind: int, _payload: bytes) -> None:
            return None

        picture = os.urandom(m5stack_lan.MAX_PAYLOAD)  # does not get smaller on the way
        async with serve(app, "127.0.0.1", 0) as listening:
            link = m5stack_lan.LanLink(MAC, "token", ignore)
            running = asyncio.create_task(link.run())
            link.set_endpoint((["127.0.0.1"], listening.sockets[0].getsockname()[1]))
            try:
                async with asyncio.timeout(10):
                    while not await link.send(DataType.PONG, b""):
                        await asyncio.sleep(0.01)
                    while await link.send(DataType.JPEG, picture):
                        pass
            finally:  # else the server would wait for the app forever
                done.set()
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)

    run(scenario())
