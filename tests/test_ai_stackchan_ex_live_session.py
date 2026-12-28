"""Tests for the conversations of AI_StackChan_Ex in real time (GPTLive and RealtimeAiMod
of the device) on a clock of their own."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Awaitable, Callable

import pytest
from virtual_time import run
from websockets.asyncio.server import serve

from stackchan_sim.web import contract
from stackchan_sim.web.ai_stackchan_ex import LiveRobot, LiveScreen, live, tools
from stackchan_sim.web.simloop import SimLoop

CONNECTING, READY, STARTING, LISTENING, STOPPING = (
    "Connecting...", "Please touch", "Starting...", "Listening...", "Stopping...",
)
FRAME = 960  # bytes of sound in 20 ms
_SPOKEN = (contract.MSG_AUDIO_PCM, contract.MSG_AUDIO_GAIN, contract.MSG_STOP_AUDIO)
ANSWERS = {"session.start": "session.started", "session.close": "session.closed"}


class Server:
    """A server of the Live API that starts and ends conversations, unless told not to."""

    def __init__(self) -> None:
        self.answers = dict(ANSWERS)
        self.received: list[dict] = []
        self.sounds: list[bytes] = []
        self.requests: list[tuple[str, str]] = []  # path and key of each connection
        self.ws = None

    async def __call__(self, ws) -> None:
        self.ws = ws
        self.requests.append((ws.request.path, ws.request.headers["Authorization"]))
        async for text in ws:
            message = json.loads(text)
            if message["type"] == "session.input_audio.append":
                self.sounds.append(base64.b64decode(message["audio"]))
                continue
            self.received.append(message)
            if answer := self.answers.get(message["type"]):
                await self.send(type=answer, session={"id": "s"})

    async def send(self, **message) -> None:
        await self.ws.send(json.dumps(message))

    async def backend(self, kind: str, delegation: object = "d", **event) -> None:
        """What the LLM behind the conversation does."""
        event = {"type": kind, **event}
        await self.send(type="response.event", delegation_id=delegation, event=event)

    async def call(
        self, call_id: str, name: str = "get_volume", arguments: str = "{}",
        delegation: str = "d", **event,
    ) -> None:
        item = {"type": "function_call", "call_id": call_id, "name": name, "arguments": arguments}
        event = {"response_id": "r", "item": item, **event}
        await self.backend("response.output_item.done", delegation, **event)

    def got(self) -> list[str]:
        return [message["type"] for message in self.received]

    def outputs(self) -> dict[str, str]:
        items = [m["item"] for m in self.received if m["type"] == "response.item.create"]
        assert all(item["type"] == "function_call_output" for item in items)
        return {item["call_id"]: item["output"] for item in items}


class Device:
    def __init__(self, url: str | None) -> None:
        self.messages: list[dict] = []  # to the pages, about speech
        self.sim = SimLoop(self._keep)
        self.robot = LiveRobot(self.sim, url)
        self.session = self.robot.session
        self.screen = LiveScreen(self.robot)

    async def _keep(self, message: dict) -> None:
        if message["type"] in _SPOKEN:
            self.messages.append(message)

    @property
    def text(self) -> str:
        return self.sim.speech_text

    def pass_time(self, seconds: float) -> None:
        """Let the robot's clock jump."""
        self.sim._t += seconds

    async def until(self, text: str) -> None:
        async with asyncio.timeout(30):
            while self.text != text:
                await asyncio.sleep(0.03)

    async def reconnect(self) -> None:
        """Wait until the connection has ended and the next one is there."""
        await self.until(CONNECTING)
        self.pass_time(5)
        await self.until(READY)

    async def talk(self) -> None:
        await self.until(READY)
        self.session.toggle()
        await self.until(LISTENING)
        await asyncio.sleep(0.1)


Scenario = Callable[[Device, Server], Awaitable[None]]


def _use(scenario: Scenario, talk: bool = True) -> None:
    async def main() -> None:
        server = Server()
        async with serve(server, "127.0.0.1", 0, ping_interval=None) as listening:
            port = listening.sockets[0].getsockname()[1]
            device = Device(f"ws://127.0.0.1:{port}/")
            parts = (device.sim, device.robot, device.screen)
            tasks = [asyncio.create_task(part.run()) for part in parts]
            try:
                await device.until(READY)
                if talk:
                    await device.talk()
                await scenario(device, server)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    run(main())


async def _ended(device: Device, server: Server) -> None:
    """The conversation was given up, and the device waits for the next."""
    await device.reconnect()
    assert server.got()[-1] == "session.close"
    assert len(server.requests) == 2


# -- connection ------------------------------------------------------------ #
def test_it_connects_with_the_saved_key() -> None:
    async def scenario(device: Device, server: Server) -> None:
        assert [path for path, _key in server.requests] == ["/v1/live/sessions"]
        device.robot.config.save({"sec": {"apikey": {"aiservice": "k-1"}}})
        device.sim.reset()
        assert device.text == CONNECTING
        await device.until(READY)
        assert server.requests[1:] == [("/v1/live/sessions", "Bearer k-1")]

    _use(scenario, talk=False)


def test_a_server_that_is_not_there_is_tried_again() -> None:
    async def main() -> None:
        async with serve(Server(), "127.0.0.1", 0) as listening:
            port = listening.sockets[0].getsockname()[1]
        device = Device(f"ws://127.0.0.1:{port}")
        tasks = [asyncio.create_task(part.run()) for part in (device.sim, device.robot)]
        await asyncio.sleep(12)  # three attempts, one note
        errors = [e for e in device.sim.traffic.entries if not e["ok"]]
        assert [e["title"] for e in errors] == ["エラー"]
        assert device.text == CONNECTING
        server = Server()
        async with serve(server, "127.0.0.1", port):
            await device.until(READY)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    run(main())


def test_five_seconds_pass_between_two_connections() -> None:
    async def scenario(device: Device, server: Server) -> None:
        start = device.sim.t
        await server.ws.close()
        await device.until(CONNECTING)
        assert server.got() == ["session.start"]
        await device.until(READY)
        assert 5.0 <= device.sim.t - start < 5.5
        assert server.got() == ["session.start"]  # goes on only after a touch

    _use(scenario)


