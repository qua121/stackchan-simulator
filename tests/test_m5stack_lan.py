"""Tests for the product's direct connection to its app (web/m5stack_lan.py)."""

from __future__ import annotations

import asyncio
import json
import os
import time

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
    for kind in (*range(0x02, 0x07), 0x12, 0x13):
        assert decode(encode(kind, ADDRESS + b"{}", 0, 1), MAC) == (kind, b"{}")
    assert decode(encode(0x07, ADDRESS, 0, 1), MAC) == (0x07, ADDRESS)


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


def test_the_known_kinds() -> None:
    """As in isKnownType and isAddressedType of local_network_protocol.h."""
    known = {kind for kind in range(256) if decode(encode(kind, ADDRESS, 0, 1), MAC)}
    assert known == {*range(0x01, 0x08), *range(0x09, 0x0F), *range(0x10, 0x1C)}
    without_address = {kind for kind in range(256) if decode(encode(kind, b"", 0, 1), MAC)}
    assert known - without_address == {*range(0x02, 0x07), 0x12, 0x13}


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
                    is_sent = True
                    while is_sent:
                        start = time.perf_counter()
                        is_sent = await link.send(DataType.JPEG, picture)
                    assert time.perf_counter() - start == pytest.approx(0.2, abs=0.03)
                    assert not await link.send(DataType.PONG, b"")
                    while not await link.send(DataType.PONG, b""):  # on a new connection
                        await asyncio.sleep(0.01)
            finally:  # else the server would wait for the app forever
                done.set()
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)

    run(scenario())


class Link:
    """The device's side, and an app that listens at ``port``."""

    def __init__(self) -> None:
        self.apps: list = []  # their connections, one after the other
        self.at_app: list[bytes] = []
        self.received: list[tuple[int, bytes]] = []

    async def _receive(self, kind: int, payload: bytes) -> None:
        self.received.append((kind, payload))

    async def _app(self, ws) -> None:
        self.apps.append(ws)
        async for message in ws:
            self.at_app.append(message)

    def play(self, scenario) -> None:
        async def main() -> None:
            self.link = m5stack_lan.LanLink(MAC, "token", self._receive)
            async with serve(self._app, "127.0.0.1", 0) as listening:
                self.port = listening.sockets[0].getsockname()[1]
                running = asyncio.create_task(self.link.run())
                try:
                    await scenario(self)
                finally:
                    running.cancel()
                    await asyncio.gather(running, return_exceptions=True)

        run(main())


def test_an_app_that_does_not_answer_is_tried_every_four_seconds() -> None:
    """It waits for 2 s, and 2 s more until it tries again."""

    async def scenario() -> None:
        times: list[float] = []

        async def silent(reader, writer) -> None:
            times.append(time.perf_counter())
            await reader.read()
            writer.close()

        async def ignore(_kind: int, _payload: bytes) -> None:
            return None

        async with await asyncio.start_server(silent, "127.0.0.1", 0) as listening:
            link = m5stack_lan.LanLink(MAC, "token", ignore)
            running = asyncio.create_task(link.run())
            link.set_endpoint((["127.0.0.1"], listening.sockets[0].getsockname()[1]))
            await asyncio.sleep(9)
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
        assert [t - times[0] for t in times] == pytest.approx([0, 4, 8], abs=0.1)

    run(scenario())


def test_the_first_address_that_works_is_used() -> None:
    async def scenario(link: Link) -> None:
        await asyncio.sleep(9)
        assert link.apps == [] and not await link.link.send(DataType.PONG, b"")
        link.link.set_endpoint((["no address", "[x", "127.0.0.1"], link.port))
        await asyncio.sleep(0.1)
        (app,) = link.apps
        assert app.request.path == "/ws"
        for number in (1, 2):
            assert await link.link.send(DataType.PONG, b"x" * number)
        await asyncio.sleep(0.05)
        session = link.at_app[0][6:14]
        assert link.at_app == [
            encode(DataType.PONG, b"x" * n, int.from_bytes(session, "big"), n) for n in (1, 2)
        ]
        assert session[0] < 0x80
        assert await link.link.send(DataType.JPEG, bytes(m5stack_lan.MAX_PAYLOAD))
        assert not await link.link.send(DataType.JPEG, bytes(m5stack_lan.MAX_PAYLOAD + 1))
        await app.send("SC\x01 a text that is longer than the head of a message")
        await app.send(b"no message")
        await app.send(encode(DataType.TEXT_MESSAGE, b"{}", 0, 1))
        await asyncio.sleep(0.05)
        assert link.received == [(DataType.TEXT_MESSAGE, b"{}")]

    Link().play(scenario)


