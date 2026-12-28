"""Tests for the touch screen of AI_StackChan2 (web/ai_stackchan_screen.py)."""

from __future__ import annotations

import asyncio
import json
import math

import httpx
import pytest
from websockets.sync.client import connect
from virtual_time import run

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
    monkeypatch.setattr(ai_stackchan_screen, "_REGISTER_BEEPS_S", (0.005, 0.005))
    for name in ("_TURN_FORWARD_S", "_PLAYBACK_S", "_NOTICE_S"):
        monkeypatch.setattr(ai_stackchan_screen, name, 0.01)


@pytest.fixture
def sim() -> SimLoop:
    return SimLoop(_noop)


def test_battery_level_is_spoken(sim) -> None:
    sim.set_battery(42, True)
    run(Screen(sim, None).press(contract.AREA_BATTERY))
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

    run(scenario())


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

    run(scenario())


def test_the_wake_word_starts_a_conversation_once_registered_and_on(sim) -> None:
    async def scenario() -> None:
        screen = Screen(sim, None)

        async def starts_talking() -> bool:
            press = asyncio.create_task(screen.press(contract.AREA_WAKEWORD_VOICE))
            await asyncio.sleep(0.03)
            listening = sim.listening
            if listening:
                await screen.hear("やあ")
            await press
            sim.show_face("neutral")
            return listening

        await screen.press(contract.AREA_WAKEWORD)
        assert not await starts_talking()  # none is registered
        sim.monologue_at = 50.0
        await screen.press(contract.AREA_WAKEWORD_NEW)
        assert sim.speech_text == "ウェイクワード登録開始"
        assert sim.head_fixed and sim.monologue_at is None
        await screen.press(contract.AREA_WAKEWORD)  # not noticed
        await screen.press(contract.AREA_WAKEWORD_VOICE)
        assert sim.memory["wake_word"] and not sim.head_fixed and not sim.speech_text
        assert not await starts_talking()  # registering switched it off
        await screen.press(contract.AREA_WAKEWORD)
        assert await starts_talking()
        sim.reset()
        assert not await starts_talking()

    run(scenario())


def test_an_utterance_cancels_registering_a_wake_word(sim) -> None:
    async def scenario() -> None:
        screen = Screen(sim, None)
        await screen.press(contract.AREA_WAKEWORD_NEW)
        await screen.press(contract.AREA_BATTERY)
        sim.show_face("neutral")
        await screen.press(contract.AREA_WAKEWORD_VOICE)
        assert not sim.memory["wake_word"] and sim.head_fixed

    run(scenario())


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

    run(scenario())


def test_listening_ends_without_an_answer(sim, monkeypatch) -> None:
    monkeypatch.setattr(ai_stackchan_screen, "_LISTEN_TIMEOUT_S", 0.01)
    run(Screen(sim, None).press(contract.AREA_LISTEN))
    assert not sim.listening and not sim.occupied


def test_head_stays_at_home_while_fixed() -> None:
    motion = idle.IdleMotion(0.0, 0.0, 0.5)
    home = (0.0, 0.5)
    path = [motion.target(i / 100, home, fixed=i >= 1000) for i in range(3000)]
    assert max(abs(p) for p, _ in path[:1000]) > math.radians(3)
    assert set(path[1200:]) == {home}


def test_not_available_on_the_product_and_unknown_areas(sim) -> None:
    with pytest.raises(ValueError):
        run(Screen(sim, None).press("nose"))
    with pytest.raises(ValueError):
        run(Screen(SimLoop(_noop, profile="m5stack"), None).press("head"))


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


def test_like_device_records_for_a_fixed_time(sim, monkeypatch) -> None:
    monkeypatch.setattr(ai_stackchan_screen, "_RECORDING_S", 0.1)
    states = []

    async def scenario() -> None:
        screen = Screen(sim, None)
        sim.like_device = True
        sim.set_role("")
        press = asyncio.create_task(screen.press(contract.AREA_LISTEN))
        await asyncio.sleep(0.03)
        screen.recorded()  # the page is early
        await screen.hear("やあ")
        for seconds in (0.03, 0.06):
            await asyncio.sleep(seconds)
            states.append((sim.recording, sim.speech_text, sim.last_speech))
        await press

    run(scenario())
    assert states[0] == (True, "御用でしょうか？", "")
    assert states[1][2] == "やあ"


def test_like_device_stops_the_microphone_of_the_page(monkeypatch) -> None:
    monkeypatch.setattr(ai_stackchan_screen, "_RECORDING_S", 0.1)
    for firmware, bubble in (("ai-stackchan2", "わかりました"), ("ai-stackchan-ex", "御用でしょうか？")):
        with Emulator(like_device=True, firmware=firmware) as emulator:
            url = emulator.dashboard_url.replace("http", "ws") + "/ws"
            with connect(url) as ws:
                ws.send(json.dumps({"type": "press", "area": "listen"}))
                flags = []
                while not flags or flags[-1] != (True, False):
                    message = json.loads(ws.recv(timeout=5))
                    if message["type"] == "state":
                        flags.append((message["listening"], message["recording"]))
                assert (True, True) in flags
                assert emulator.status().speech_text == bubble


