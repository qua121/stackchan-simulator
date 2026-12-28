"""Tests for the product's remote control connection (web/m5stack_remote.py)."""

from __future__ import annotations

import asyncio
import io
import json
import math
import time

import pytest
from PIL import Image
from websockets.asyncio.server import serve
from virtual_time import run

from stackchan_sim.m5stack_motion import read_head
from stackchan_sim.web import contract, m5stack_control, m5stack_remote
from stackchan_sim.web.m5stack_remote import DataType, RemoteClient, encode
from stackchan_sim.web.simloop import SimLoop


async def _noop(_msg: dict) -> None:
    return None


@pytest.fixture
def sim() -> SimLoop:
    return SimLoop(_noop, profile="m5stack")


@pytest.fixture
def client(sim: SimLoop) -> RemoteClient:
    return RemoteClient(sim, "http://127.0.0.1:1")


def _send(client: RemoteClient, kind: int, content: object) -> None:
    assert client.handle(encode(kind, json.dumps(content).encode())) is None


def _device_angles(sim: SimLoop) -> tuple[float, float]:
    return tuple(round(a) for a in (sim._motion.yaw.goal, sim._motion.pitch.goal))


def test_url_and_frame_format() -> None:
    expected = "://h:1/stackChan/ws?deviceType=StackChan"
    assert m5stack_remote.websocket_url("http://h:1/") == "ws" + expected
    assert m5stack_remote.websocket_url("https://h:1") == "wss" + expected
    assert encode(0x0E, b"abc") == b"\x0e\x00\x00\x00\x03abc"


def test_queries_get_replies(client: RemoteClient) -> None:
    assert client.handle(b"\x10") == encode(DataType.PONG)
    assert client.handle(encode(DataType.GET_DEVICE_NAME)).endswith(b"StackChan")
    client.handle(encode(DataType.SET_DEVICE_NAME, "ロボ".encode()))
    reply = client.handle(encode(DataType.GET_DEVICE_NAME))
    assert reply == encode(DataType.GET_DEVICE_NAME, "ロボ".encode())
    assert client.handle(encode(DataType.START_CAMERA)) == "camera stream started"


def test_avatar_control_changes_only_what_it_names(client, sim) -> None:
    _send(client, DataType.CONTROL_AVATAR, {
        "leftEye": {"x": 50, "y": -300, "weight": 40},
        "rightEye": {"x": 50, "size": 20, "rotation": 1.5},
        "mouth": None,
    })
    left, right = sim.avatar.left_eye, sim.avatar.right_eye
    assert (left.x, left.y, left.weight, left.size) == (50, -300, 40, 0)
    # A position needs both x and y; values that are not integers are ignored.
    assert (right.x, right.size, right.rotation, right.weight) == (0, 20, 0, 100)


def test_motion_control(client, sim) -> None:
    _send(client, DataType.CONTROL_MOTION, {
        "yawServo": {"angle": 300, "speed": 1000}, "pitchServo": {"angle": 5000},
    })
    assert _device_angles(sim) == (300, 870)
    assert sim._motion.yaw._spring.options[0] == 650.0
    assert sim._motion.pitch._spring.options[0] == 170.0
    _send(client, DataType.CONTROL_MOTION, {
        "yawServo": {"rotate": 500, "angle": 0},  # not while it moves
        "pitchServo": {"angle": 100, "spring": {"stiffness": 50, "damping": "x"}},
    })
    assert _device_angles(sim) == (300, 100)
    assert sim._motion.pitch._spring.options == (50.0, 26.0)


def _picture(**options) -> bytes:
    stored = io.BytesIO()
    Image.new("RGB", (32, 24), "red").save(stored, "JPEG", **options)
    return stored.getvalue()