@pytest.mark.parametrize("kind, connects", [(0, True), (3, False), (4, False)])
def test_only_the_service_for_real_time_connects(kind, connects) -> None:
    async def scenario(device: Device, server: Server) -> None:
        device.robot.config.save({"ex": {"llm": {"type": kind}}})
        device.sim.reset()
        await asyncio.sleep(8)
        assert (device.text == READY) == connects

    _use(scenario, talk=False)


# -- conversation ---------------------------------------------------------- #
def test_what_the_pages_are_told() -> None:
    async def scenario(device: Device, server: Server) -> None:
        assert device.sim.conversation == contract.CONVERSATION_IDLE
        server.answers = {}
        device.session.toggle()
        await device.until(STARTING)
        await asyncio.sleep(0.05)
        assert device.sim.conversation == contract.CONVERSATION_CONNECTING
        await server.send(type="session.started")
        await device.until(LISTENING)
        await asyncio.sleep(0.05)
        assert device.sim.conversation == contract.CONVERSATION_LISTENING
        device.session.toggle()
        await device.until(STOPPING)
        await asyncio.sleep(0.05)
        assert device.sim.conversation == contract.CONVERSATION_CONNECTING

    _use(scenario, talk=False)


def test_a_touch_counts_only_while_waiting_or_talking() -> None:
    async def scenario(device: Device, server: Server) -> None:
        server.answers = {}
        device.session.toggle()
        await device.until(STARTING)
        device.session.toggle()
        await asyncio.sleep(1)
        assert device.text == STARTING
        await server.send(type="session.started")
        await device.until(LISTENING)
        device.session.toggle()
        await device.until(STOPPING)
        device.session.toggle()
        await server.send(type="session.closed")
        await device.until(READY)
        await asyncio.sleep(1)
        assert server.got() == ["session.start", "session.close"]

    _use(scenario, talk=False)


def test_a_server_that_does_not_answer() -> None:
    async def scenario(device: Device, server: Server) -> None:
        server.answers = {}
        device.session.toggle()
        await device.until(STARTING)
        device.pass_time(14.5)
        await asyncio.sleep(0.2)
        assert device.text == STARTING
        await asyncio.sleep(0.5)
        assert device.text == STOPPING
        assert server.got() == ["session.start", "session.close"]
        device.pass_time(14)
        await asyncio.sleep(0.2)
        assert (device.text, len(server.requests)) == (STOPPING, 1)
        await asyncio.sleep(1)
        assert device.text == CONNECTING
        await device.until(READY)
        assert len(server.requests) == 2

    _use(scenario, talk=False)


@pytest.mark.parametrize(
    "message, counts",
    [
        ({"type": "session.input_transcript.delta", "delta": "はい"}, True),
        ({"type": "session.output_transcript.delta", "delta": " a "}, True),
        ({"type": "session.output_transcript.delta", "delta": " \t\r\n"}, False),
        ({"type": "session.output_transcript.delta", "delta": 5}, False),
        ({"type": "session.output_transcript.delta"}, False),
        ({"type": "session.usage.updated", "delta": "a"}, False),
    ],
)
def test_words_keep_the_conversation_for_a_minute(message, counts) -> None:
    async def scenario(device: Device, server: Server) -> None:
        device.pass_time(50)
        await server.send(**message)
        await asyncio.sleep(0.2)
        assert device.text == LISTENING
        device.pass_time(12)
        await asyncio.sleep(0.1)
        assert (device.text == LISTENING) == counts
        if counts:
            device.pass_time(50)
            await _ended(device, server)

    _use(scenario)


@pytest.mark.parametrize("text", ['{"type": "error"}', "{", ""])
def test_errors_end_the_conversation(text) -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.ws.send(text)
        await _ended(device, server)

    _use(scenario)


@pytest.mark.parametrize("text", ['{"type": "error"}', "{"])
def test_errors_without_a_conversation_end_the_connection(text) -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.ws.send(text)
        await device.reconnect()
        assert (server.got(), len(server.requests)) == ([], 2)

    _use(scenario, talk=False)


def test_messages_that_change_nothing() -> None:
    async def scenario(device: Device, server: Server) -> None:
        for kind in ("session.started", "session.closed", "?", None):
            await server.send(type=kind)
        await server.ws.send(b"\x00")
        await server.ws.send("[]")
        device.pass_time(100)  # the minute begins with the conversation
        await server.call("early")
        await server.send(type="session.output_audio.delta", delta="A")
        await asyncio.sleep(0.2)
        assert (device.text, len(server.requests)) == (READY, 1)
        await device.talk()
        assert server.outputs() == {}

    _use(scenario, talk=False)


def test_the_server_may_end_the_conversation() -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.send(type="session.closed")
        await device.reconnect()
        assert (server.got(), len(server.requests)) == (["session.start"], 2)

    _use(scenario)


def test_a_server_that_does_not_read(monkeypatch) -> None:
    async def scenario(device: Device, server: Server) -> None:
        async def stuck(_text: str) -> None:
            await asyncio.Event().wait()

        start = device.sim.t
        monkeypatch.setattr(device.session._ws, "send", stuck)
        await device.until(CONNECTING)
        assert 10 <= device.sim.t - start < 11  # some sound, then the end: 5 s each
        await device.until(READY)
        assert server.got() == ["session.start"]

    _use(scenario)


@pytest.mark.parametrize("size, starts", [(59_000, False), (28_000, True)])
def test_the_beginning_has_a_greatest_size(size, starts) -> None:
    async def scenario(device: Device, server: Server) -> None:
        device.robot.set_role("a" * size)  # is in it twice
        device.session.toggle()
        await asyncio.sleep(0.5)
        assert server.got() == (["session.start"] if starts else ["session.close"])

    _use(scenario, talk=False)


