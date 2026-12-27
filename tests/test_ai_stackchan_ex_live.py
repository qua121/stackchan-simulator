import asyncio
import base64
import json
import threading
from collections.abc import Iterator

import httpx
import pytest
from websockets.exceptions import ConnectionClosed
from websockets.sync.server import serve

from stackchan_sim.emulator import Emulator
from stackchan_sim.web import contract
from stackchan_sim.web.ai_stackchan_ex import LiveRobot, LiveScreen, tools
from stackchan_sim.web.listening import run_precisely
from stackchan_sim.web.simloop import SimLoop

SOUND = base64.b64encode(b"\x00\x40" * 12000).decode()  # 0.5 s


async def _ignore(_message: dict) -> None:
    pass


class Server:
    """A server of the Live API that starts and ends conversations."""

    def __init__(self) -> None:
        self.received: list[dict] = []
        self.arrived = threading.Condition()
        self.server = serve(self._talk, "127.0.0.1", 0)
        self.url = "ws://127.0.0.1:%d" % self.server.socket.getsockname()[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def _talk(self, ws) -> None:
        self.ws = ws
        answers = {"session.start": "session.started", "session.close": "session.closed"}
        try:
            for text in ws:
                message = json.loads(text)
                if message["type"] == "session.input_audio.append":
                    continue
                with self.arrived:
                    self.received.append(message)
                    self.arrived.notify_all()
                if message["type"] in answers:
                    self.send(type=answers[message["type"]], session={"id": "s"})
        except ConnectionClosed:
            pass

    def send(self, **message) -> None:
        self.ws.send(json.dumps(message))

    def call(self, call_id: str, name: str, arguments: str = "{}") -> None:
        item = {"type": "function_call", "call_id": call_id, "name": name, "arguments": arguments}
        event = {"type": "response.output_item.done", "response_id": "r", "item": item}
        self.send(type="response.event", delegation_id="d", event=event)

    def wait_for(self, kind: str, count: int = 1) -> list[dict]:
        def found() -> list[dict]:
            return [m for m in self.received if m["type"] == kind]

        with self.arrived:
            assert self.arrived.wait_for(lambda: len(found()) >= count, 5), self.received
        return found()


@pytest.fixture
def server() -> Iterator[Server]:
    server = Server()
    yield server
    server.server.shutdown()


@pytest.fixture
def stackchan_options(server) -> dict:
    return {"firmware": contract.FIRMWARE_EX_LIVE, "speed": 20, "live_url": server.url}


@pytest.fixture
def talking(stackchan) -> Emulator:
    stackchan.wait_until(lambda s: s.speech_text == "Please touch")
    stackchan._read(stackchan._robot.session.toggle)
    stackchan.wait_until(lambda s: s.speech_text == "Listening...")
    return stackchan


@pytest.fixture
def robot() -> LiveRobot:
    return LiveRobot(SimLoop(_ignore))


def test_without_a_server_it_stays_unconnected() -> None:
    with Emulator(firmware=contract.FIRMWARE_EX_LIVE, speed=50) as stackchan:
        stackchan.wait_until(lambda s: s.t > 10)
        assert stackchan.status().speech_text == "Connecting..."
        assert httpx.get(f"{stackchan.api_url}/speech").status_code == 503


def test_speech_moves_the_mouth_but_is_not_read_out(talking, server) -> None:
    sim, seen = talking._sim, []  # the mouth and the text of each frame with speech
    sim.watchers.append(
        lambda: sim.speaking and seen.append((sim._mouth_open(), sim.spoken_text))
    )
    server.send(type="session.output_audio.delta", delta=SOUND)
    talking.wait_until(lambda s: s.speaking)
    talking.wait_until(lambda s: not s.speaking)
    mouths, texts = zip(*seen)
    assert 0 < max(mouths) <= 1
    assert set(texts) == {""}
    assert talking.status().speech_text == "Listening..."


def test_too_many_and_too_long_calls_are_refused(talking, server) -> None:
    server.call("long", "get_week", " " * 4096)
    assert "size limit" in server.wait_for("response.item.create")[0]["item"]["output"]

    async def slow(_name: str, _text: str) -> str:
        await asyncio.sleep(0.5)
        return "ok"

    talking._robot.use_tool = slow
    for i in range(5):
        server.call(str(i), "get_week")
    items = [m["item"] for m in server.wait_for("response.item.create", 6)[1:]]
    outputs = {item["call_id"]: item["output"] for item in items}
    assert [outputs[str(i)] for i in range(3)] == ["ok"] * 3
    assert "queue is full" in outputs["3"] and "queue is full" in outputs["4"]


def test_a_result_that_comes_too_late_is_dropped(talking, server) -> None:
    async def slow(_name: str, _text: str) -> str:
        await asyncio.sleep(0.5)
        return "ok"

    talking._robot.use_tool = slow
    server.call("a", "get_week")
    server.send(type="error", error={})
    server.wait_for("session.close")
    talking.wait_until(lambda s: s.speech_text == "Please touch")
    talking._read(talking._robot.session.toggle)
    server.wait_for("session.start", 2)  # begins only when the tool has finished
    assert not [m for m in server.received if m["type"] == "response.item.create"]


def test_an_unexpected_error_does_not_end_all_conversations(talking, server) -> None:
    session = talking._robot.session
    receive, session._receive = session._receive, None
    server.send(type="session.usage.updated")
    talking.wait_until(lambda s: s.speech_text != "Listening...")
    session._receive = receive
    talking.wait_until(lambda s: s.speech_text == "Please touch")


def test_reset_during_a_conversation(talking) -> None:
    talking._read(talking._sim.reset)
    assert talking.status().speech_text == "Connecting..."
    talking.wait_until(lambda s: s.speech_text == "Please touch")


def test_tools_that_clash_prevent_conversations(robot) -> None:
    assert [d["name"] for d in robot.tool_definitions()] == [
        f["name"] for f in tools.LIVE_FUNCTIONS
    ]

    class Clashing:
        tools = [{"name": "get_time", "parameters": {}}]

    robot._servers = [Clashing()]
    assert robot.tool_definitions() is None


def test_the_countdown_does_not_replace_the_code(robot) -> None:
    async def run() -> None:
        screen = LiveScreen(robot)
        await screen.press(contract.AREA_QR)
        assert screen._panel() == robot.url
        robot.start_timer(9, tools.ALARM)
        await robot._watch_timer()
        assert screen._panel() == robot.url
        await screen.press(contract.AREA_QR)
        await robot._watch_timer()
        assert screen._panel() == "Alarm countdown: 9"
        robot.timer = None
        await robot._watch_timer()
        assert screen._panel() == ""

    run_precisely(run())


def test_speech_without_its_sound_ends_the_conversation(talking, server) -> None:
    server.send(type="session.output_audio.delta", delta="")
    server.send(type="session.output_audio.delta")
    server.wait_for("session.close")