def test_yaw_turns_on_and_on(client, sim) -> None:
    def advance() -> None:  # 0.01 s
        steps = round(0.01 / sim._robot.dt)
        sim._advance(steps)
        sim._t += steps * sim._robot.dt

    def turn(rotate: int, seconds: float = 1.0) -> float:
        """The angle (deg) that it turns to the left, also beyond the measured range."""
        _send(client, DataType.CONTROL_MOTION, {
            "yawServo": {"rotate": rotate}, "pitchServo": {"rotate": rotate},
        })
        total, last = 0.0, sim._robot.pan
        for _ in range(round(seconds * 100)):
            advance()
            step = (last - sim._robot.pan + math.pi) % math.tau - math.pi
            total, last = total + step, sim._robot.pan
            assert abs(read_head(sim._robot.pan, 0)[0]) <= 1280
        return math.degrees(total)

    full = math.degrees(sim._robot.servo_spec.no_load_speed_rad_s)
    tilt = sim._robot.tilt
    turn(500)
    assert turn(500) == pytest.approx(full / 2, rel=0.03)
    turn(-3000)
    assert turn(-3000) == pytest.approx(-full, rel=0.03)
    turn(0)
    assert turn(0) == pytest.approx(0, abs=0.5)
    assert sim._robot.tilt == pytest.approx(tilt, abs=0.02)
    _send(client, DataType.CONTROL_MOTION, {"yawServo": {"angle": 300, "speed": 800}})
    for _ in range(300):
        advance()
    assert math.degrees(sim._robot.pan) == pytest.approx(-30, abs=1)


def test_dashboards_hear_that_a_dance_leaves_idle_mode() -> None:
    sent = []

    async def broadcast(message: dict) -> None:
        sent.append(message)

    async def scenario() -> None:
        sim = SimLoop(broadcast, profile="m5stack")
        sim.set_mode(contract.MODE_IDLE)
        _send(RemoteClient(sim, "http://127.0.0.1:1"), DataType.DANCE, [{}])
        await asyncio.sleep(0.01)

    run(scenario())
    assert [message["mode"] for message in sent] == [contract.MODE_MANUAL]


def test_quick_commands_keep_the_momentum(client, sim) -> None:
    def velocity_after_second_command(gap: float) -> float:
        _send(client, DataType.CONTROL_MOTION, {"yawServo": {"angle": 900}})
        for _ in range(6):
            sim._tick(8)
        client._control._last_motion -= gap
        _send(client, DataType.CONTROL_MOTION, {"yawServo": {"angle": 901}})
        return sim._motion.yaw._spring._velocity

    assert velocity_after_second_command(3.0) == 0.0
    assert velocity_after_second_command(0.0) > 0.0


@pytest.mark.parametrize("payload", [b" %s junk", b"%s\0{", b"%s}"])
def test_what_follows_the_json_is_ignored(client, sim, payload: bytes) -> None:
    client.handle(encode(DataType.CONTROL_MOTION, payload % b'{"yawServo": {"angle": 77}}'))
    assert _device_angles(sim)[0] == 77


@pytest.mark.parametrize("text, color", [
    ("#102030", (16, 32, 48)), ("#12GG34", (0, 0, 0x12)), ("#0x1234", (0, 0x12, 0x34)),
    ("#    -1", (255, 255, 255)), ("#GGGGGG", (0, 0, 0)), ("#1020", (0, 0, 0)),
    ("102030", (0, 0, 0)), (None, (0, 0, 0)),
])
def test_colors(text: object, color: tuple[int, int, int]) -> None:
    assert m5stack_control.parse_color(text) == color


def test_a_call_can_follow_the_end_of_another_at_once(client, sim) -> None:
    async def scenario() -> None:
        client.handle(encode(DataType.REQUEST_CALL, b"Ann"))
        client.handle(bytes([DataType.END_CALL]))  # needs no header
        client.handle(encode(DataType.REQUEST_CALL, b"Bob"))
        assert sim.caller == "Bob"
        await asyncio.sleep(0.01)
        assert sim.caller == "Bob"

    run(scenario())