def test_it_listens_but_does_not_answer_while_speech_is_stuck(sim) -> None:
    asked = []

    async def chat(messages) -> str:
        asked.append(messages[-1]["content"])
        return "はい"

    async def scenario() -> None:
        screen = Screen(sim, chat)
        sim.speech_fails = True
        await screen.press(contract.AREA_BATTERY)
        assert sim.speech_stuck and not sim.speaking
        press = asyncio.create_task(screen.press(contract.AREA_LISTEN))
        while not sim.listening:
            await asyncio.sleep(0.001)
        await screen.hear("こんにちは")
        await press

    run(scenario())
    assert not asked and not sim.chat_history  # unlike with /chat, which says "busy"
    sim.reset()
    assert not sim.speech_stuck


def test_only_the_speech_of_ai_stackchan2_fails() -> None:
    for options in ({"profile": "m5stack"}, {"firmware": contract.FIRMWARE_EX}):
        sim = SimLoop(_noop, **options)
        sim.speech_fails = True
        sim.speak("こんにちは", waits=True)
        assert sim.speaking and not sim.speech_stuck


def test_the_wake_word_sleeps_after_speech_that_failed(sim) -> None:
    """main.cpp sets mode = 0 before it asks for the sound, and only its end restores it."""

    async def scenario() -> None:
        screen = Screen(sim, None)
        sim.memory.store(wake_word=True)
        await screen.press(contract.AREA_WAKEWORD)
        sim.speech_fails = True
        sim.speak("a")  # /speech leaves it on
        listening = asyncio.create_task(screen.press(contract.AREA_WAKEWORD_VOICE))
        while not sim.listening:
            await asyncio.sleep(0.001)
        await screen.hear("")
        await listening

        await screen.press(contract.AREA_BATTERY)
        await screen.press(contract.AREA_WAKEWORD_VOICE)
        assert sim.speech_text != ai_stackchan_screen.LISTENING_TEXT and not sim.occupied
        pressing = asyncio.create_task(screen.press(contract.AREA_WAKEWORD))
        while not sim.speech_text:
            await asyncio.sleep(0.001)
        assert sim.speech_text == ai_stackchan_screen.WAKE_WORD_ON_TEXT
        await pressing
        listening = asyncio.create_task(screen.press(contract.AREA_WAKEWORD_VOICE))
        await asyncio.sleep(0.05)
        assert sim.listening
        await screen.hear("")
        await listening

    run(scenario())


def test_the_wake_word_is_back_after_the_next_speech(sim) -> None:
    async def scenario() -> None:
        screen = Screen(sim, None)
        sim.memory.store(wake_word=True)
        await screen.press(contract.AREA_WAKEWORD)
        sim.speech_fails = True
        await screen.press(contract.AREA_BATTERY)
        sim.speech_fails = False
        sim.speak("a")
        task = asyncio.create_task(sim.run())
        await asyncio.sleep(0.01)
        await sim.wait_until_silent()
        assert not sim.speech_stuck
        listening = asyncio.create_task(screen.press(contract.AREA_WAKEWORD_VOICE))
        await asyncio.sleep(0.05)
        assert sim.listening
        await screen.hear("")
        await listening
        task.cancel()

    run(scenario())


def test_speech_that_failed_cancels_registering_a_wake_word(sim) -> None:
    async def scenario() -> None:
        screen = Screen(sim, None)
        await screen.press(contract.AREA_WAKEWORD_NEW)
        sim.speech_fails = True
        await screen.press(contract.AREA_BATTERY)
        await screen.press(contract.AREA_WAKEWORD_VOICE)
        assert not sim.memory["wake_word"]

    run(scenario())


def test_speech_that_fails_lets_the_earlier_one_end(sim) -> None:
    """Voicevox_tts returns before it touches the sound that is playing."""

    async def scenario() -> None:
        screen = Screen(sim, None)
        sim.speak("あ" * 30)
        sim.speech_fails = True
        await screen.press(contract.AREA_BATTERY)
        assert sim.speaking and sim.speech_stuck
        task = asyncio.create_task(sim.run())
        await asyncio.sleep(0.01)
        await sim.wait_until_silent()
        assert not sim.speech_stuck
        assert sim.expression == contract.EXPRESSION_NEUTRAL
        task.cancel()

    run(scenario())


def test_the_official_product_does_not_keep_the_stuck_speech(sim) -> None:
    sim.speech_fails = True
    sim.speak("a", waits=True)
    assert sim.speech_stuck
    sim.set_profile("m5stack")
    assert not sim.speech_stuck
