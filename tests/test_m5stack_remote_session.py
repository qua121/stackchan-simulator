"""Remote control of the product, seen from its server. Expected: the official firmware
(``hal_ws_avatar.cpp``, ``app_avatar.cpp``, ``ws_call.cpp`` and ``speaking.h``)."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Awaitable, Callable

import pytest
from virtual_time import run
from websockets.asyncio.server import ServerConnection, serve

from stackchan_sim.m5stack_motion import read_head
from stackchan_sim.web import contract, m5stack_remote
from stackchan_sim.web.m5stack_remote import DataType, RemoteClient, encode
from stackchan_sim.web.simloop import SimLoop

pytestmark = pytest.mark.usefixtures("dead_proxy")

FACE, TOAST = contract.AREA_FACE, contract.AREA_TOAST
ACCEPT, DECLINE, END = contract.AREA_ACCEPT, contract.AREA_DECLINE, contract.AREA_END_CALL
MAX_MESSAGE = 256 * 1024


class App:
    """Stands in for the direct connection to the app."""

    def __init__(self) -> None:
        self.is_connected = False
        self.generation = 0
        self.got: list[tuple[int, bytes]] = []

    async def run(self) -> None:
        pass

    async def send(self, kind: int, payload: bytes) -> bool:
        if self.is_connected:
            self.got.append((kind, payload))
        return self.is_connected


class Remote:
    """The device, its server and what that gets."""

    def __init__(self) -> None:
        self.lines: list[ServerConnection] = []
        self.got: list[tuple[float, bytes | str]] = []
        self.app = App()
        self.pages: list[dict] = []  # the states that the dashboard's pages were told

    async def _serve(self, line: ServerConnection) -> None:
        self.lines.append(line)
        async for message in line:
            self.got.append((time.perf_counter(), message))

    @property
    def messages(self) -> list[bytes | str]:
        return [message for _, message in self.got]

    @property
    def shown(self) -> dict:
        return self.sim.state_message()

    @property
    def log(self) -> list:
        return [e for e in self.sim.traffic.entries if e["channel"] == "remote"]

    async def send(self, kind: int, content: object = b"") -> None:
        payload = content if isinstance(content, bytes) else json.dumps(content).encode()
        await self.send_raw(encode(kind, payload))

    async def send_raw(self, message: bytes | str) -> None:
        await self.lines[-1].send(message)
        await asyncio.sleep(0.05)

    async def _main(self, scenario: Callable[[Remote], Awaitable[None]]) -> None:
        async def tell(message: dict) -> None:
            if message["type"] == contract.MSG_STATE:
                self.pages.append(message)

        self.sim = SimLoop(tell, profile="m5stack")
        async with serve(self._serve, "127.0.0.1", 0, max_size=None) as server:
            port = server.sockets[0].getsockname()[1]
            self.client = RemoteClient(self.sim, f"http://127.0.0.1:{port}")
            self.client._lan = self.app
            running = asyncio.create_task(self.client.run())
            await asyncio.sleep(0.1)
            assert self.messages == ['{"type":"hello", "msg":"Hello from StackChan!"}']
            self.got.clear()
            try:
                await scenario(self)
            finally:
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)

    def play(self, scenario: Callable[[Remote], Awaitable[None]]) -> None:
        run(self._main(scenario))


# -- values at their limits ---------------------------------------------------------- #
@pytest.mark.parametrize("servo, goal, spring", [
    ({"angle": 2**31 - 1}, 1280, (170, 26)),
    ({"angle": -(2**31)}, -1280, (170, 26)),
    ({"angle": 100, "spring": {"stiffness": -1, "damping": -1}}, 100, (0, 0)),
    ({"angle": 100, "spring": {"stiffness": 0}}, 100, (0, 26)),
    ({"angle": 100, "spring": {"stiffness": 1e9, "damping": 1e9}}, 100, (10_000, 10_000)),
    ({"angle": 100, "spring": {"stiffness": True, "damping": "9"}}, 100, (170, 26)),
    ({"angle": 100, "spring": "x"}, 100, (170, 26)),
])
def test_a_move_at_its_limits(servo: dict, goal: float, spring: tuple) -> None:
    async def scenario(remote: Remote) -> None:
        await remote.send(DataType.CONTROL_MOTION, {"yawServo": servo})
        yaw = remote.sim._motion.yaw
        assert (yaw.goal, tuple(yaw._spring.options)) == (goal, spring)

    Remote().play(scenario)


@pytest.mark.parametrize("name, answer", [
    (b"", b""), (b"\xff\xfe", "\ufffd\ufffd".encode()), (b"a\0b", b"a"), ("ねこ".encode(),) * 2,
])
def test_unusual_names_of_the_device(name: bytes, answer: bytes) -> None:
    async def scenario(remote: Remote) -> None:
        await remote.send(DataType.SET_DEVICE_NAME, name)
        await remote.send(DataType.GET_DEVICE_NAME)
        assert remote.messages == [encode(DataType.GET_DEVICE_NAME, answer)]

    Remote().play(scenario)


def test_a_caller_without_a_name_rings_too() -> None:
    async def scenario(remote: Remote) -> None:
        await remote.send(DataType.REQUEST_CALL)
        assert remote.shown["call"] == {"caller": "", "accepted": False, "elapsed_s": 0.0}
        await remote.client.press(ACCEPT)
        assert remote.shown["call"]["accepted"]

    Remote().play(scenario)


# -- the connection ------------------------------------------------------------------ #
def test_a_lost_connection_is_made_again() -> None:
    async def scenario(remote: Remote) -> None:
        await remote.lines[0].close()
        await asyncio.sleep(4.5)
        assert len(remote.lines) == 1  # five seconds after the last attempt
        await asyncio.sleep(0.6)
        assert len(remote.lines) == 2
        await asyncio.sleep(10)
        assert len(remote.lines) == 2
        await remote.lines[1].close()
        await asyncio.sleep(0.4)
        assert len(remote.lines) == 3  # that was long ago
        results = [entry["ok"] for entry in remote.log]
        assert results == [True, False, True, False, True]

    Remote().play(scenario)


def test_a_server_that_is_not_there(server_log) -> None:
    async def scenario() -> None:
        async def noop(_message: dict) -> None:
            pass

        for url in ("http://127.0.0.1:1", "nonsense"):
            sim = SimLoop(noop, profile="m5stack")
            running = asyncio.create_task(RemoteClient(sim, url).run())
            await asyncio.sleep(22)
            assert len(sim.traffic.entries) == 1  # not one for each attempt
            assert not sim.traffic.entries[0]["ok"]
            assert sim.toast == ""
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)

    run(scenario())
    assert server_log.text.count("接続が切れています") == 10


def test_silence_of_the_server() -> None:
    async def scenario(remote: Remote) -> None:
        await asyncio.sleep(9.8)
        assert remote.shown["toast"] == ""
        await remote.send_raw("text counts as well")
        await asyncio.sleep(9.8)
        assert remote.shown["toast"] == ""
        await asyncio.sleep(0.3)
        assert remote.shown["toast"] == "Heartbeat Timeout"
        await remote.client.press(TOAST)
        assert remote.shown["toast"] == ""
        await asyncio.sleep(9.5)
        assert remote.shown["toast"] == ""
        await asyncio.sleep(0.6)
        assert remote.shown["toast"] == "Heartbeat Timeout"  # said again
        await remote.send(DataType.PING)
        for _ in range(11):  # the end of the first one does not take the second one away
            assert remote.shown["toast"] == "Heartbeat Timeout"
            await remote.send(DataType.PING)
            await asyncio.sleep(0.95)
        await remote.send(DataType.PING)
        await asyncio.sleep(1)
        assert remote.shown["toast"] == ""

    Remote().play(scenario)


# -- messages ---------------------------------------------------------------------------- #
@pytest.mark.parametrize("size, arrives", [(MAX_MESSAGE, True), (MAX_MESSAGE + 1, False)])
def test_the_longest_message(size: int, arrives: bool) -> None:
    async def scenario(remote: Remote) -> None:
        await remote.send(DataType.SET_DEVICE_NAME, b"new\0" + bytes(size - 9))
        name = remote.sim.memory["device_name"]
        assert name == ("new" if arrives else "StackChan")

    Remote().play(scenario)


def test_the_queue(server_log) -> None:
    async def scenario() -> None:
        async def noop(_message: dict) -> None:
            pass

        client = RemoteClient(SimLoop(noop, profile="m5stack"), "http://127.0.0.1:1")
        client._put(b"a" * (MAX_MESSAGE - 1), False)
        client._put(b"bc", False)  # together too long
        client._put(b"d", True)
        assert [(len(data), during) for data, during in client._queue] == [
            (MAX_MESSAGE - 1, None), (1, client._lan.generation),
        ]
        client._queue.clear()
        for i in range(20):
            client._put(b"%d" % i, False)
        assert [data for data, _ in client._queue] == [b"%d" % i for i in range(16)]

    run(scenario())
    assert server_log.text.count("捨てました") == 5


def test_messages_without_a_header() -> None:
    async def scenario(remote: Remote) -> None:
        await remote.send_raw(b"")
        for kind in range(256):
            await remote.send_raw(bytes([kind]))
            await remote.send_raw(bytes([kind, 0, 0, 0]))
        assert [m for m in remote.messages if m[:1] != b"\x02"] == [
            *["camera stream started"] * 2, *["camera stream stopped"] * 2,
            *[encode(DataType.GET_DEVICE_NAME, b"StackChan")] * 2,
            *[encode(DataType.PONG)] * 2,
        ]
        assert remote.shown["call"] is None and remote.sim.speech_text == ""
        assert remote.sim.memory["device_name"] == "StackChan"

    Remote().play(scenario)


def test_what_is_logged(monkeypatch, server_log) -> None:
    async def scenario(remote: Remote) -> None:
        remote.sim.traffic.clear()
        await remote.send(DataType.PING)
        assert remote.log == []
        await remote.send(0x99, b"x")
        await remote.send(DataType.GET_DEVICE_NAME)
        await remote.send(DataType.DANCE, b"{")

        def fail(_content: object) -> None:
            raise RuntimeError("bad")

        monkeypatch.setattr(remote.client._control, "move_face", fail)
        await remote.send(DataType.CONTROL_AVATAR, {})
        await remote.client._receive_from_app(DataType.STOP_CAMERA, b"")
        await asyncio.sleep(0.05)
        unknown, name, dance, face, camera = remote.log
        assert "0x99 不明な種類" in unknown.values() and unknown["ok"]
        assert "0x0e GET_DEVICE_NAME" in name.values()
        assert "StackChan" in str(name["response"])
        assert "0x14 DANCE" in dance.values()
        assert "0x03 CONTROL_AVATAR" in face.values() and not face["ok"]
        assert "処理できませんでした" in face.values()
        assert "0x06 STOP_CAMERA (LAN)" in camera.values()
        await remote.send(DataType.PING)
        assert remote.messages[-1] == encode(DataType.PONG)

    Remote().play(scenario)
    assert "RuntimeError: bad" in server_log.text
    assert "種類 0x14" in server_log.text


def test_a_motion_that_cannot_be_read_still_counts() -> None:
    async def scenario(remote: Remote) -> None:
        control = remote.client._control
        await remote.send(DataType.CONTROL_MOTION, b"{")
        assert control.sync_angle
        await asyncio.sleep(1.9)
        await remote.send(DataType.CONTROL_MOTION, {})
        assert not control.sync_angle
        await asyncio.sleep(1.5)
        await remote.send(DataType.CONTROL_AVATAR, b"{")
        await asyncio.sleep(0.6)
        await remote.send(DataType.CONTROL_MOTION, {})
        assert control.sync_angle

    Remote().play(scenario)


def test_the_address_of_the_app() -> None:
    async def scenario(remote: Remote) -> None:
        given = []
        remote.app.set_endpoint = given.append
        await remote.send(DataType.APP_LAN_ADDRESS, {"port": 5, "ip": ["10.0.0.1"]})
        await remote.send(DataType.APP_LAN_ADDRESS, {"port": 5, "ip": []})
        await remote.send(DataType.APP_LAN_ADDRESS, b"")
        assert given == [(["10.0.0.1"], 5)]

    Remote().play(scenario)


# -- calls --------------------------------------------------------------------------------- #
@pytest.mark.parametrize("over_lan", [False, True])
def test_the_buttons_of_a_call(over_lan: bool) -> None:
    async def scenario(remote: Remote) -> None:
        remote.app.is_connected = True

        async def ring() -> None:
            remote.sim.speech_text = "text"
            if over_lan:
                await remote.client._receive_from_app(DataType.REQUEST_CALL, b"Ann")
                await asyncio.sleep(0.05)
            else:
                await remote.send(DataType.REQUEST_CALL, b"Ann")
            assert remote.sim.speech_text == ""
            assert remote.shown["call"]["caller"] == "Ann"

        await remote.client.press(ACCEPT)
        await ring()
        remote.sim.speech_text = "text"
        await remote.client.press(DECLINE)
        assert (remote.shown["call"], remote.sim.speech_text) == (None, "")
        await ring()
        await remote.client.press(FACE)
        remote.sim._t += 5  # an answered call counts from the answer
        remote.sim.speech_text = "text"
        await remote.client.press(ACCEPT)
        assert remote.shown["call"]["elapsed_s"] == 0
        assert remote.sim.speech_text == ""
        remote.sim._t += 5
        assert remote.shown["call"]["elapsed_s"] == 5
        remote.sim.speech_text = "text"
        await remote.client.press(END)
        await remote.client.press(END)
        assert (remote.shown["call"], remote.sim.speech_text) == (None, "text")
        await asyncio.sleep(0.05)
        kinds = [DataType.DECLINE_CALL, DataType.ACCEPT_CALL, DataType.END_CALL]
        if over_lan:
            assert remote.app.got == [(kind, b"") for kind in kinds]
            assert remote.messages == []
        else:
            assert remote.messages == [encode(kind) for kind in kinds]
            assert remote.app.got == []
        sent = [entry for entry in remote.log if "本体から送信" in str(entry["response"])]
        assert len(sent) == 3

    Remote().play(scenario)


def test_the_caller_can_end_the_call() -> None:
    async def scenario(remote: Remote) -> None:
        remote.sim.speech_text = "text"
        await remote.send(DataType.END_CALL)
        assert remote.sim.speech_text == "text"  # there was no call
        await remote.send(DataType.REQUEST_CALL, b"Ann")
        await remote.client.press(ACCEPT)
        remote.sim.speech_text = "text"
        await remote.send(DataType.END_CALL)
        assert (remote.shown["call"], remote.sim.speech_text) == (None, "")
        assert remote.messages == [encode(DataType.ACCEPT_CALL)]

    Remote().play(scenario)


def test_half_a_call_changes_nothing() -> None:
    async def scenario(remote: Remote) -> None:
        remote.app.is_connected = True
        await remote.send(DataType.REQUEST_CALL, b"Ann")
        remote.client._put(b"\x09", True)  # from the app itself
        await asyncio.sleep(0.05)
        await remote.client.press(ACCEPT)
        await asyncio.sleep(0.05)
        assert remote.messages == [encode(DataType.ACCEPT_CALL)]
        assert remote.app.got == []

    Remote().play(scenario)


def test_an_answer_without_a_connection() -> None:
    async def scenario(remote: Remote) -> None:
        await remote.send(DataType.REQUEST_CALL, b"Ann")
        await remote.lines[0].close()
        await asyncio.sleep(0.05)
        await remote.client.press(ACCEPT)
        assert remote.shown["call"]["accepted"]
        assert "本体から送信" not in str(remote.log)

    Remote().play(scenario)


# -- pictures ---------------------------------------------------------------------------------- #
def test_the_pace_of_the_camera() -> None:
    async def scenario(remote: Remote) -> None:
        async def gaps() -> list[float]:
            await asyncio.sleep(1)
            remote.got.clear()
            await asyncio.sleep(3)
            times = [when for when, m in remote.got if m[0] == DataType.JPEG]
            return [later - earlier for earlier, later in zip(times, times[1:])]

        await remote.send(DataType.START_CAMERA)
        fast = await gaps()
        assert len(fast) > 6 and fast == pytest.approx([0.36] * len(fast), abs=0.02)
        await remote.send(DataType.VIDEO_MODE_ON)
        assert remote.shown["video_shown"]
        slow = await gaps()
        assert len(slow) > 2 and slow == pytest.approx([0.71] * len(slow), abs=0.02)
        await remote.send(DataType.VIDEO_MODE_OFF)
        assert not remote.shown["video_shown"]
        assert await gaps() == pytest.approx(fast, abs=0.02)
        await remote.lines[-1].close()
        await asyncio.sleep(5)
        assert await gaps() != []  # it goes on over a new connection
        remote.app.is_connected = True  # which is preferred
        await asyncio.sleep(0.4)
        remote.got.clear()
        await asyncio.sleep(1)
        assert remote.got == []
        assert remote.app.got[-1][0] == DataType.JPEG
        await remote.send(DataType.STOP_CAMERA)
        remote.app.got.clear()
        await asyncio.sleep(1)
        assert remote.app.got == []

    Remote().play(scenario)


def test_the_app_gets_no_text() -> None:
    async def scenario(remote: Remote) -> None:
        remote.app.is_connected = True
        for kind in (DataType.START_CAMERA, DataType.STOP_CAMERA, DataType.GET_DEVICE_NAME):
            await remote.client._receive_from_app(kind, b"")
        await asyncio.sleep(0.05)
        assert remote.app.got == [(DataType.GET_DEVICE_NAME, b"StackChan")]
        assert remote.messages == []

    Remote().play(scenario)


# -- texts and dances -------------------------------------------------------------------------- #
@pytest.mark.parametrize("content, bubble, face", [
    ({"name": "Ann", "content": "say\thello"}, "Ann says: say\thello", "happy"),
    ({"name": "Ann", "content": "I LOVE\nit"}, "Ann says: I LOVE\nit", "happy"),
    ({"name": "Ann", "content": "hi, lovely"}, "Ann says: hi, lovely", "neutral"),
    ({"content": "x"}, " says: x", "neutral"),
    ({"name": 1, "content": None}, " says: ", "neutral"),
    ([], " says: ", "neutral"),
])
def test_a_text(content: object, bubble: str, face: str) -> None:
    async def scenario(remote: Remote) -> None:
        await remote.send(DataType.TEXT_MESSAGE, content)
        assert remote.sim.speech_text == bubble
        assert contract.EXPRESSION_BY_INDEX[remote.sim.expression] == face
        assert remote.sim.avatar.talkers == 1
        await asyncio.sleep(1.85)
        assert contract.EXPRESSION_BY_INDEX[remote.sim.expression] == face
        assert remote.sim.avatar.talkers == 1
        await asyncio.sleep(0.2)
        assert contract.EXPRESSION_BY_INDEX[remote.sim.expression] == "neutral"
        assert remote.sim.avatar.talkers == 0
        await asyncio.sleep(3.8)
        assert remote.sim.speech_text == bubble
        await asyncio.sleep(0.2)
        assert remote.sim.speech_text == ""

    Remote().play(scenario)


def test_the_head_moves_a_little_with_a_text(monkeypatch) -> None:
    async def scenario() -> None:
        async def noop(_message: dict) -> None:
            pass

        sim = SimLoop(noop, profile="m5stack")
        client = RemoteClient(sim, "http://127.0.0.1:1")
        moves = []
        monkeypatch.setattr(
            client._control, "turn",
            lambda yaw, pitch, spring: moves.append((time.perf_counter() - start, yaw, pitch)),
        )
        yaw, pitch = read_head(*sim.head_pose())
        for _ in range(100):
            start = time.perf_counter()
            await client._speak()
        assert len(moves) == 100
        times = [when for when, *_ in moves]
        assert 1 <= min(times) < 1.1 and 1.9 < max(times) <= 2
        nods = [y - pitch for _, x, y in moves if x == yaw]
        turns = [(x - yaw, y - pitch) for _, x, y in moves if x != yaw]
        assert len(nods) > 20 and len(turns) > 20
        assert -20 <= min(nods) < -10 and 40 < max(nods) <= 50
        assert -40 <= min(turns)[0] < -30 and 30 < max(turns)[0] <= 40
        assert 10 < max(abs(y) for _, y in turns) <= 20
        sim.turn_head(500, None, (100.0, 20.0))
        assert sim.head_is_moving
        await client._speak()
        assert len(moves) == 100  # not while it moves

    run(scenario())


def test_a_press_ends_a_dance() -> None:
    async def scenario(remote: Remote) -> None:
        def step(angle: int, duration: object) -> dict:
            return {"yawServo": {"angle": angle, "speed": 500}, "durationMs": duration}

        def goal() -> int:
            return round(remote.sim._motion.yaw.goal)

        dance = [step(100, 500), step(200, 500)]
        await remote.client.press(FACE)  # there is none
        await remote.send(DataType.DANCE, dance)
        await remote.client.press(FACE)
        await asyncio.sleep(1)
        assert goal() == 100
        await remote.send(DataType.DANCE, dance)
        await remote.send(DataType.REQUEST_CALL, b"Ann")
        await remote.client.press(FACE)  # the call covers it
        assert goal() == 100
        await asyncio.sleep(0.4)
        assert goal() == 100
        await asyncio.sleep(0.03)
        assert goal() == 200
        for duration in (-5, "500", None, 1e3):  # these are no time to wait
            await remote.send(DataType.DANCE, [step(100, duration), step(300, 0)])
            assert goal() == 300
        await remote.send(DataType.DANCE, [5, step(100, 0)])
        assert goal() == 100
        for bad in ({}, [], "x", 5):
            await remote.send(DataType.DANCE, bad)
        assert goal() == 100

    Remote().play(scenario)


def test_a_server_that_does_not_read_is_waited_for_for_a_second() -> None:
    async def scenario(remote: Remote) -> None:
        remote.lines[-1].transport.pause_reading()
        noise, is_sent = os.urandom(1024 * 1024), True  # does not get smaller on the way
        while is_sent:
            start = time.perf_counter()
            is_sent = await remote.client._send_to_server(noise)
        assert time.perf_counter() - start == pytest.approx(1, abs=0.05)
        await asyncio.sleep(6)
        assert len(remote.lines) == 2  # that connection was given up
        remote.lines[0].transport.abort()

    Remote().play(scenario)


def test_the_pages_are_told_about_calls_and_notices() -> None:
    async def scenario(remote: Remote) -> None:
        def told(*names: str) -> list[tuple]:
            pages, remote.pages = remote.pages, []
            return [tuple(page[name] for name in names) for page in pages]

        def calls() -> list[bool | None]:
            return [call and call["accepted"] for (call,) in told("call")]

        accepted = remote.sim.state_message
        await remote.send(DataType.REQUEST_CALL, b"Ann")
        assert [call["caller"] for (call,) in told("call")] == ["Ann"]
        await remote.client.press(ACCEPT)
        assert len(told("call")) == 1 and accepted()["call"]["elapsed_s"] is not None
        await remote.client.press(END)
        await asyncio.sleep(0.01)
        assert told("call") == [(None,)]
        await remote.send(DataType.VIDEO_MODE_ON)
        assert told("video_shown")[-1] == (True,)
        for _ in range(3):
            await remote.send(DataType.PING)
            await asyncio.sleep(3)
        told("toast")
        await asyncio.sleep(10)
        assert told("toast") == [("Heartbeat Timeout",)]
        for _ in range(6):
            await remote.send(DataType.PING)
            await asyncio.sleep(3)
        assert told("toast") == [("",)]
        await remote.client.press(TOAST)
        assert told("toast")[-1] == ("",)

    Remote().play(scenario)


def test_only_a_call_changes_where_its_answer_goes() -> None:
    async def scenario(remote: Remote) -> None:
        remote.app.is_connected = True
        await remote.send(DataType.REQUEST_CALL, b"")  # its header is all there is
        await remote.client._receive_from_app(DataType.CONTROL_AVATAR, b"{}")
        await asyncio.sleep(0.05)
        await remote.client.press(ACCEPT)
        await asyncio.sleep(0.05)
        assert remote.messages == [encode(DataType.ACCEPT_CALL)] and remote.app.got == []
        await remote.client.press(END)
        await remote.client._receive_from_app(DataType.REQUEST_CALL, b"")
        await asyncio.sleep(0.05)
        await remote.client.press(ACCEPT)
        assert remote.app.got == [(DataType.ACCEPT_CALL, b"")]

    Remote().play(scenario)


def test_the_number_of_an_effect_is_given_away_once() -> None:
    async def main() -> None:
        effects = m5stack_remote.Effects(asyncio.create_task)
        assert effects.add(asyncio.sleep(9)) == 0
        effects.remove(0)
        assert effects.add(asyncio.sleep(9)) == 0
        await asyncio.sleep(0.1)  # the first one notices its end only now
        assert effects.add(asyncio.sleep(9)) == 1

    run(main())


def test_an_unknown_kind_does_nothing() -> None:
    async def scenario(remote: Remote) -> None:
        await remote.send(0x55, {})
        entry = remote.log[-1]
        assert (entry["title"], entry["ok"]) == ("0x55 不明な種類", True)

    Remote().play(scenario)


def test_the_camera_looks_where_the_head_does() -> None:
    async def scenario(remote: Remote) -> None:
        looks = []
        remote.sim.camera.take = lambda _t, yaw, pitch: looks.append((yaw, pitch)) or b"x"
        await remote.send(DataType.START_CAMERA)
        yaw, pitch = read_head(*remote.sim.head_pose())
        assert looks == [(yaw / 10, pitch / 10)] and pitch > 0

    Remote().play(scenario)


def test_what_follows_a_dance_that_a_press_ended() -> None:
    async def scenario(remote: Remote) -> None:
        await remote.send(DataType.DANCE, [{"durationMs": 9000}])
        await remote.client.press(FACE)
        await remote.send(DataType.TEXT_MESSAGE, {"name": "Ann", "content": "x"})
        await remote.client.press(FACE)  # there is no dance to end
        await asyncio.sleep(6.1)
        assert remote.sim.speech_text == ""

    Remote().play(scenario)


def test_nothing_goes_on_after_the_end() -> None:
    async def scenario(remote: Remote) -> None:
        nonlocal client
        client = remote.client
        assert client._ws is not None
        await remote.send(DataType.TEXT_MESSAGE, {})
        await remote.lines[-1].close()
        await asyncio.sleep(0.1)
        assert client._ws is None  # until it connects again
        assert client._tasks

    client = None
    Remote().play(scenario)
    assert not client._tasks


# From speaking.h (perform_speaking_motion).
@pytest.mark.parametrize("numbers, ranges, move", [
    ((4, 7, 150), [(0, 10), (-20, 50), (100, 200)], (0, 7)),
    ((5, 30, -8, 150), [(0, 10), (-40, 40), (-20, 20), (100, 200)], (30, -8)),
])
def test_how_the_head_moves_with_a_text(monkeypatch, numbers, ranges, move) -> None:
    async def scenario(remote: Remote) -> None:
        asked, left = [], list(numbers)

        def randint(low: int, high: int) -> int:
            asked.append((low, high))
            return left.pop(0)

        moves = []
        monkeypatch.setattr(m5stack_remote.random, "randint", randint)
        remote.client._control.turn = lambda yaw, pitch, spring: moves.append((yaw, pitch))
        yaw, pitch = read_head(*remote.sim.head_pose())
        remote.client._nod()
        assert asked == ranges
        assert moves == [(yaw + move[0], pitch + move[1])]

    Remote().play(scenario)