def test_the_beginning_may_have_60_kib() -> None:
    async def scenario(device: Device, server: Server) -> None:
        async def start(size: int) -> str:
            device.robot.set_role("a" * size)
            device.session.toggle()
            await asyncio.sleep(0.5)
            if server.got()[-1] == "session.start":
                device.session.toggle()
                await device.until(READY)
                return "started"
            return "failed"

        assert await start(1) == "started"
        start_message = json.dumps(server.received[0], separators=(",", ":"), ensure_ascii=False)
        longest = 1 + (60 * 1024 - len(start_message.encode())) // 2  # it is in it twice
        assert [await start(size) for size in (longest, longest + 1)] == ["started", "failed"]

    _use(scenario, talk=False)


@pytest.mark.parametrize("peak, speaking, level", [
    (0, False, 0), (99, False, 0), (100, True, 100 / 15000), (7500, True, 0.5),
    (15000, True, 1), (32768, True, 1),
])
def test_how_far_the_mouth_opens(peak: int, speaking: bool, level: float) -> None:
    device = Device(None)
    device.session._show_loudness(peak)
    assert (device.sim.speaking, device.sim.voice_level) == (speaking, pytest.approx(level))


def test_tools_that_the_device_cannot_take_prevent_conversations(monkeypatch) -> None:
    async def scenario(device: Device, server: Server) -> None:
        monkeypatch.setattr(device.robot, "tool_definitions", lambda: None)
        device.session.toggle()
        await _ended(device, server)

    _use(scenario, talk=False)


def test_switched_off_it_disconnects_for_good() -> None:
    async def scenario(device: Device, server: Server) -> None:
        device.robot.start_timer(1, tools.SHUTDOWN)
        await asyncio.sleep(4)
        assert device.robot.off
        assert (device.sim.conversation, len(server.requests)) == ("connecting", 1)
        await asyncio.wait_for(server.ws.wait_closed(), 5)
        await asyncio.sleep(8)
        assert len(server.requests) == 1

    _use(scenario)