@pytest.mark.parametrize("payload", [
    b"", b"{", b'{"yawServo": {"angle": NaN}}', b"\xff", b"null", b"[1]", b'"x"', b'{"yawServo": 3, "leftEye": []}',
    b'{"yawServo": {"angle": 99999999999999}}', b"[" * 100_000,
], ids=lambda payload: ascii(payload[:40]))
def test_bad_content_is_ignored(client, sim, payload: bytes) -> None:
    before = _device_angles(sim)
    for kind in (DataType.CONTROL_AVATAR, DataType.CONTROL_MOTION):
        assert client.handle(encode(kind, payload)) is None
        assert client.handle(bytes([kind])) is None
    assert client.handle(b"\xee") is None
    assert _device_angles(sim) == before


def test_text_message(client, sim, monkeypatch) -> None:
    monkeypatch.setattr(m5stack_remote, "_BUBBLE_S", 0.06)
    monkeypatch.setattr(m5stack_remote, "_HAPPY_S", 0.01)

    async def scenario() -> None:
        sim.agent_screen = False
        _send(client, DataType.TEXT_MESSAGE, {"name": "Ann", "content": "Oh HI there"})
        await asyncio.sleep(0.01)
        frame = sim._tick(8)
        assert frame["speech_text"] == "Ann says: Oh HI there"
        assert not frame["speaking"]  # nothing is read aloud
        assert frame["expression"] == 1
        weights = {sim._tick(8)["avatar"]["mouth"]["weight"] for _ in range(60)}
        assert max(weights) >= 40
        await asyncio.sleep(0.03)
        assert sim.expression == 0
        await asyncio.sleep(0.05)
        assert sim.speech_text == ""
        _send(client, DataType.TEXT_MESSAGE, {"name": "\ud800", "content": 1})
        await asyncio.sleep(0.01)
        assert sim.speech_text == " says: "  # half a character is left out

    run(scenario())


def test_dance_plays_keyframes_and_is_replaced(client, sim) -> None:
    async def scenario() -> None:
        _send(client, DataType.DANCE, [
            {"yawServo": {"angle": 200, "speed": 500}, "leftEye": {"weight": 80},
             "leftRgbColor": "#102030", "rightRgbColor": "ff0000", "durationMs": 20},
            {"yawServo": {"angle": -200, "speed": 500}, "durationMs": 20},
        ])
        await asyncio.sleep(0.01)
        assert _device_angles(sim) == (200, 30)  # a missing pitch means 0: the limit
        assert sim.avatar.left_eye.weight == 80
        assert sim.avatar.right_eye.weight == 0
        sim._tick(200)  # the time of the fade
        assert (sim.leds[0], sim.leds[11]) == ((16, 32, 48), (0, 0, 0))
        await asyncio.sleep(0.03)
        assert _device_angles(sim) == (-200, 30)
        _send(client, DataType.DANCE, [{"yawServo": {"angle": 100, "speed": 500}}])
        await asyncio.sleep(0.04)
        assert _device_angles(sim) == (100, 30)

    run(scenario())


@pytest.mark.parametrize(
    "before, during, bubble",
    [
        ([{}], [{}], "Ann says: bye"),  # the bubble has the number of the ended dance
        ([{}], [], ""),  # an empty dance is ignored
        ([], [{}], ""),
    ],
)
def test_dance_can_leave_a_bubble_on_screen(
    client, sim, monkeypatch, before, during, bubble
) -> None:
    monkeypatch.setattr(m5stack_remote, "_BUBBLE_S", 0.05)

    async def scenario() -> None:
        _send(client, DataType.DANCE, before)
        await asyncio.sleep(0.01)
        _send(client, DataType.TEXT_MESSAGE, {"name": "Ann", "content": "bye"})
        await asyncio.sleep(0.01)
        _send(client, DataType.DANCE, during)
        await asyncio.sleep(0.08)
        assert sim.speech_text == bubble

    run(scenario())


def test_effects_reuse_the_number_freed_last() -> None:
    async def scenario() -> None:
        effects = m5stack_remote.Effects(asyncio.ensure_future)
        assert [effects.add(asyncio.sleep(s)) for s in (9, 0, 0.01, 9)] == [0, 1, 2, 3]
        await asyncio.sleep(0.03)
        effects.remove(0)
        effects.remove(1)  # has ended: nothing happens
        assert [effects.add(asyncio.sleep(9)) for _ in range(4)] == [0, 2, 1, 4]

    run(scenario())


