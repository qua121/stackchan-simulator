"""Tests for the touch screen of AI_StackChan2 (web/ai_stackchan_screen.py)."""

from __future__ import annotations

import asyncio
import json
import math

import httpx
import pytest
from websockets.sync.client import connect

from stackchan_sim import idle
from stackchan_sim.emulator import Emulator
from stackchan_sim.web import ai_stackchan_screen, contract
from stackchan_sim.web.ai_stackchan_screen import Screen
from stackchan_sim.web.simloop import SimLoop


async def _noop(_msg: dict) -> None:
    return None


@pytest.fixture(autouse=True)
def quick(monkeypatch) -> None:
    monkeypatch.setattr(ai_stackchan_screen, "_BEEP_S", 0.005)
    monkeypatch.setattr(ai_stackchan_screen, "_ANNOUNCE_S", 0.01)
    monkeypatch.setattr(ai_stackchan_screen, "_NOT_HEARD_S", 0.05)


@pytest.fixture
def sim() -> SimLoop:
    return SimLoop(_noop)


def test_battery_level_is_spoken(sim) -> None:
    sim.set_battery(42, True)
    asyncio.run(Screen(sim, None).press(contract.AREA_BATTERY))
    assert sim.last_speech == "充電中、バッテリーのレベルは42％です。"
    for level in (101, -1, 4.5, None):
        with pytest.raises(ValueError):
            sim.set_battery(level, False)


def test_monologue_asks_itself_until_stopped(sim) -> None:
    asked = []

    async def chat(messages) -> str:
        asked.append(messages[-1]["content"])
        return "はい"

    async def scenario() -> None:
        screen = Screen(sim, chat)
        task = asyncio.create_task(screen.run())
        await screen.press(contract.AREA_MONOLOGUE)
        assert sim.last_speech == "独り言始めます。"
        assert 40 <= sim.monologue_at - sim.t <= 69
        sim.speaking = False
        sim._t = 39.0
        await asyncio.sleep(0.12)
        assert not asked
        sim._t = 70.0
        await asyncio.sleep(0.12)
        assert len(asked) == 1 and asked[0] in ai_stackchan_screen.MONOLOGUE_TOPICS
        assert sim.monologue_at >= 110
        await screen.press(contract.AREA_MONOLOGUE)
        assert sim.last_speech == "独り言やめます。"
        assert sim.monologue_at is None
        task.cancel()

    asyncio.run(scenario())


def test_listening_leads_to_a_conversation_or_an_apology(sim) -> None:
    async def scenario() -> None:
        screen = Screen(sim, None)
        sim.monologue_at = 50.0
        for text in ("やあ", ""):
            sim.show_face("neutral")
            listening = asyncio.create_task(screen.press(contract.AREA_LISTEN))
            assert not sim.listening  # the beep comes first
            await asyncio.sleep(0.03)
            assert sim.listening and sim.speech_text == "御用でしょうか？"
            assert sim.monologue_at is None
            await screen.press(contract.AREA_BATTERY)  # not noticed
            assert sim.speech_text == "御用でしょうか？"
            screen.recorded()
            assert sim.speech_text == "わかりました"
            await screen.hear(text)
            await asyncio.sleep(0.01)
            assert not sim.listening
            assert sim.speech_text == (text or "聞き取れませんでした")
            await listening
        assert sim.expression == 0 and not sim.occupied

    asyncio.run(scenario())


def test_what_is_said_during_an_utterance_waits_for_its_end(sim) -> None:
    async def scenario() -> None:
        sim._running = True
        sim.speak("長い話")
        hearing = asyncio.create_task(Screen(sim, None).hear("やあ"))
        await asyncio.sleep(0.05)
        assert sim.last_speech == "長い話"
        sim.show_face("neutral")
        await hearing
        assert sim.last_speech == "やあ"

    asyncio.run(scenario())


def test_listening_ends_without_an_answer(sim, monkeypatch) -> None:
    monkeypatch.setattr(ai_stackchan_screen, "_LISTEN_TIMEOUT_S", 0.01)
    asyncio.run(Screen(sim, None).press(contract.AREA_LISTEN))
    assert not sim.listening and not sim.occupied


def test_head_stays_at_home_while_fixed() -> None:
    motion = idle.IdleMotion(0.0, 0.0, 0.5)
    home = (0.0, 0.5)
    path = [motion.target(i / 100, home, fixed=i >= 1000) for i in range(3000)]
    assert max(abs(p) for p, _ in path[:1000]) > math.radians(3)
    assert set(path[1200:]) == {home}


def test_not_available_on_the_product_and_unknown_areas(sim) -> None:
    with pytest.raises(ValueError):
        asyncio.run(Screen(sim, None).press("nose"))
    with pytest.raises(ValueError):
        asyncio.run(Screen(SimLoop(_noop, profile="m5stack"), None).press("head"))


def test_requests_wait_for_the_conversation_and_the_page_stays_usable() -> None:
    async def slow(messages) -> str:
        await asyncio.sleep(0.4)
        return "はい"

    with Emulator(speed=20, chat_backend=slow) as emulator:
        with connect(emulator.dashboard_url.replace("http", "ws") + "/ws", close_timeout=0.1) as ws:
            ws.send(json.dumps({"type": "press", "area": "listen"}))
            emulator.wait_until(lambda s: s.speech_text == "御用でしょうか？")
            ws.send(json.dumps({"type": "user_utterance", "text": "雨"}))
            emulator.wait_until(lambda s: s.speech_text == "考え中…")
            ws.send(json.dumps({"type": "set_mode", "mode": "gaze"}))
            emulator.wait_until(lambda s: s.mode == "gaze" and s.speech_text == "考え中…")
            httpx.get(f"{emulator.api_url}/face", params={"expression": 4})
            status = emulator.status()
            assert (status.last_speech, status.expression) == ("はい", "sad")
