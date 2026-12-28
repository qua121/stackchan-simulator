"""Tests for the product's conversation with a server (web/m5stack_agent.py)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable

import pytest
from websockets.asyncio.server import serve
from virtual_time import run

from stackchan_sim.web import contract, m5stack_agent, m5stack_firmware, m5stack_mcp
from stackchan_sim.web.m5stack_agent import AgentClient
from stackchan_sim.web.simloop import SimLoop


async def _until(condition: Callable[[], bool]) -> None:
    """Wait for ``condition``, which takes longer on a busy computer, for 5 s at most."""
    for _ in range(500):
        if condition():
            return
        await asyncio.sleep(0.01)


class Server:
    """A conversation server that has answered the hello of the device."""

    def __init__(self, sim: SimLoop, agent: AgentClient, ws, sent, sounds):
        self.sim, self.agent, self.ws = sim, agent, ws
        self.sent: list[dict] = sent  # by the device, without its sound
        self.sounds: list[bytes] = sounds

    async def say(self, **message) -> None:
        await self.ws.send(json.dumps(message))
        await asyncio.sleep(0.05)


def _talk(scenario: Callable[[Server], Awaitable[None]]) -> None:
    async def noop(_message: dict) -> None:
        return None

    async def main() -> None:
        sim = SimLoop(noop, profile="m5stack")
        connected: asyncio.Queue = asyncio.Queue()
        sent: list[dict] = []
        sounds: list[bytes] = []

        async def server(ws) -> None:
            connected.put_nowait(ws)
            async for message in ws:
                if isinstance(message, str):
                    sent.append(json.loads(message))
                else:
                    sounds.append(message)

        async with serve(server, "127.0.0.1", 0) as listening:
            port = listening.sockets[0].getsockname()[1]
            agent = AgentClient(sim, f"ws://127.0.0.1:{port}")
            running = asyncio.create_task(agent.run())
            await agent.press()
            ws = await asyncio.wait_for(connected.get(), 5)
            server_side = Server(sim, agent, ws, sent, sounds)
            await server_side.say(type="hello", transport="websocket", session_id="s")
            await _until(lambda: sim.conversation != contract.CONVERSATION_CONNECTING)
            assert sim.conversation == contract.CONVERSATION_LISTENING
            await scenario(server_side)
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)

    run(main())


def test_server_can_call_the_mcp_tools() -> None:
    async def scenario(server: Server) -> None:
        call = {"name": "self.audio_speaker.set_volume", "arguments": {"volume": 30}}
        request = {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": call}
        await server.say(type="mcp", payload=request)
        await _until(lambda: server.sent[-1]["type"] == "mcp")
        reply = server.sent[-1]
        assert (reply["session_id"], reply["type"]) == ("s", "mcp")
        assert reply["payload"]["id"] == 5
        assert reply["payload"]["result"]["content"][0]["text"] == "true"
        assert server.sim.output_volume == 30

    _talk(scenario)


def test_listening_starts_again_only_after_the_speech_was_played() -> None:
    async def scenario(server: Server) -> None:
        await server.say(type="tts", state="start")
        for _ in range(5):  # 300 ms
            await server.ws.send(b"sound")
        await server.say(type="tts", state="stop")
        starts = [m for m in server.sent if m["type"] == "listen"]
        assert len(starts) == 1
        await server.agent.hear(b"echo")  # of the speech that is still playing
        await asyncio.sleep(0.4)
        starts = [m for m in server.sent if m["type"] == "listen"]
        assert len(starts) == 2
        await server.agent.hear(b"voice")
        await asyncio.sleep(0.05)
        assert [m for m in server.sounds if m in (b"echo", b"voice")] == [b"voice"]

    _talk(scenario)


def test_unknown_and_broken_messages_do_not_end_the_conversation() -> None:
    async def scenario(server: Server) -> None:
        for text in ("{bad", "[]", '{"type": "llm"}', '{"type": "mcp", "payload": 1}'):
            await server.ws.send(text)
        await server.say(type="llm", emotion="sad")
        assert contract.EXPRESSION_BY_INDEX[server.sim.expression] == "sad"

    _talk(scenario)


def test_hanging_up_and_resetting_make_it_idle() -> None:
    async def hang_up(server: Server) -> None:
        await server.say(type="tts", state="start")
        await server.say(type="tts", state="sentence_start", text="hi")
        await server.ws.close()
        await asyncio.sleep(0.05)
        assert server.sim.conversation == contract.CONVERSATION_IDLE
        assert server.sim.speech_text == ""
        assert server.sim.avatar.talkers == 0

    async def reset(server: Server) -> None:
        await server.say(type="tts", state="start")
        server.sim.reset()
        await asyncio.wait_for(server.ws.wait_closed(), 5)
        assert server.sim.conversation == contract.CONVERSATION_IDLE
        assert server.sim.avatar.talkers == 0
        assert server.sim.idle_paused is False

    _talk(hang_up)
    _talk(reset)


def test_a_conversation_ends_the_sleep() -> None:
    async def scenario(server: Server) -> None:
        await server.ws.close()
        await asyncio.sleep(0.05)
        server.sim._t += 301.0
        server.sim._tick(8)
        assert server.sim.speech_text == "Zzz…"
        server.agent._last_press = float("-inf")
        await server.agent.press()
        async with asyncio.timeout(5):
            while server.sim.conversation == contract.CONVERSATION_IDLE:
                await asyncio.sleep(0.01)
        server.sim._tick(8)
        assert server.sim.speech_text == ""
        server.sim.reset()

    _talk(scenario)


def test_an_upgrade_ends_the_conversation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m5stack_firmware, "_NOTICE_S", 0.05)
    monkeypatch.setattr(m5stack_firmware, "_BEFORE_DOWNLOAD_S", 0.05)
    monkeypatch.setattr(m5stack_firmware, "_AFTER_FAILURE_S", 0.2)

    async def scenario(server: Server) -> None:
        call = {"name": "self.upgrade_firmware", "arguments": {"url": "nonsense"}}
        request = {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": call}
        await server.say(type="mcp", payload=request)
        await asyncio.wait_for(server.ws.wait_closed(), 5)
        await asyncio.sleep(0.2)
        assert "mcp" not in [message["type"] for message in server.sent]  # too late
        assert server.sim.conversation == contract.CONVERSATION_LISTENING
        assert server.sim.speech_text == m5stack_firmware.FAILED_TEXT
        await asyncio.sleep(0.2)
        assert server.sim.conversation == contract.CONVERSATION_IDLE
        assert server.sim.speech_text == ""
        assert not server.sim.upgrading

    _talk(scenario)


def test_errors_are_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m5stack_agent, "_HELLO_TIMEOUT_S", 0.05)

    async def noop(_message: dict) -> None:
        return None

    async def error(url: str) -> str:
        sim = SimLoop(noop, profile="m5stack")
        await AgentClient(sim, url).press()
        async with asyncio.timeout(5):
            while sim.conversation != contract.CONVERSATION_IDLE or not sim.speech_text:
                await asyncio.sleep(0.01)
        return sim.speech_text

    async def silent(ws) -> None:
        await ws.wait_closed()

    async def main() -> None:
        for url in ("ws://127.0.0.1:1", "ws://127.0.0.1:99999", "nonsense"):
            assert await error(url) == f"{m5stack_agent.NOT_CONNECTED_TEXT}\n{url}"
        async with serve(silent, "127.0.0.1", 0) as listening:
            port = listening.sockets[0].getsockname()[1]
            shown = await error(f"ws://127.0.0.1:{port}")
        assert shown == m5stack_agent.TIMEOUT_TEXT

        async with serve(lambda ws: ws.close(), "127.0.0.1", 0) as listening:
            port = listening.sockets[0].getsockname()[1]
            sim = SimLoop(noop, profile="m5stack")
            await AgentClient(sim, f"ws://127.0.0.1:{port}").press()
            await asyncio.sleep(0.03)
            assert sim.conversation == contract.CONVERSATION_CONNECTING
            await asyncio.sleep(0.1)
            assert (sim.conversation, sim.speech_text) == (contract.CONVERSATION_IDLE, "")

    run(main())


def test_a_press_while_connecting_is_handled_afterwards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(m5stack_agent, "_PRESS_INTERVAL_S", 0.0)
    states = []

    async def noop(_message: dict) -> None:
        return None

    async def server(ws) -> None:
        await ws.recv()
        await asyncio.sleep(0.05)
        await ws.send('{"type": "hello", "transport": "websocket", "session_id": "s"}')
        async for message in ws:
            if isinstance(message, str):
                states.append(json.loads(message)["state"])

    async def main() -> None:
        sim = SimLoop(noop, profile="m5stack")
        async with serve(server, "127.0.0.1", 0) as listening:
            port = listening.sockets[0].getsockname()[1]
            agent = AgentClient(sim, f"ws://127.0.0.1:{port}")
            await agent.press()
            await asyncio.sleep(0.02)
            await agent.press()
            assert sim.conversation == contract.CONVERSATION_CONNECTING
            await asyncio.sleep(0.2)
            assert sim.conversation == contract.CONVERSATION_IDLE
            assert states == ["start"]
            assert agent._session_id == "s"  # kept for the next conversation

    run(main())


def test_the_head_is_slow_during_a_conversation() -> None:
    async def scenario(server: Server) -> None:
        sim = server.sim
        sim.turn_head(600, None, (100.0, 20.0))
        sim._tick(250)  # 0.5 s
        slow = sim.head_angles()[0]
        await server.ws.close()
        await asyncio.sleep(0.05)
        sim._tick(250)
        assert 0 < slow < 200 < sim.head_angles()[0]

    _talk(scenario)


def test_a_tool_holds_up_the_messages_after_it(monkeypatch: pytest.MonkeyPatch) -> None:
    async def slow(_sim: SimLoop, question: str) -> str:
        await asyncio.sleep(0.2)
        return question

    tool = ("self.camera.take_photo", (slow, "", {"question": {"type": "string"}}))
    monkeypatch.setitem(m5stack_mcp._TOOLS, *tool)

    async def scenario(server: Server) -> None:
        call = {"name": "self.camera.take_photo", "ARGUMENTS": {"Question": "?"}}
        request = {"jsonrpc": "2.0", "id": 5.5, "Method": "tools/call", "params": call}
        await server.say(type="mcp", payload=request)
        await server.say(type="tts", state="start")
        await server.ws.send(b"dropped")
        assert server.sim.conversation == contract.CONVERSATION_LISTENING
        # Only the list of tools does not need the main task, but its answer does.
        await server.say(type="mcp", payload={"jsonrpc": "2.0", "id": 6, "method": "tools/list"})
        await asyncio.sleep(0.2)
        assert server.sim.conversation == contract.CONVERSATION_SPEAKING
        replies = [m["payload"]["id"] for m in server.sent if m["type"] == "mcp"]
        assert replies == [6, 5]
        assert server.agent._playing_until == 0.0

    _talk(scenario)


def test_a_late_server_can_still_make_it_speak(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m5stack_agent, "_HELLO_TIMEOUT_S", 0.05)

    async def noop(_message: dict) -> None:
        return None

    async def server(ws) -> None:
        await asyncio.sleep(0.15)
        for message in (
            {"type": "hello", "transport": "websocket", "session_id": "s"},
            {"type": "tts", "state": "start"},
            {"type": "tts", "state": "sentence_start", "text": "hi"},
        ):
            await ws.send(json.dumps(message))
        await ws.wait_closed()

    async def main() -> None:
        sim = SimLoop(noop, profile="m5stack")
        async with serve(server, "127.0.0.1", 0) as listening:
            port = listening.sockets[0].getsockname()[1]
            agent = AgentClient(sim, f"ws://127.0.0.1:{port}")
            await agent.press()
            await asyncio.sleep(0.12)
            shown = sim.conversation, sim.speech_text
            assert shown == (contract.CONVERSATION_IDLE, m5stack_agent.TIMEOUT_TEXT)
            await asyncio.sleep(0.15)
            shown = sim.conversation, sim.speech_text
            assert shown == (contract.CONVERSATION_SPEAKING, "hi")
            sim.reset()
            await asyncio.sleep(0.05)
            assert sim.avatar.talkers == 0

    run(main())


def test_only_some_speech_is_kept() -> None:
    async def scenario(server: Server) -> None:
        await server.say(type="tts", state="start")
        for _ in range(40):
            await server.ws.send(b"sound")
        await asyncio.sleep(0.1)
        left = server.agent._playing_until - time.perf_counter()
        assert 1.2 < left < 1.4  # 22 packets of 60 ms and the one that is played

    _talk(scenario)


def test_an_alert_with_the_name_of_a_status_looks_like_it() -> None:
    async def scenario(server: Server) -> None:
        for status, led, mouths in (
            ("Speaking...", (0, 0, 50), 1),
            ("Standby", (0, 0, 0), 0),
            ("Listening...", (0, 50, 0), 0),
        ):
            await server.say(type="alert", status=status, message="m", emotion="neutral")
            for _ in range(200):  # the LED fades
                server.sim._tick(1)
            assert server.sim.leds[0] == led
            assert server.sim.avatar.talkers == mouths
            assert server.sim.speech_text == "m"

    _talk(scenario)


def test_speech_that_ends_while_a_tool_runs_does_not_restart_listening() -> None:
    async def scenario(server: Server) -> None:
        async def tool() -> None:
            await asyncio.sleep(0.2)

        server.sim.main_task.schedule(tool)
        await server.say(type="tts", state="start")
        await server.say(type="llm", emotion="happy")
        await server.say(type="tts", state="stop")
        await asyncio.sleep(0.3)
        assert [m["type"] for m in server.sent].count("listen") == 1
        assert server.sim.expression == contract.EXPRESSION_NEUTRAL

    _talk(scenario)