def test_retry_time_counts_from_the_last_attempt(sim, monkeypatch) -> None:
    monkeypatch.setattr(m5stack_remote, "_RETRY_S", 0.4)
    monkeypatch.setattr(m5stack_remote, "_RETRY_CHECK_S", 0.0)

    async def gap(connected_for: float) -> float:
        """Time from a lost connection to the next one."""
        times: asyncio.Queue = asyncio.Queue()

        async def server(ws) -> None:
            times.put_nowait(time.perf_counter())
            await asyncio.sleep(connected_for)
            times.put_nowait(time.perf_counter())

        async with serve(server, "127.0.0.1", 0) as listening:
            port = listening.sockets[0].getsockname()[1]
            task = asyncio.create_task(RemoteClient(sim, f"http://127.0.0.1:{port}").run())
            _start, lost, again = [await asyncio.wait_for(times.get(), 5) for _ in range(3)]
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return again - lost

    assert run(gap(0.6)) < 0.2
    assert 0.3 < run(gap(0.0)) < 0.7


def test_connects_and_reconnects_like_the_device(sim, monkeypatch) -> None:
    monkeypatch.setattr(m5stack_remote, "_RETRY_S", 0.01)

    async def scenario() -> None:
        sessions: asyncio.Queue = asyncio.Queue()

        async def server(ws) -> None:
            hello = json.loads(await ws.recv())
            await ws.send("text is ignored")
            await ws.send(encode(DataType.PING))
            pong = await ws.recv()
            request = ws.request
            sessions.put_nowait(
                (request.path, request.headers["Authorization"], hello["type"], pong)
            )

        async with serve(server, "127.0.0.1", 0) as listening:
            port = listening.sockets[0].getsockname()[1]
            client = RemoteClient(sim, f"http://127.0.0.1:{port}", lambda: "secret")
            task = asyncio.create_task(client.run())
            for _ in range(2):  # the server hangs up after each session
                assert await asyncio.wait_for(sessions.get(), 5) == (
                    "/stackChan/ws?deviceType=StackChan", "secret", "hello",
                    encode(DataType.PONG),
                )
            assert sim.agent_screen is False
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert sim.agent_screen is True

    run(scenario())


def test_camera_streams_until_stopped_and_received_pictures_reach_the_page() -> None:
    shown: list[dict] = []

    async def broadcast(message: dict) -> None:
        shown.append(message)

    async def scenario() -> None:
        sim = SimLoop(broadcast, profile="m5stack")
        pictures: asyncio.Queue = asyncio.Queue()

        async def server(ws) -> None:
            await ws.recv()  # hello
            await ws.send(encode(DataType.START_CAMERA))
            assert await ws.recv() == "camera stream started"
            for _ in range(2):
                pictures.put_nowait(await ws.recv())
            await ws.send(encode(DataType.STOP_CAMERA))
            while await ws.recv() != "camera stream stopped":
                pass
            await ws.send(encode(DataType.VIDEO_MODE_ON))
            await ws.send(encode(DataType.JPEG, b"not a picture"))
            await ws.send(encode(DataType.JPEG, b"\xff\xd8broken"))
            await ws.send(encode(DataType.JPEG, _picture()[:-200]))
            await ws.send(encode(DataType.JPEG, _picture(progressive=True)))
            await ws.send(encode(DataType.JPEG, _picture()))
            await ws.send(encode(DataType.PING))
            pictures.put_nowait(await ws.recv())  # no more pictures before the pong

        async with serve(server, "127.0.0.1", 0) as listening:
            port = listening.sockets[0].getsockname()[1]
            task = asyncio.create_task(RemoteClient(sim, f"http://127.0.0.1:{port}").run())
            first, second, last = [
                await asyncio.wait_for(pictures.get(), 5) for _ in range(3)
            ]
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert first[0] == second[0] == DataType.JPEG
        assert first[5:7] == b"\xff\xd8"
        assert last == encode(DataType.PONG)
        assert shown[0] == contract.video_frame(b"")
        assert shown[1]["video_shown"] is True
        assert shown[2:] == [contract.video_frame(_picture())]
        sim.reset()
        assert sim.state_message()["video_shown"] is False
        assert sim.video_frame == b""

    run(scenario())