def test_when_it_connects_again() -> None:
    async def scenario(link: Link) -> None:
        where = ["127.0.0.1", "127.0.0.1"], link.port
        link.link.set_endpoint(where)
        await asyncio.sleep(0.1)
        await link.apps[0].close()
        await asyncio.sleep(1.7)
        assert len(link.apps) == 1  # two seconds after the last attempt
        assert not await link.link.send(DataType.PONG, b"")
        await asyncio.sleep(0.4)
        assert len(link.apps) == 2
        await asyncio.sleep(3)
        await link.apps[1].close()
        await asyncio.sleep(0.1)
        assert len(link.apps) == 3  # at once: the last attempt was long ago
        link.link.set_endpoint((["127.0.0.1"], 1))  # does not end what works
        await asyncio.sleep(3)
        assert await link.link.send(DataType.PONG, b"")
        link.apps[2].transport.abort()
        await asyncio.sleep(5)
        assert len(link.apps) == 3  # nobody at the new address
        link.link.set_endpoint(where)
        await asyncio.sleep(0.1)
        assert len(link.apps) == 4  # at once
        await asyncio.sleep(0.05)
        link.at_app.clear()
        await link.link.send(DataType.PONG, b"")
        await asyncio.sleep(0.05)
        assert link.at_app[0][14:18] == b"\0\0\0\x01"  # counted anew

    Link().play(scenario)


class Both:
    """The device, its server, and an app that it also reaches directly."""

    def __init__(self) -> None:
        self.apps: list = []
        self.at_app: list[bytes] = []
        self.at_server: list = []

    async def _app(self, ws) -> None:
        self.apps.append(ws)
        async for message in ws:
            self.at_app.append(message)

    async def _server(self, ws) -> None:
        port = self._listening.sockets[0].getsockname()[1]
        where = json.dumps({"port": port, "ip": ["127.0.0.1"]}).encode()
        await ws.send(encode_for_server(DataType.APP_LAN_ADDRESS, where))
        async for message in ws:
            self.at_server.append(message)

    async def say(self, *commands: tuple[int, bytes]) -> None:
        for kind, payload in commands:
            await self.apps[-1].send(encode(kind, payload, 0, 1))

    def play(self, scenario) -> None:
        async def ignore(_message: dict) -> None:
            pass

        async def main() -> None:
            self.sim = SimLoop(ignore, profile="m5stack")
            async with (
                serve(self._app, "127.0.0.1", 0) as self._listening,
                serve(self._server, "127.0.0.1", 0) as servers,
            ):
                port = servers.sockets[0].getsockname()[1]
                self.client = RemoteClient(self.sim, f"http://127.0.0.1:{port}")
                running = asyncio.create_task(self.client.run())
                await asyncio.sleep(0.2)
                self.at_server.clear()
                try:
                    await scenario(self)
                finally:
                    running.cancel()
                    await asyncio.gather(running, return_exceptions=True)

        run(main())


def test_commands_that_wait_when_the_app_is_lost_are_dropped() -> None:
    """``markDisconnected`` rejects "already queued controls as soon as the link fails"."""

    async def scenario(both: Both) -> None:
        sim = both.sim
        await both.say((DataType.SET_DEVICE_NAME, b"early"))
        await asyncio.sleep(0.05)
        await both.say((DataType.SET_DEVICE_NAME, b"late"), (DataType.REQUEST_CALL, b"Ann"))
        await both.apps[0].close()
        await asyncio.sleep(0.1)
        assert (sim.memory["device_name"], sim.caller) == ("early", None)
        await asyncio.sleep(2)
        assert len(both.apps) == 2
        await both.say((DataType.SET_DEVICE_NAME, b"again"))
        await asyncio.sleep(0.05)
        assert sim.memory["device_name"] == "again"

    Both().play(scenario)


def test_the_app_shows_that_the_line_is_alive() -> None:
    async def scenario(both: Both) -> None:
        for _ in range(13):
            await both.say((DataType.PING, b""))
            await asyncio.sleep(1)
        assert both.sim.toast == ""  # though the server is silent
        await asyncio.sleep(10)
        assert both.sim.toast == "Heartbeat Timeout"

    Both().play(scenario)


def test_the_server_does_not_get_the_answer_to_a_call_of_the_app() -> None:
    async def scenario(both: Both) -> None:
        await both.say((DataType.REQUEST_CALL, b"Ann"))
        await asyncio.sleep(0.05)
        await both.apps[0].close()
        await asyncio.sleep(0.05)
        await both.client.press(contract.AREA_ACCEPT)
        await asyncio.sleep(0.05)
        assert both.sim.state_message()["call"]["accepted"]
        assert both.at_server == []
        titles = [entry["title"] for entry in both.sim.traffic.entries]
        assert not any("ACCEPT_CALL" in title for title in titles)

    Both().play(scenario)


def test_each_connection_and_each_loss_of_one_counts() -> None:
    async def scenario(link: Link) -> None:
        sessions = []
        link.link.set_endpoint((["127.0.0.1"], link.port))
        for wait_s, before, after in ((0.1, 1, 2), (5, 3, 5)):  # the last time it is back at once
            await asyncio.sleep(wait_s)
            assert link.link.generation == before
            await link.link.send(DataType.PONG, b"")
            await asyncio.sleep(0.1)
            message = link.at_app[-1]
            sessions.append(message[6:14])
            assert message[14:18] == b"\0\0\0\x01"  # counted from 1 in each of them
            await link.apps[-1].close()
            await asyncio.sleep(0.1)
            assert link.link.generation == after
        assert len({bytes(8), *sessions}) == 3

    Link().play(scenario)
