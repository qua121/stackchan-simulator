"""Whole conversations of the product, seen from its servers. Expected: the official
firmware (xiaozhi-esp32 ``application.cc``, ``websocket_protocol.cc`` and ``ota.cc``)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import struct
import time
from collections.abc import Awaitable, Callable

import pytest
from virtual_time import run
from websockets.asyncio.server import ServerConnection, serve

from stackchan_sim.web import contract, m5stack_agent, m5stack_mcp
from stackchan_sim.web.m5stack_agent import AgentClient
from stackchan_sim.web.simloop import SimLoop

pytestmark = pytest.mark.usefixtures("dead_proxy")

IDLE, CONNECTING = contract.CONVERSATION_IDLE, contract.CONVERSATION_CONNECTING
LISTENING, SPEAKING = contract.CONVERSATION_LISTENING, contract.CONVERSATION_SPEAKING
HELLO = {"type": "hello", "transport": "websocket", "session_id": "s"}


class Talk:
    """The device, and a conversation server that answers a hello with ``hello``."""

    def __init__(self, hello: dict | None = HELLO, **settings) -> None:
        self.hello, self.settings = hello, settings
        self.pages: list[dict] = []  # what the dashboard's pages have got
        self.lines: list[ServerConnection] = []  # to the server, the last one is in use
        self.texts: list[str] = []  # from the device
        self.sounds: list[tuple[float, bytes]] = []

    async def _hear(self, message: dict) -> None:
        self.pages.append(message)

    async def _serve(self, line: ServerConnection) -> None:
        self.lines.append(line)
        async for message in line:
            if isinstance(message, bytes):
                self.sounds.append((time.perf_counter(), message))
                continue
            self.texts.append(message)
            if self.hello is not None and self.sent[-1]["type"] == "hello":
                await self.say(self.hello)

    @property
    def sent(self) -> list[dict]:
        return [json.loads(text) for text in self.texts]

    @property
    def state(self) -> str:
        return self.sim.conversation

    @property
    def face(self) -> str:
        return contract.EXPRESSION_BY_INDEX[self.sim.expression]

    async def say(self, *messages: dict | str | bytes) -> None:
        for message in messages:
            data = json.dumps(message) if isinstance(message, dict) else message
            await self.lines[-1].send(data)
        await asyncio.sleep(0.05)

    async def press(self) -> None:
        """Press the face, long enough after the last time."""
        await asyncio.sleep(m5stack_agent._PRESS_INTERVAL_S)
        await self.agent.press()
        await asyncio.sleep(0.1)

    async def _main(self, scenario: Callable[[Talk], Awaitable[None]]) -> None:
        self.sim = SimLoop(self._hear, profile="m5stack")
        async with serve(self._serve, "127.0.0.1", 0, max_size=None) as server:
            port = server.sockets[0].getsockname()[1]
            self.agent = AgentClient(self.sim, f"ws://127.0.0.1:{port}")
            self.agent._settings |= self.settings  # as a configuration server's
            running = asyncio.create_task(self.agent.run())
            await self.press()
            try:
                await scenario(self)
            finally:
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)

    def play(self, scenario: Callable[[Talk], Awaitable[None]]) -> None:
        run(self._main(scenario))


START, STOP = ({"type": "tts", "state": state} for state in ("start", "stop"))


def test_what_is_left_of_a_speech_is_not_played_after_the_next_one_began() -> None:
    async def scenario(talk: Talk) -> None:
        talk.pages.clear()
        await talk.say(START, b"sound")
        kinds = [m["type"] for m in talk.pages if m["type"] in ("audio", "stop_audio")]
        assert kinds == [contract.MSG_STOP_AUDIO, contract.MSG_AUDIO]

    Talk().play(scenario)


def test_a_restart_ends_the_sound(monkeypatch) -> None:
    async def scenario(talk: Talk) -> None:
        await talk.say(START, b"sound")
        talk.pages.clear()
        await talk.say({"type": "system", "command": "reboot"})
        await asyncio.sleep(5)
        assert contract.MSG_STOP_AUDIO in [m["type"] for m in talk.pages]

    Talk().play(scenario)


def test_another_hello_during_the_conversation() -> None:
    """The device keeps the event of it, so the next connection need not wait for one."""

    async def scenario(talk: Talk) -> None:
        await talk.say({**HELLO, "session_id": "two"})
        await talk.say(START, STOP)
        await asyncio.sleep(0.1)
        assert (talk.sent[-1]["type"], talk.sent[-1]["session_id"]) == ("listen", "two")
        await talk.press()
        assert talk.state == IDLE
        talk.hello = None
        await talk.press()
        assert (talk.state, len(talk.lines)) == (LISTENING, 2)

    Talk().play(scenario)


def test_a_hello_without_a_session_keeps_the_last_one() -> None:
    async def scenario(talk: Talk) -> None:
        await talk.say({**HELLO, "session_id": "one"})
        await talk.lines[-1].close()
        await asyncio.sleep(0.1)
        talk.hello = {name: value for name, value in HELLO.items() if name != "session_id"}
        await talk.press()
        assert len(talk.lines) == 2
        assert (talk.sent[-1]["type"], talk.sent[-1]["session_id"]) == ("listen", "one")

    Talk().play(scenario)


def test_speech_that_comes_before_the_hello() -> None:
    class Hasty(Talk):
        async def _serve(self, line: ServerConnection) -> None:
            for message in (START, {"type": "tts", "state": "sentence_start", "text": "やあ"}):
                await line.send(json.dumps(message))
            await super()._serve(line)

    async def scenario(talk: Talk) -> None:
        assert (talk.state, talk.sim.speech_text) == (SPEAKING, "やあ")

    Hasty().play(scenario)


def test_the_line_breaks_while_a_tool_works(monkeypatch) -> None:
    async def slow(_sim: SimLoop, question: str) -> str:
        await asyncio.sleep(1)
        return question

    name = "self.camera.take_photo"
    tool = (slow, "", {"question": {"type": "string"}})
    monkeypatch.setitem(m5stack_mcp._TOOLS, name, tool)
    call = {"name": name, "arguments": {"question": "?"}}
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}

    async def scenario(talk: Talk) -> None:
        await talk.say({"type": "mcp", "payload": payload})
        talk.lines[-1].transport.abort()
        await asyncio.sleep(1.3)
        assert talk.state == IDLE
        await talk.press()
        await asyncio.sleep(0.5)
        assert talk.state == LISTENING
        assert "mcp" not in [message["type"] for message in talk.sent]

    Talk().play(scenario)


# -- the beginning ------------------------------------------------------------------- #
def test_what_the_device_says_first() -> None:
    async def scenario(talk: Talk) -> None:
        headers = talk.lines[0].request.headers
        assert headers["Protocol-Version"] == "1"
        assert headers["Device-Id"] == m5stack_mcp.MAC
        assert headers["Client-Id"] == talk.sim.memory.uuid
        assert "Authorization" not in headers
        hello, listen = talk.sent
        assert hello == {
            "type": "hello", "version": 1, "features": {"mcp": True, "glyph_push": False},
            "transport": "websocket",
            "audio_params": {
                "format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60,
            },
        }
        assert listen == {
            "session_id": "s", "type": "listen", "state": "start", "mode": "auto",
        }
        assert talk.state == LISTENING

    Talk().play(scenario)


@pytest.mark.parametrize("settings, version, authorization", [
    ({"token": "t"}, 1, "Bearer t"),
    ({"token": "Basic t"}, 1, "Basic t"),
    ({"token": 5}, 1, None),
    ({"version": 0}, 1, None),
    ({"version": "2"}, 1, None),
    ({"version": 2}, 2, None),
    ({"version": 9}, 9, None),
])
def test_the_settings_of_the_connection(settings, version: int, authorization) -> None:
    async def scenario(talk: Talk) -> None:
        headers = talk.lines[0].request.headers
        assert headers["Protocol-Version"] == str(version)
        assert headers.get("Authorization") == authorization
        assert talk.sent[0]["version"] == version

    Talk(**settings).play(scenario)


@pytest.mark.parametrize("url", ["", 5, "http://127.0.0.1:1"])
def test_an_address_that_is_none(url: str | int) -> None:
    async def scenario(talk: Talk) -> None:
        assert (talk.state, talk.face) == (IDLE, "neutral")
        assert talk.sim.speech_text.startswith(m5stack_agent.NOT_CONNECTED_TEXT)
        assert talk.lines == []

    Talk(url=url).play(scenario)


@pytest.mark.parametrize("hello", [
    {**HELLO, "transport": "udp"}, {"type": "hello"}, {**HELLO, "type": "Hello"}, None,
])
def test_no_hello_of_the_server(hello: dict | None, monkeypatch) -> None:
    timeout = m5stack_agent._HELLO_TIMEOUT_S
    assert timeout == 10
    if hello is not None:  # the last case waits as long as the device
        timeout = 0.5
        monkeypatch.setattr(m5stack_agent, "_HELLO_TIMEOUT_S", timeout)

    async def scenario(talk: Talk) -> None:
        assert talk.state == CONNECTING
        await asyncio.sleep(timeout - 0.2)
        assert talk.state == CONNECTING
        await asyncio.sleep(0.2)
        assert (talk.state, talk.sim.speech_text) == (IDLE, m5stack_agent.TIMEOUT_TEXT)
        assert talk.lines[0].state.name == "OPEN"
        talk.hello = HELLO
        await talk.press()
        assert len(talk.lines) == 2 and talk.lines[0].state.name == "CLOSED"
        # The end of the old connection makes it idle, and the new one stays.
        assert talk.state == IDLE
        await talk.press()
        assert talk.state == LISTENING and len(talk.lines) == 2

    Talk(hello).play(scenario)


def test_a_connection_that_was_silent_for_two_minutes_counts_as_lost(monkeypatch) -> None:
    """``IsTimeout`` compares whole seconds."""
    monkeypatch.setattr(m5stack_agent, "_HELLO_TIMEOUT_S", 0.5)

    async def idle_but_connected(talk: Talk) -> None:
        await asyncio.sleep(0.6)
        talk.hello = HELLO
        await talk.press()  # the end of the old connection makes it idle again
        assert (talk.state, len(talk.lines)) == (IDLE, 2)

    async def soon(talk: Talk) -> None:
        await idle_but_connected(talk)
        await asyncio.sleep(100)
        await talk.say({"type": "llm"})  # any message will do
        await asyncio.sleep(118)
        await talk.press()
        assert (talk.state, len(talk.lines)) == (LISTENING, 2)

    async def late(talk: Talk) -> None:
        await idle_but_connected(talk)
        await asyncio.sleep(121)
        await talk.press()
        assert len(talk.lines) == 3

    for scenario in (soon, late):
        Talk(None).play(scenario)


@pytest.mark.parametrize("audio, rate, frame_s", [
    ({}, 24000, 0.06),
    (None, 24000, 0.06),
    ({"sample_rate": "16000", "frame_duration": None}, 24000, 0.06),
    ({"sample_rate": 0, "frame_duration": -20}, 24000, 0.06),
    ({"sample_rate": 16000.9, "frame_duration": 20}, 16000, 0.02),
])
def test_the_sound_that_the_server_announces(audio, rate: int, frame_s: float) -> None:
    async def scenario(talk: Talk) -> None:
        await talk.say(START, b"sound")
        (message,) = [m for m in talk.pages if m["type"] == contract.MSG_AUDIO]
        assert message == contract.audio_message(b"sound", rate, talk.sim.output_volume)
        start = time.perf_counter()
        await talk.lines[-1].send(b"more")
        await asyncio.sleep(0.01)
        assert talk.agent._playing_until - start == pytest.approx(frame_s, abs=0.015)

    Talk({**HELLO, "audio_params": audio}).play(scenario)


# -- presses --------------------------------------------------------------------------- #
def test_presses_during_a_conversation() -> None:
    async def scenario(talk: Talk) -> None:
        await talk.say(START)
        await talk.press()
        assert talk.sent[-1] == {"session_id": "s", "type": "abort"}
        assert talk.state == SPEAKING  # until the server ends it
        await talk.say(STOP)
        await asyncio.sleep(1.8)
        await talk.agent.press()  # too soon after the last one
        await asyncio.sleep(0.1)
        assert talk.state == LISTENING
        await talk.agent.press()
        await asyncio.sleep(0.1)
        assert talk.state == IDLE
        assert talk.lines[0].state.name == "CLOSED"
        await talk.press()
        assert talk.state == LISTENING and len(talk.lines) == 2
        await talk.press()
        talk.hello = None
        await talk.press()
        assert talk.state == CONNECTING  # the hello of last time does not count

    Talk().play(scenario)


def test_the_connection_ends_with_the_program() -> None:
    async def scenario(talk: Talk) -> None:
        running = asyncio.create_task(talk.agent.run())
        await asyncio.sleep(0.05)
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        assert talk.lines[0].state.name == "CLOSED"

    Talk().play(scenario)


def test_presses_that_do_nothing() -> None:
    async def scenario(talk: Talk) -> None:
        talk.sim.reminders.notices.append("tea")
        await talk.press()
        assert talk.state == LISTENING
        talk.sim.reminders.notices.clear()
        await talk.press()
        assert talk.state == IDLE
        talk.sim.upgrading = True
        await talk.press()
        assert talk.state == IDLE

    Talk().play(scenario)


def test_the_end_of_an_old_connection_and_a_press() -> None:
    async def scenario(talk: Talk) -> None:
        talk.sim.main_task.schedule(talk.agent._notice_the_end)
        await asyncio.sleep(0.1)
        assert talk.state == IDLE  # though the new one goes on
        await talk.say(STOP)
        assert talk.state == IDLE
        await talk.press()
        assert talk.state == LISTENING and len(talk.lines) == 1

    Talk().play(scenario)


def test_an_old_connection_that_ends_late(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m5stack_agent, "_HELLO_TIMEOUT_S", 0.5)

    async def scenario(talk: Talk) -> None:
        talk.lines[0].transport.pause_reading()  # so that it does not say goodbye
        await asyncio.sleep(1)
        talk.hello = HELLO
        await talk.press()
        assert talk.state == LISTENING
        await asyncio.sleep(2)
        assert talk.state == IDLE
        await talk.press()
        assert talk.state == LISTENING and len(talk.lines) == 2
        talk.lines[0].transport.abort()

    Talk(None).play(scenario)


def test_a_restart_forgets_the_version() -> None:
    async def scenario(talk: Talk) -> None:
        talk.sim.reset()
        talk.agent._settings["version"] = 0  # says nothing about it
        await talk.press()
        assert talk.lines[1].request.headers["Protocol-Version"] == "1"

    Talk(version=2).play(scenario)


def test_a_reset_while_it_connects() -> None:
    async def scenario(talk: Talk) -> None:
        talk.sim.reset()
        await asyncio.sleep(0.1)
        assert talk.lines[0].state.name == "CLOSED"
        assert (talk.state, talk.sim.speech_text) == (IDLE, "")
        await asyncio.sleep(20)
        assert (talk.state, talk.sim.speech_text) == (IDLE, "")

    Talk(None).play(scenario)


# -- sound --------------------------------------------------------------------------------- #
HEADERS = {
    1: lambda size: b"",
    2: lambda size: struct.pack("!HHIII", 2, 0, 0, 0, size),
    3: lambda size: struct.pack("!BBH", 0, 0, size),
}


@pytest.mark.parametrize("version", HEADERS)
def test_sound_in_each_version_of_the_protocol(version: int) -> None:
    head = HEADERS[version]

    async def scenario(talk: Talk) -> None:
        await talk.agent.hear(b"voice")
        await asyncio.sleep(0.05)
        assert talk.sounds[-1][1] == head(5) + b"voice"
        await talk.say(b"before the speech", START, head(5) + b"sound")
        await talk.say(head(2) + b"rest" if version > 1 else b"re")
        await talk.say(b"", b"\0" if version > 1 else b"")  # no whole header
        await talk.say(STOP)
        assert talk.state == LISTENING
        heard = [m["opus"] for m in talk.pages if m["type"] == contract.MSG_AUDIO]
        rate = 24000, talk.sim.output_volume
        assert heard == [
            contract.audio_message(sound, *rate)["opus"] for sound in (b"sound", b"re")
        ]

    Talk(version=version).play(scenario)


def test_a_packet_too_long_for_its_header(server_log) -> None:
    """The device writes the lower half of the length."""
    async def scenario(talk: Talk) -> None:
        await talk.agent.hear(bytes(65537))
        await asyncio.sleep(0.05)
        assert HEADERS[3](1) + bytes(65537) in [sound for _, sound in talk.sounds]

    Talk(version=3).play(scenario)
    assert "エラー" not in server_log.text


def test_new_speech_replaces_the_last() -> None:
    async def scenario(talk: Talk) -> None:
        await talk.say(START, *[b"sound"] * 20, STOP, START, STOP)  # 1.2 s
        assert [m["type"] for m in talk.sent].count("listen") == 2

    Talk().play(scenario)


def test_silence_while_no_page_sends_sound() -> None:
    async def scenario(talk: Talk) -> None:
        await asyncio.sleep(1)
        assert {sound for _, sound in talk.sounds} == {m5stack_agent._SILENCE}
        times = [when for when, _ in talk.sounds]
        gaps = [later - earlier for earlier, later in zip(times, times[1:])]
        assert len(gaps) > 15 and gaps == pytest.approx([0.06] * len(gaps), abs=0.01)
        talk.sounds.clear()
        await talk.agent.hear(b"voice")
        await asyncio.sleep(0.45)
        assert [sound for _, sound in talk.sounds] == [b"voice"]
        await asyncio.sleep(0.15)
        assert talk.sounds[-1][1] == m5stack_agent._SILENCE

    Talk().play(scenario)


def test_the_microphone_while_the_device_is_busy() -> None:
    async def scenario(talk: Talk) -> None:
        async def job() -> None:
            await asyncio.sleep(0.3)

        talk.sim.main_task.schedule(job)
        await asyncio.sleep(0.05)
        talk.sounds.clear()
        for i in range(50):
            await talk.agent.hear(b"%d" % i)
        await asyncio.sleep(0.4)
        assert [sound for _, sound in talk.sounds] == [b"%d" % i for i in range(10, 50)]
        await talk.say(START)
        talk.sounds.clear()
        await talk.agent.hear(b"echo")
        await asyncio.sleep(0.5)
        assert talk.sounds == []

    Talk().play(scenario)


# -- messages --------------------------------------------------------------------------------- #
@pytest.mark.parametrize("message", [
    STOP,
    {"type": "tts"},
    {"type": "tts", "state": 1},
    {"type": "tts", "state": "sentence_start"},
    {"type": "tts", "state": "sentence_start", "text": 5},
    {"type": "tts", "state": "sentence_end", "text": "x"},
    {"type": "stt", "text": "what the user said"},
    {"type": "llm", "emotion": 1},
    {"type": "system"},
    {"type": "system", "command": "sleep"},
    {"type": "alert", "status": "a", "message": "b"},
    {"type": "alert", "status": "a", "message": 1, "emotion": "sad"},
    {"type": "mcp"},
    {"type": "mcp", "payload": {"jsonrpc": "2.0", "method": "tools/list"}},
    {"type": 5},
    {"type": "notify", "audio_url": "http://127.0.0.1:1"},
    {},
    "5", "null", "{", "[" * 100_000, '"\ud7ff"',
], ids=lambda message: str(message)[:40])
def test_messages_that_change_nothing(message: dict | str, server_log) -> None:
    async def scenario(talk: Talk) -> None:
        sent = len(talk.sent)
        talk.sim.show_face("angry")
        await talk.say(message)
        assert (talk.state, talk.face, talk.sim.speech_text) == (LISTENING, "angry", "")
        assert len(talk.sent) == sent
        await talk.say(START)
        assert talk.state == SPEAKING

    Talk().play(scenario)
    assert "Traceback" not in server_log.text


@pytest.mark.parametrize("emotion, face", [
    ("happy", "happy"), ("laughing", "happy"), ("angry", "angry"), ("sad", "sad"),
    ("crying", "sad"), ("sleepy", "sleepy"), ("doubtful", "doubt"), ("cool", "neutral"),
    ("Happy", "neutral"),
])
def test_emotions(emotion: str, face: str) -> None:
    async def scenario(talk: Talk) -> None:
        talk.sim.show_face("angry" if face != "angry" else "sad")
        await talk.say({"type": "llm", "emotion": emotion})
        assert talk.face == face
        assert talk.sim.speech_text == ("Zzz…" if emotion == "sleepy" else "")

    Talk().play(scenario)


def test_texts_and_an_alert() -> None:
    async def scenario(talk: Talk) -> None:
        sentence = {"type": "tts", "state": "sentence_start"}
        await talk.say(START, {**sentence, "text": "首"})
        assert talk.sim.speech_text == "首"
        await talk.say('{"type": "tts", "state": "sentence_start", "text": "a\\ud800"}')
        assert talk.sim.speech_text == "首"  # cJSON cannot read half a pair
        alert = {"type": "alert", "status": "Battery", "message": "low", "emotion": "sad"}
        await talk.say(alert)
        assert (talk.sim.speech_text, talk.face, talk.state) == ("low", "sad", SPEAKING)
        assert talk.sim._sounds == [(contract.SOUND_ALERT, None)]  # for the pages

    Talk().play(scenario)


def test_the_server_can_restart_the_device() -> None:
    async def scenario(talk: Talk) -> None:
        talk.sim._t = 100.0
        await talk.say({"type": "system", "command": "reboot"})
        assert talk.lines[0].state.name in ("CLOSING", "CLOSED")
        await asyncio.sleep(1.1)
        assert (talk.sim.t, talk.state) == (0.0, IDLE)
        await talk.press()
        assert talk.state == LISTENING

    Talk().play(scenario)


def test_the_text_of_an_error_is_not_escaped() -> None:
    async def scenario(talk: Talk) -> None:
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": 'a"b'}}
        await talk.say({"type": "mcp", "payload": call})
        text = talk.texts.pop()
        assert text.startswith('{"session_id":"s","type":"mcp","payload":{')
        assert 'a"b"' in text and '\\"' not in text

    Talk().play(scenario)


def test_a_failure_does_not_end_the_conversation(monkeypatch, server_log) -> None:
    async def scenario(talk: Talk) -> None:
        def fail(*_args) -> None:
            raise RuntimeError("bad")

        with monkeypatch.context() as patch:
            patch.setattr(talk.sim, "alert", fail)
            await talk.say({"type": "alert", "status": "a", "message": "b", "emotion": "c"})
        await talk.say(START)
        assert talk.state == SPEAKING

    Talk().play(scenario)
    assert "RuntimeError: bad" in server_log.text


# -- the configuration server ----------------------------------------------------------------- #
class Boot:
    """The device, and a configuration server with ``answers``, the last one repeatedly.
    An answer is a status and what is to be sent as JSON."""

    def __init__(self, *answers: tuple[int, object]) -> None:
        self._answers = list(answers)
        self.asked: list[tuple[float, str]] = []  # since the start, and the path

    async def _answer(self, reader, writer) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        size = int(head.lower().split("content-length: ")[1].split("\r\n")[0])
        await reader.readexactly(size)
        self.asked.append((time.perf_counter() - self._start, head.split()[1]))
        status, content = self._answers[0]
        if len(self._answers) > 1:
            self._answers.pop(0)
        body = json.dumps(content).encode()
        head = f"HTTP/1.1 {status} X\r\nConnection: close\r\nContent-Length: {len(body)}\r\n\r\n"
        writer.write(head.encode() + body)
        with contextlib.suppress(OSError):
            await writer.drain()
        writer.close()

    @property
    def times(self) -> list[int]:
        return [round(when) for when, _path in self.asked]

    @property
    def state(self) -> str:
        return self.sim.conversation

    async def ready(self, step_s: float = 0.05) -> None:
        async with asyncio.timeout(9999):
            while self.state != IDLE:
                await asyncio.sleep(step_s)

    async def press(self) -> None:
        await asyncio.sleep(m5stack_agent._PRESS_INTERVAL_S)
        await self.agent.press()
        await asyncio.sleep(0.1)

    async def _main(self, scenario: Callable[[Boot], Awaitable[None]]) -> None:
        async def noop(_message: dict) -> None:
            pass

        async with await asyncio.start_server(self._answer, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            self.sim = SimLoop(noop, profile="m5stack")
            self.agent = AgentClient(self.sim, config_url=f"http://127.0.0.1:{port}/ota/")
            self._start = time.perf_counter()
            running = asyncio.create_task(self.agent.run())
            try:
                await scenario(self)
            finally:
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)

    def play(self, scenario: Callable[[Boot], Awaitable[None]]) -> None:
        run(self._main(scenario), limit_s=6000)


NOWHERE = {"websocket": {"url": "ws://127.0.0.1:1"}}
CHALLENGE = NOWHERE | {"activation": {"challenge": "x"}}


def test_a_configuration_server_that_never_answers_well() -> None:
    async def scenario(boot: Boot) -> None:
        await asyncio.sleep(1)
        expected = m5stack_agent.CHECK_FAILED_TEXT.format(10, "HTTP 500")
        assert boot.sim.speech_text == expected
        await boot.press()
        assert boot.state == contract.CONVERSATION_ACTIVATING
        await boot.ready(10)
        assert boot.times == [10 * (2**i - 1) for i in range(10)]
        assert boot.sim.speech_text == ""
        await boot.press()
        assert boot.sim.speech_text == m5stack_agent.NO_SERVER_TEXT

    Boot((500, {})).play(scenario)


def test_waits_start_again_after_an_answer() -> None:
    async def scenario(boot: Boot) -> None:
        await boot.ready()
        assert boot.times == [0, 10, 30, 30, 30, 40]
        await boot.press()
        assert m5stack_agent.NOT_CONNECTED_TEXT in boot.sim.speech_text

    bad = 500, {}
    Boot(bad, bad, (200, CHALLENGE), (200, {}), bad, (200, NOWHERE)).play(scenario)


def test_only_failures_in_a_row_count() -> None:
    async def scenario(boot: Boot) -> None:
        await boot.ready(5)
        assert len(boot.asked) == 6 + 2 + 6 + 1

    bad = [(500, {})] * 6
    Boot(*bad, (200, CHALLENGE), (200, {}), *bad, (200, NOWHERE)).play(scenario)


def test_the_challenge() -> None:
    async def scenario(boot: Boot) -> None:
        await asyncio.sleep(1)
        assert boot.sim.speech_text == m5stack_agent.ACTIVATION_TEXT
        await boot.ready()
        assert boot.times == [0, 0, 3, 13, 13]
        assert [path for _, path in boot.asked] == [
            "/ota/", *["/ota/activate"] * 3, "/ota/",
        ]

    Boot((200, CHALLENGE), (202, {}), (404, {}), (200, {}), (200, NOWHERE)).play(scenario)


def test_a_challenge_that_is_never_accepted() -> None:
    async def scenario(boot: Boot) -> None:
        await boot.ready()
        # Three rounds of ten tries, then it wants to be set up.
        paths = [path for _, path in boot.asked]
        assert paths == ["/ota/", *["/ota/activate"] * 10] * 3 + ["/ota/"]
        assert boot.times[-1] == 3 * 10 * 3
        assert "登録" in boot.sim.speech_text and "番号" not in boot.sim.speech_text

    # The status 202 is no answer to the first question, so that these take turns.
    answers = [(200, CHALLENGE), *[(202, {})] * 10] * 3
    Boot(*answers, (200, CHALLENGE)).play(scenario)


def test_a_device_that_has_to_be_registered(server_log) -> None:
    async def scenario(boot: Boot) -> None:
        await boot.ready()
        assert "番号: 12-34 " in boot.sim.speech_text
        await asyncio.sleep(60)
        assert "番号: 12-34 " in boot.sim.speech_text
        await boot.press()
        await boot.ready()
        assert boot.sim.speech_text == "" and len(boot.asked) == 2
        await asyncio.sleep(0.05)
        assert not boot.sim.idle_paused  # it stands by

    Boot((200, NOWHERE | {"activation": {"code": "12-34"}}), (200, NOWHERE)).play(scenario)
    assert "12-34" in server_log.text


def test_a_device_that_has_to_be_registered_answers_no_challenge() -> None:
    async def scenario(boot: Boot) -> None:
        await boot.ready()
        assert "番号: 12 " in boot.sim.speech_text
        await asyncio.sleep(60)
        assert [path for _, path in boot.asked] == ["/ota/"]

    Boot((200, NOWHERE | {"activation": {"code": "12", "challenge": "x"}})).play(scenario)


@pytest.mark.parametrize("answer, warning", [
    ({}, "WebSocket の接続先を受け取れません"),
    ({"mqtt": {}}, "WebSocket の接続先を受け取れません"),
    (NOWHERE | {"mqtt": {}}, "実機は MQTT を選びます"),
    ({"websocket": {"url": "ws://127.0.0.1:1", "a" * 16: "x"}}, "a" * 16),
    ({"websocket": {"url": "ws://127.0.0.1:1", "a" * 15: "x"}}, None),
    (NOWHERE, None),
])
def test_warnings_about_the_configuration(server_log, answer: dict, warning) -> None:
    async def scenario(boot: Boot) -> None:
        await boot.ready()
        assert boot.sim.speech_text == ""

    Boot((200, answer)).play(scenario)
    if warning is None:
        assert "設定サーバー" not in server_log.text
    else:
        assert warning in server_log.text


def test_presses_while_it_asks_after_a_restart() -> None:
    async def scenario(boot: Boot) -> None:
        await boot.ready()
        boot.sim.reset()
        await boot.agent.press()
        assert boot.state == contract.CONVERSATION_ACTIVATING
        await boot.ready()
        assert boot.state == IDLE and boot.sim.speech_text == ""
        await boot.agent.press()  # at once: the other did not count
        await asyncio.sleep(0.1)
        assert m5stack_agent.NOT_CONNECTED_TEXT in boot.sim.speech_text

    Boot((200, NOWHERE)).play(scenario)


def test_the_silence_is_a_packet_of_60_ms() -> None:
    """RFC 6716, 3.1 and 3.2.5: 20 ms frames, as many as the second byte says, all as long."""
    head, count, frames = m5stack_agent._SILENCE[0], m5stack_agent._SILENCE[1], m5stack_agent._SILENCE[2:]
    assert (head >> 3, head & 3) == (31, 3)
    assert count == 3  # without padding, and of one length
    assert len(frames) % count == 0