def test_call_is_answered_and_ended_on_the_screen(client, sim) -> None:
    async def scenario() -> None:
        ring = encode(DataType.REQUEST_CALL, b"Kua")
        call = lambda: sim.state_message()["call"]  # noqa: E731

        client.handle(ring)
        assert call() == {"caller": "Kua", "accepted": False, "elapsed_s": 0.0}
        await client.press(contract.AREA_END_CALL)  # not on the screen yet
        client.handle(encode(DataType.REQUEST_CALL, b"another caller"))
        assert call()["caller"] == "Kua"
        await client.press(contract.AREA_ACCEPT)
        await client.press(contract.AREA_DECLINE)  # no longer on the screen
        assert call()["accepted"] is True
        client.handle(encode(DataType.END_CALL))
        await asyncio.sleep(0)
        assert call() is None

        client.handle(ring)
        await client.press(contract.AREA_DECLINE)
        assert call() is None

    run(scenario())


def test_silent_server_is_reported_on_the_screen(sim, monkeypatch) -> None:
    monkeypatch.setattr(m5stack_remote, "_HEARTBEAT_TIMEOUT_S", 0.05)
    monkeypatch.setattr(m5stack_remote, "_TOAST_S", 0.1)

    async def scenario() -> None:
        connected = asyncio.Event()

        async def server(ws) -> None:
            connected.set()
            await ws.wait_closed()

        async with serve(server, "127.0.0.1", 0) as listening:
            port = listening.sockets[0].getsockname()[1]
            client = RemoteClient(sim, f"http://127.0.0.1:{port}")
            task = asyncio.create_task(client.run())
            await asyncio.wait_for(connected.wait(), 5)
            await asyncio.sleep(0.3)
            assert sim.state_message()["toast"] == "Heartbeat Timeout"
            await client.press(contract.AREA_TOAST)
            assert sim.state_message()["toast"] == ""
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    run(scenario())


def test_messages_that_arrive_at_once_are_dropped_when_too_many(sim) -> None:
    async def scenario() -> None:
        connected = asyncio.Queue()

        async def server(ws) -> None:
            connected.put_nowait(ws)
            await ws.wait_closed()

        async with serve(server, "127.0.0.1", 0) as listening:
            port = listening.sockets[0].getsockname()[1]
            client = RemoteClient(sim, f"http://127.0.0.1:{port}")
            task = asyncio.create_task(client.run())
            ws = await asyncio.wait_for(connected.get(), 5)
            names = set()
            for _ in range(5):  # a tick can fall between the messages
                for number in range(1, 31):
                    await ws.send(encode(DataType.SET_DEVICE_NAME, b"n%d" % number))
                await asyncio.sleep(0.1)
                names.add(sim.memory["device_name"])
            assert "n16" in names
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    run(scenario())


def test_the_password_of_the_server_is_not_logged(sim, server_log) -> None:
    async def scenario() -> None:
        connected = asyncio.Event()

        async def server(ws) -> None:
            connected.set()
            await ws.wait_closed()

        async def client(url: str) -> None:
            task = asyncio.create_task(RemoteClient(sim, url).run())
            await asyncio.sleep(1)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        async with serve(server, "127.0.0.1", 0) as listening:
            port = listening.sockets[0].getsockname()[1]
            await client(f"http://me:my-password@127.0.0.1:{port}")
            assert connected.is_set()
        await client("http://me:my-password@/")
        await client("me:my-password@127.0.0.1")

    run(scenario())
    assert any("接続しました" in r.getMessage() for r in server_log.records)
    assert any(not e["ok"] for e in sim.traffic.entries)
    assert "my-" not in server_log.text + str(sim.traffic.entries)