# -- sound ----------------------------------------------------------------- #
def _delta(size: int) -> str:
    return base64.b64encode(b"\x00\x40" * (size // 2)).decode()


@pytest.mark.parametrize(
    "delta",
    ["AAA", "AA=A", "AAAAAAAA!!!!", "あ", "AA==", 5, None, _delta(100 * 1024 + 2)],
)
def test_sound_that_the_device_cannot_read(delta) -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.send(type="session.output_audio.delta", delta=delta)
        await _ended(device, server)
        assert not [m for m in device.messages if m["type"] == contract.MSG_AUDIO_PCM]

    _use(scenario)


@pytest.mark.parametrize("count, fits", [(5, True), (6, False)])
def test_the_speech_that_waits_has_a_greatest_size(count, fits) -> None:
    async def scenario(device: Device, server: Server) -> None:
        for _ in range(count):
            await server.send(type="session.output_audio.delta", delta=_delta(99_000))
        await asyncio.sleep(0.3)
        assert (device.text == LISTENING) == fits

    _use(scenario)


def test_the_pages_play_the_speech_and_stop_at_the_end() -> None:
    async def scenario(device: Device, server: Server) -> None:
        device.messages.clear()
        await server.send(type="session.output_audio.delta", delta=_delta(48_000))  # 1 s
        await asyncio.sleep(0.5)
        assert device.sim.speaking and device.sim.voice_level > 0
        device.robot.volume = 60
        await asyncio.sleep(0.1)
        kinds = [m["type"] for m in device.messages]
        assert kinds == [contract.MSG_AUDIO_PCM, contract.MSG_AUDIO_GAIN]
        assert device.messages[1]["gain"] == pytest.approx((60 / 255) ** 2)
        server.answers = {}
        device.session.toggle()
        await device.until(STOPPING)
        await asyncio.sleep(0.05)
        assert not device.sim.speaking and device.sim.voice_level == 0
        assert contract.MSG_STOP_AUDIO in [m["type"] for m in device.messages]

    _use(scenario)


def test_what_the_microphone_hears() -> None:
    async def scenario(device: Device, server: Server) -> None:
        sounds = [bytes([i]) * FRAME for i in range(1, 11)]
        device.session.hear(b"\x07" * (FRAME - 2))  # not a frame
        server.sounds.clear()
        for sound in sounds:
            device.session.hear(sound)  # all at once: the last ones do not fit
        await asyncio.sleep(0.2)
        heard = [s for s in server.sounds if any(s)]
        assert heard == sounds[:8]
        server.sounds.clear()
        await asyncio.sleep(0.2)
        assert server.sounds == []  # the page has not been silent for long
        await asyncio.sleep(0.07)
        assert server.sounds == []
        await asyncio.sleep(0.12)  # half a second has passed
        assert server.sounds != []
        await asyncio.sleep(0.8)
        assert 20 <= len(server.sounds) and not any(map(any, server.sounds))
        assert {len(s) for s in server.sounds} == {FRAME}
        device.session.toggle()
        await device.until(READY)
        server.sounds.clear()
        device.session.hear(sounds[0])
        await asyncio.sleep(0.2)
        assert server.sounds == []
        # Nor is it sent in the next conversation.
        device.session.toggle()
        await device.until(LISTENING)
        await asyncio.sleep(1.5)
        assert server.sounds and not any(map(any, server.sounds))

    _use(scenario)


def test_the_screen_passes_the_microphone_on() -> None:
    async def scenario(device: Device, server: Server) -> None:
        device.screen.hear_pcm(b"\x05" * FRAME)
        await asyncio.sleep(0.1)
        assert b"\x05" * FRAME in server.sounds

    _use(scenario)


def test_a_conversation_cannot_begin_while_the_speaker_is_taken() -> None:
    async def scenario(device: Device, server: Server) -> None:
        del server.answers["session.close"]
        with device.session.other_sound():
            device.session.toggle()
            await device.until(STOPPING)
        assert server.sounds == []
        await server.send(type="session.closed")
        await _ended(device, server)

    _use(scenario, talk=False)


# -- tools ----------------------------------------------------------------- #
@pytest.mark.parametrize(
    "name, arguments, answer",
    [
        ("get_volume", "{}", "Current speaker volume is 120 (0-255)."),
        ("nothing", "{}", "Unknown function"),
        ("", "{}", "Unknown function"),
        ("ask", '{"text": "a"}', "Unknown function"),
        ("register_wakeword", "{}", "Unknown function"),
        ("get_volume", "", "Invalid function arguments"),
        ("get_volume", "{", "Invalid function arguments"),
        ("get_volume", "[]", "Invalid function arguments"),
        ("get_volume", "null", "Invalid function arguments"),
        ("set_volume", "{}", "Missing required argument"),
        ("set_volume", '{"volume": "9"}', "Incorrect argument type"),
        ("set_volume", '{"volume": 9.5}', "Incorrect argument type"),
        ("set_volume", '{"volume": null}', "Incorrect argument type"),
        ("set_volume", '{"volume": true}', "Incorrect argument type"),
        ("set_volume", '{"volume": 2147483648}', "Incorrect argument type"),
        ("timer_change", '{"time": -2147483649}', "Incorrect argument type"),
        ("timer_change", '{"time": -2147483648}', "Invalid timer duration"),
        ("set_avatar_expression", '{"expression": "Happy"}', "Invalid argument value"),
        ("timer", '{"time": 0, "action": "alarm"}', "Invalid timer duration"),
        ("timer", '{"time": -1, "action": "alarm"}', "Invalid timer duration"),
        ("timer", '{"time": 2147484, "action": "alarm"}', "Invalid timer duration"),
        ("timer", '{"time": 2147483, "action": "alarm"}', "アラーム設定成功。"),
        ("timer", '{"time": 5, "action": "shutdown"}', "5秒後にパワーオフします。"),
        ("timer", '{"time": 5, "action": "dance"}', "Invalid argument value"),
        ("timer_change", '{"time": -1}', "Invalid timer duration"),
        ("timer_change", '{"time": 0}', "No active timer"),
        ("timer_change", '{"time": 5}', "No active timer"),
    ],
)
def test_calls_and_their_answers(name, arguments, answer) -> None:
    async def main() -> str:
        return await Device(None).robot.use_tool(name, arguments)

    result = run(main())
    assert (json.loads(result)["error"] if result.startswith("{") else result) == answer


class Tools:
    """An MCP server with one tool, which returns its arguments."""

    def __init__(self, parameters: object, tool: dict | None = None) -> None:
        self.tools = [{"name": "t", "description": "d", "parameters": parameters} | (tool or {})]
        self.answer: str | None = None

    def has(self, name: str) -> bool:
        return name == "t"

    async def call(self, _name: str, args: dict) -> str:
        return json.dumps(args) if self.answer is None else self.answer


_TYPES = {
    "string": '"a"', "integer": "1", "number": "1.5", "boolean": "true",
    "object": "{}", "array": "[]",
}


@pytest.mark.parametrize("kind", [*_TYPES, "null", "?", None])
def test_the_types_of_arguments(kind) -> None:
    async def main() -> None:
        robot = Device(None).robot
        robot._servers = [Tools({"properties": {"a": {"type": kind}}})]
        fits = {
            k for k, value in _TYPES.items()
            if "error" not in await robot.use_tool("t", '{"a": %s}' % value)
        }
        expected = {"number": {"number", "integer"}}.get(kind, {kind})
        assert fits == (expected if kind in _TYPES else set(_TYPES))

    run(main())


@pytest.mark.parametrize(
    "schema, answer",
    [
        ({}, '{"a": 1}'),
        ({"required": ["a"], "properties": {"b": {"type": "string"}}}, '{"a": 1}'),
        ({"required": "b", "properties": []}, '{"a": 1}'),
        ({"properties": {"a": 5}}, '{"a": 1}'),
        ({"properties": {"a": {"enum": [2, 1]}}}, '{"a": 1}'),
        ({"properties": {"a": {"enum": "x"}}}, '{"a": 1}'),
        ({"properties": {"a": {"enum": []}}}, "Invalid argument value"),
        ({"required": ["a", "b"]}, "Missing required argument"),
        ({"required": [5]}, "Missing required argument"),
        ({"required": [["a"]]}, "Missing required argument"),
    ],
)
def test_the_rules_for_arguments(schema, answer) -> None:
    async def main() -> str:
        robot = Device(None).robot
        robot._servers = [Tools(schema)]
        return await robot.use_tool("t", '{"a": 1}')

    result = run(main())
    assert json.loads(result).get("error", result) == answer


@pytest.mark.parametrize(
    "answer, returned",
    [
        ("", '{"error":"Function returned no result"}'),
        ("あ" * 2730 + "a", "あ" * 2730 + "a"),
        ("あ" * 2730 + "ab", '{"error":"Tool result exceeds 8191 bytes"}'),
    ],
)
def test_results_without_text_and_with_too_much(answer, returned) -> None:
    async def main() -> None:
        robot = Device(None).robot
        robot._servers = [Tools({})]
        robot._servers[0].answer = answer
        assert await robot.use_tool("t", "{}") == returned

    run(main())


@pytest.mark.parametrize(
    "tool, taken",
    [
        ({}, True),
        ({"name": ""}, False),
        ({"name": 5}, False),
        ({"name": "a" * 127}, True),
        ({"name": "a" * 128}, False),
        ({"name": "あ" * 43}, False),
        ({"name": "timer"}, False),
        ({"parameters": None}, False),
        ({"parameters": []}, False),
        ({"description": "a" * 15_000}, True),
        ({"description": "a" * 24_000}, False),
    ],
)
def test_which_tools_the_device_takes(tool, taken) -> None:
    robot = Device(None).robot
    robot._servers = [Tools({"type": "object"}, tool)]
    assert (robot.tool_definitions() is not None) == taken


def test_a_tool_for_the_microphone_is_left_out() -> None:
    robot = Device(None).robot
    own = robot.tool_definitions()
    robot._servers = [Tools({}, {"name": "ask"})]
    assert robot.tool_definitions() == own
    robot._servers = [Tools({}, {"description": None})]
    assert robot.tool_definitions()[-1] == {
        "type": "function", "name": "t", "description": "null", "parameters": {}, "strict": False,
    }


# -- calls in a conversation ------------------------------------------------ #
def test_the_llm_goes_on_when_all_results_are_there() -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.backend("response.created", response={"id": "r"})
        await server.call("a")
        await server.call("b", "get_brightness", response_id=None)
        await asyncio.sleep(0.2)
        assert list(server.outputs()) == ["a", "b"]
        assert "response.create" not in server.got()
        await server.backend("response.completed", response={"id": "r"})
        await server.backend("response.completed", response={"id": "r"})
        await asyncio.sleep(0.2)
        assert server.got().count("response.create") == 1
        await server.call("c", response_id="r2")
        await server.backend("response.completed", response_id="r2")
        await asyncio.sleep(0.2)
        assert server.got().count("response.create") == 2
        assert device.text == LISTENING

    _use(scenario)


def test_the_llm_waits_for_a_slow_tool(monkeypatch) -> None:
    async def scenario(device: Device, server: Server) -> None:
        async def slow(_name: str, _text: str) -> str:
            await asyncio.sleep(1)
            return "ok"

        monkeypatch.setattr(device.robot, "use_tool", slow)
        await server.call("a")
        await server.backend("response.completed", response_id="r")
        await asyncio.sleep(0.8)
        assert server.got() == ["session.start"]
        await asyncio.sleep(0.4)
        assert server.got()[1:] == ["response.item.create", "response.create"]
        assert server.outputs() == {"a": "ok"}

    _use(scenario)


def test_two_delegations_wait_for_each_other() -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.call("a", delegation="d1")
        await server.call("b", delegation="d2")  # the same response id
        await server.backend("response.completed", "d1", response_id="r")
        await asyncio.sleep(0.2)
        assert "response.create" not in server.got()
        await server.backend("response.completed", "d2", response_id="r")
        await asyncio.sleep(0.2)
        assert server.got().count("response.create") == 1

    _use(scenario)


def test_a_call_without_a_response_belongs_to_the_latest() -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.backend("response.created", response_id="r1")
        await server.backend("response.created", response_id="r2")
        await server.backend("response.created", "other", response_id="r3")
        await server.call("a", response_id=None)
        await server.backend("response.completed", response_id="r1")
        await asyncio.sleep(0.2)
        assert "response.create" not in server.got()
        await server.backend("response.completed", response_id="r2")
        await asyncio.sleep(0.2)
        assert "response.create" in server.got()
        await server.backend("response.created")  # but a new one needs its id
        await _ended(device, server)

    _use(scenario)


def test_calls_after_the_end_are_not_carried_out() -> None:
    async def scenario(device: Device, server: Server) -> None:
        server.answers = {}
        device.session.toggle()
        await device.until(STOPPING)
        await server.call("a", "set_volume", '{"volume": 5}')
        await asyncio.sleep(0.2)
        assert (device.robot.volume, server.outputs()) == (120, {})

    _use(scenario)


def test_a_repeated_call_runs_once() -> None:
    async def scenario(device: Device, server: Server) -> None:
        for response in ("r", "r", None):
            await server.call("a", response_id=response)
        await asyncio.sleep(0.2)
        assert server.got() == ["session.start", "response.item.create"]
        assert device.text == LISTENING

    _use(scenario)


@pytest.mark.parametrize("change", [{"delegation": "other"}, {"response_id": "other"}])
def test_a_repeated_call_from_elsewhere_ends_the_conversation(change) -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.call("a")
        await server.call("a", **change)
        await _ended(device, server)

    _use(scenario)


@pytest.mark.parametrize(
    "event",
    [
        {"kind": "error"},
        {"kind": "response.failed", "response_id": "r"},
        {"kind": "response.incomplete", "response_id": "r"},
        {"kind": "response.cancelled", "response_id": "r"},
        {"kind": "response.created"},
        {"kind": "response.completed"},  # of which response?
        {"kind": "response.created", "response_id": "r", "delegation": None},
        {"kind": "response.created", "response_id": "r" * 128},
        {"kind": "response.created", "response_id": "r", "delegation": "d" * 128},
    ],
)
def test_events_that_end_the_conversation(event) -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.backend(**event)
        await _ended(device, server)

    _use(scenario)


@pytest.mark.parametrize(
    "event",
    [
        {"kind": "response.output_text.delta"},
        {"kind": "response.created", "response_id": "r" * 127, "delegation": "d" * 127},
        {"kind": "response.output_item.done", "response_id": "r", "item": {"type": "message"}},
        {"kind": "response.output_item.done", "response_id": "r"},
        {"kind": None},
    ],
)
def test_events_without_a_call(event) -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.backend(**event)
        await asyncio.sleep(0.2)
        assert (device.text, server.got()) == (LISTENING, ["session.start"])

    _use(scenario)


@pytest.mark.parametrize("call_id, taken", [("", False), ("a" * 127, True), ("a" * 128, False)])
def test_the_length_of_a_call_id(call_id, taken) -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.call(call_id)
        await asyncio.sleep(0.2)
        assert (call_id in server.outputs(), device.text == LISTENING) == (taken, taken)

    _use(scenario)


@pytest.mark.parametrize(
    "name, arguments, refused",
    [("n" * 127, "", False), ("n" * 128, "", True), ("n", " " * 4095, False), ("n", " " * 4096, True)],
)
def test_the_length_of_a_call(name, arguments, refused) -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.call("a", name, arguments)
        await asyncio.sleep(0.2)
        assert ("exceeds size limit" in server.outputs()["a"]) == refused
        assert device.text == LISTENING

    _use(scenario)


@pytest.mark.parametrize("calls", [True, False])
def test_the_greatest_number_of_calls_and_responses(calls) -> None:
    async def scenario(device: Device, server: Server) -> None:
        async def add(i: int) -> None:
            if calls:
                await server.call(str(i), "n" * 128)
            else:
                await server.backend("response.created", response_id=str(i))

        for i in range(128):
            await add(i)
        await asyncio.sleep(1)
        assert device.text == LISTENING
        await add(0)  # known already
        await asyncio.sleep(0.1)
        assert device.text == LISTENING
        await add(128)
        await _ended(device, server)

    _use(scenario)


def test_a_tool_that_fails_does_not_stop_the_others(monkeypatch) -> None:
    async def scenario(device: Device, server: Server) -> None:
        async def broken(_name: str, _text: str) -> str:
            raise RuntimeError

        with monkeypatch.context() as patch:
            patch.setattr(device.robot, "use_tool", broken)
            await server.call("a")
            await asyncio.sleep(0.2)
        await server.call("b")
        await asyncio.sleep(0.2)
        assert "no result" in server.outputs()["a"]
        assert "volume" in server.outputs()["b"]

    _use(scenario)


def test_waiting_calls_are_dropped_with_the_conversation(monkeypatch) -> None:
    async def scenario(device: Device, server: Server) -> None:
        names = []

        async def slow(name: str, _text: str) -> str:
            names.append(name)
            await asyncio.sleep(8)  # longer than until the next connection
            return "ok"

        monkeypatch.setattr(device.robot, "use_tool", slow)
        await server.call("a", "one")
        await server.call("b", "two")
        await asyncio.sleep(0.1)
        device.session.toggle()
        await device.until(READY)
        device.session.toggle()
        await asyncio.sleep(1)
        assert device.text == READY  # until the tool has finished
        await device.until(LISTENING)
        await asyncio.sleep(0.2)
        assert (names, server.outputs()) == (["one"], {})

    _use(scenario)


# -- screen ---------------------------------------------------------------- #
def test_the_presses_on_the_talk_page() -> None:
    async def scenario(device: Device, server: Server) -> None:
        sounds: list[str] = []
        device.sim.play_sound = lambda name, volume=None: sounds.append(name)
        assert device.sim.head_fixed
        await device.screen.press(contract.AREA_HEAD)
        assert not device.sim.head_fixed
        await device.screen.press(contract.AREA_LISTEN)
        await device.until(LISTENING)
        await asyncio.sleep(0.1)
        assert sounds == [contract.SOUND_BEEP] * 2
        await device.screen.press(contract.AREA_HEAD)
        assert device.sim.head_fixed
        await device.screen.press(contract.AREA_LISTEN)
        await device.until(READY)
        assert server.got() == ["session.start", "session.close"]
        assert len(sounds) == 2  # the conversation has the speaker

    _use(scenario, talk=False)


def test_the_code_goes_away_with_a_reset() -> None:
    async def scenario(device: Device, server: Server) -> None:
        device.robot.start_timer(0.5, tools.ALARM)
        await asyncio.sleep(7)
        await device.screen.press(contract.AREA_QR)
        await asyncio.sleep(0.2)
        assert device.sim.panel == device.robot.url  # also after a countdown
        device.sim.reset()
        await asyncio.sleep(0.2)
        assert device.sim.panel == ""

    _use(scenario, talk=False)


def test_another_page_ends_the_conversation_until_it_is_back() -> None:
    async def scenario(device: Device, server: Server) -> None:
        await device.screen.press(contract.AREA_QR)
        await device.screen.press(contract.AREA_NEXT_PAGE)
        assert device.sim.page == "status"
        assert server.got() == ["session.start", "session.close"]
        await asyncio.sleep(8)
        assert len(server.requests) == 1
        assert device.sim.panel.startswith("Firmware")
        await device.screen.press(contract.AREA_TAB_AI)
        await asyncio.sleep(0.1)
        assert "OpenAI GPT-Live" in device.sim.panel
        await device.screen.press(contract.AREA_PREVIOUS_PAGE)
        await device.until(READY)
        assert (device.sim.page, device.sim.panel) == ("talk", "")
        assert len(server.requests) == 2
        await device.talk()

    _use(scenario)


def test_the_page_waits_for_a_tool(monkeypatch) -> None:
    async def scenario(device: Device, server: Server) -> None:
        async def slow(_name: str, _text: str) -> str:
            await asyncio.sleep(2)
            return "ok"

        monkeypatch.setattr(device.robot, "use_tool", slow)
        await server.call("a")
        await asyncio.sleep(0.1)
        turning = asyncio.create_task(device.screen.press(contract.AREA_NEXT_PAGE))
        await asyncio.sleep(1)
        assert device.sim.page == contract.PAGE_TALK
        assert server.got()[-1] == "session.close"
        await turning
        assert device.sim.page == "status"
        assert server.outputs() == {}

    _use(scenario)


def test_a_restart_while_the_page_waits_for_the_end() -> None:
    async def scenario(device: Device, server: Server) -> None:
        server.answers = {}
        turning = asyncio.create_task(device.screen.press(contract.AREA_NEXT_PAGE))
        await device.until(STOPPING)
        device.sim.reset()
        await asyncio.wait_for(turning, 5)
        assert device.sim.page == contract.PAGE_TALK
        await device.until(READY)

    _use(scenario)


def test_the_alarm_rings_only_while_the_speaker_is_free() -> None:
    async def scenario(device: Device, server: Server) -> None:
        def alarms() -> int:
            return sounds.count(contract.SOUND_ALARM)

        sounds: list[str] = []
        play = device.sim.play_sound
        device.sim.play_sound = lambda name, volume=None: (sounds.append(name), play(name, volume))
        device.robot.start_timer(2.5, tools.ALARM)
        await asyncio.sleep(1)
        assert device.sim.panel == "Alarm countdown: 1"
        assert alarms() == 0
        await asyncio.sleep(2)
        assert (device.sim.panel, alarms()) == ("", 1)
        assert device.session._other_sounds == 1
        await asyncio.sleep(live.ALARM_S)
        assert device.session._other_sounds == 0

        await device.talk()
        device.robot.start_timer(1, tools.ALARM)
        await asyncio.sleep(2)
        assert (device.text, device.sim.panel, alarms()) == (LISTENING, "", 1)
        await asyncio.sleep(1)
        device.session.toggle()
        await device.until(READY)
        assert alarms() == 1

    _use(scenario, talk=False)


def test_a_reset_while_the_page_turns() -> None:
    async def scenario(device: Device, server: Server) -> None:
        turning = asyncio.create_task(device.screen.press(contract.AREA_NEXT_PAGE))
        while not device.sim.page_turn:
            await asyncio.sleep(0.02)
        device.sim.reset()
        await turning
        assert device.sim.page == contract.PAGE_TALK
        await device.until(READY)

    _use(scenario, talk=False)


@pytest.mark.parametrize(
    "url", ["http://me:my-password@h?key=my-key", "me:my-password@h", "ws://me:my-password@h:x"]
)
def test_a_wrong_address_is_told_without_secrets(url, server_log) -> None:
    async def main() -> None:
        device = Device(url)
        tasks = [asyncio.create_task(part.run()) for part in (device.sim, device.robot)]
        await asyncio.sleep(1)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        assert [e["ok"] for e in device.sim.traffic.entries] == [False]
        assert "my-" not in str(device.sim.traffic.entries)

    run(main())
    assert "接続できませんでした" in server_log.text and "my-" not in server_log.text


# -- start ----------------------------------------------------------------- #
@pytest.mark.parametrize("llm, seconds", [
    ({}, 1),
    ({"type": 3}, 4),  # Gemini
    ({"mcpServers": [{"name": "m", "disabled": True, "url": "u", "port": 1}]}, 4),
])
def test_how_long_a_restart_takes(llm: dict, seconds: float) -> None:
    async def scenario() -> None:
        device = Device(None)
        device.robot.config.save({"ex": {"llm": llm}})
        tasks = [asyncio.create_task(part.run()) for part in (device.sim, device.robot)]
        await device.robot.restart()
        start = device.sim.t
        while not device.robot.started:
            await asyncio.sleep(0.01)
        assert device.sim.t - start == pytest.approx(seconds, abs=0.2)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    run(scenario())


@pytest.mark.parametrize("kind, ready", [(0, True), (1, False), (2, False), (3, True)])
def test_the_services_that_have_a_role(kind: int, ready: bool) -> None:
    device = Device(None)
    device.robot.config.save({"ex": {"llm": {"type": kind}}})
    device.sim.reset()
    assert device.robot.llm_ready == ready


def test_a_silent_mcp_server_is_given_up_after_half_a_minute() -> None:
    async def silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read()
        writer.close()

    async def scenario() -> None:
        async with await asyncio.start_server(silent, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            device = Device(None)
            entry = {"name": "m", "disabled": False, "url": "127.0.0.1", "port": port}
            device.robot.config.save({"ex": {"llm": {"mcpServers": [entry]}}})
            device.sim.reset()
            running = asyncio.create_task(device.robot.run())
            for seconds, started in ((0, False), (29.9, False), (0.2, True)):
                device.pass_time(seconds)
                await asyncio.sleep(0.5)
                assert device.robot.started == started
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)

    run(scenario())


# -- what one test for each case shows --------------------------------------- #
def test_a_connection_that_ends_while_nobody_talks_is_noticed() -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.ws.close()
        await device.reconnect()
        assert len(server.requests) == 2

    _use(scenario, talk=False)


def test_each_loss_of_the_server_is_noted_once() -> None:
    async def main() -> None:
        async with serve(Server(), "127.0.0.1", 0) as listening:
            port = listening.sockets[0].getsockname()[1]
        device = Device(f"ws://127.0.0.1:{port}")
        tasks = [asyncio.create_task(part.run()) for part in (device.sim, device.robot)]
        for count in (1, 2):
            await asyncio.sleep(12)
            errors = [e for e in device.sim.traffic.entries if not e["ok"]]
            assert len(errors) == count
            async with serve(Server(), "127.0.0.1", port):
                await device.until(READY)
            await device.until(CONNECTING)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    run(main())


def test_the_log_has_all_messages_but_the_sound() -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.send(type="session.output_audio.delta", delta="AAA=")  # two bytes
        await server.send(kind="x")
        await asyncio.sleep(0.5)
        assert server.sounds
        assert [entry["title"] for entry in device.sim.traffic.entries] == [
            "送信 session.start", "受信 session.started", "受信 ?",
        ]

    _use(scenario)


def test_the_pages_are_told_only_about_changes() -> None:
    async def scenario(device: Device, server: Server) -> None:
        told = []
        keep = device.sim._broadcast

        async def look(message: dict) -> None:
            if message["type"] == contract.MSG_STATE:
                told.append(device.sim.conversation)
            await keep(message)

        device.sim._broadcast = look
        await asyncio.sleep(1)
        assert told == []
        await device.talk()
        assert told == [contract.CONVERSATION_CONNECTING, contract.CONVERSATION_LISTENING]

    _use(scenario, talk=False)


def test_a_reset_ends_a_tool_and_the_next_one_runs(monkeypatch) -> None:
    async def scenario(device: Device, server: Server) -> None:
        done = []

        async def slow(name: str, _text: str) -> str:
            await asyncio.sleep(1)
            done.append(name)
            return "ok"

        monkeypatch.setattr(device.robot, "use_tool", slow)
        await server.call("a", "one")
        await asyncio.sleep(0.5)
        device.sim.reset()
        await device.talk()
        await asyncio.sleep(1)
        await server.call("b", "two")
        await asyncio.sleep(1.5)
        assert (done, server.outputs()) == (["two"], {"b": "ok"})

    _use(scenario)


def test_the_countdown_is_shown_on_the_talk_page_only() -> None:
    async def scenario(device: Device, server: Server) -> None:
        device.robot.start_timer(30, tools.ALARM)
        await device.screen.press(contract.AREA_NEXT_PAGE)
        await asyncio.sleep(0.5)
        assert device.robot.window == ""
        await device.screen.press(contract.AREA_PREVIOUS_PAGE)
        await asyncio.sleep(0.5)
        assert device.sim.panel.startswith("Alarm countdown: 2")

    _use(scenario, talk=False)


def test_the_alarm_waits_for_the_talk_page() -> None:
    async def scenario(device: Device, server: Server) -> None:
        sounds: list[str] = []
        device.sim.play_sound = lambda name, volume=None: sounds.append(name)
        with device.sim.occupy():
            device.robot.start_timer(30, tools.ALARM)
            await asyncio.sleep(0.2)
            assert device.robot.window == ""  # it has something else to do
        device.robot.start_timer(1, tools.ALARM)
        await device.screen.press(contract.AREA_NEXT_PAGE)
        await asyncio.sleep(2)
        assert sounds == []
        await device.screen.press(contract.AREA_PREVIOUS_PAGE)
        await asyncio.sleep(0.2)
        assert sounds == [contract.SOUND_ALARM]

    _use(scenario, talk=False)


def test_a_tool_that_no_server_has_is_the_robots_and_the_pages_see_it() -> None:
    class Other:
        tools: list[dict] = []

        def has(self, _name: str) -> bool:
            return False

    async def scenario(device: Device, server: Server) -> None:
        states = []

        async def keep(message: dict) -> None:
            if message["type"] == contract.MSG_STATE:
                states.append(message["brightness"])

        device.sim._broadcast = keep
        device.robot._servers = [Other()]
        await device.robot.use_tool("set_brightness", '{"brightness": 63}')
        assert states == [50]

    _use(scenario, talk=False)


def test_a_beginning_that_fails_ends_the_connection_at_once(monkeypatch) -> None:
    async def scenario(device: Device, server: Server) -> None:
        monkeypatch.setattr(device.robot, "tool_definitions", lambda: None)
        device.session.toggle()
        await asyncio.sleep(0.3)
        assert device.text == CONNECTING

    _use(scenario, talk=False)


def test_speech_without_content_changes_nothing() -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.send(type="session.output_audio.delta", delta="")
        await asyncio.sleep(0.2)
        assert device.text == LISTENING

    _use(scenario)


def test_it_tries_to_connect_every_five_seconds_once_it_has_started(monkeypatch) -> None:
    tried = []

    async def refused(*_args, **_options):
        tried.append(device_of[0].sim.t)
        raise OSError("refused")

    monkeypatch.setattr(live, "connect", refused)
    device_of = []

    async def main() -> None:
        device = Device("ws://127.0.0.1:1")
        device_of.append(device)
        tasks = [asyncio.create_task(part.run()) for part in (device.sim, device.robot)]
        await device.robot.restart()
        await asyncio.sleep(12)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    run(main())
    assert tried == [pytest.approx(second, abs=0.1) for second in (1, 6, 11)]


def test_a_running_timer_can_be_changed() -> None:
    async def main() -> None:
        robot = Device(None).robot
        robot.start_timer(5, tools.ALARM)
        assert "error" not in await robot.use_tool("timer_change", '{"time": 9}')
        assert robot.timer.end - robot.sim.t == 9

    run(main())


def test_the_log_shows_what_cannot_be_read() -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.ws.send("{")
        await device.until(CONNECTING)
        wrong = [e for e in device.sim.traffic.entries if not e["ok"]]
        assert [(e["title"], e["request"]) for e in wrong] == [("受信 ?", "{")]

    _use(scenario)


def test_the_pages_are_told_that_the_head_is_let_go_and_that_the_time_is_up() -> None:
    async def scenario(device: Device, server: Server) -> None:
        told = []

        async def keep(message: dict) -> None:
            if message["type"] == contract.MSG_STATE:
                told.append((device.sim.head_fixed, device.sim.panel.partition(":")[0]))

        device.sim._broadcast = keep
        await device.screen.press(contract.AREA_HEAD)
        assert told == [(False, "")]
        device.robot.start_timer(0.5, tools.ALARM)
        await asyncio.sleep(1)
        assert told[1:] == [(False, "Alarm countdown"), (False, "")]

    _use(scenario, talk=False)


def test_the_volume_makes_the_mouth_smaller() -> None:
    async def scenario(device: Device, server: Server) -> None:
        device.robot.volume = 128
        await server.send(type="session.output_audio.delta", delta=_delta(48_000))
        await asyncio.sleep(0.3)
        assert device.sim.voice_level == pytest.approx(0x4000 * (128 / 255) ** 2 / 15000, abs=1e-3)

    _use(scenario)


@pytest.mark.parametrize("more, taken", [(0, True), (1, False)])
def test_the_tools_together_may_have_24_kib(more: int, taken: bool) -> None:
    robot = Device(None).robot
    robot._servers = [Tools({"type": "object"}, {"description": ""})]
    size = len(json.dumps(
        robot.tool_definitions(), ensure_ascii=False, separators=(",", ":")).encode())
    robot._servers = [Tools({"type": "object"}, {"description": "a" * (24 * 1024 - size + more)})]
    assert (robot.tool_definitions() is not None) == taken


def test_the_settings_of_a_conversation() -> None:
    async def scenario(device: Device, server: Server) -> None:
        session = server.received[0]["session"]
        assert (session["model"], session["store"]) == ("gpt-live-1", False)
        assert session["audio"] == {
            "format": {"type": "audio/pcm", "rate": 24000}, "output": {"voice": "marin"},
        }
        delegation = session["delegation"]
        backend = delegation["responses"]
        assert (delegation["type"], backend["tool_choice"]) == ("responses", "auto")
        assert backend["parallel_tool_calls"] is False
        assert backend["tools"][0] == {"type": "web_search"}

    _use(scenario)


def test_an_event_in_a_message_of_another_kind_does_not_count() -> None:
    async def scenario(device: Device, server: Server) -> None:
        await server.send(type="other", delegation_id="d", event={"type": "error"})
        await asyncio.sleep(0.2)
        assert device.text == LISTENING

    _use(scenario)


def test_a_long_pause_does_not_make_more_silence_than_the_device_keeps() -> None:
    async def scenario(device: Device, server: Server) -> None:
        await asyncio.sleep(0.5)
        server.sounds.clear()
        device.pass_time(10)
        await asyncio.sleep(0.1)
        assert len(server.sounds) <= 8 + 7

    _use(scenario)


def test_without_an_address_it_never_tries_to_connect(monkeypatch) -> None:
    tried = []

    async def connect(*args, **_options):
        tried.append(args)
        raise OSError

    monkeypatch.setattr(live, "connect", connect)

    async def main() -> None:
        device = Device(None)
        tasks = [asyncio.create_task(part.run()) for part in (device.sim, device.robot)]
        await asyncio.sleep(6)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    run(main())
    assert tried == []
