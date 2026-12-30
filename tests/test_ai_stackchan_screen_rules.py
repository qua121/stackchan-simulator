"""Times and rules of AI_StackChan2's screen, as in the ``loop()`` of its ``main.cpp``."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable

import pytest
from virtual_time import run

from stackchan_sim.web import contract
from stackchan_sim.web.ai_stackchan_screen import MONOLOGUE_TOPICS, Screen
from stackchan_sim.web.device_memory import DeviceMemory
from stackchan_sim.web.simloop import SimLoop

BEEP, LOW_BEEP = contract.SOUND_BEEP, contract.SOUND_LOW_BEEP


class Robot:
    """A robot whose time goes on; it notes when what the user notices changes."""

    def __init__(self) -> None:
        self.states: list[dict] = []
        self.sim = SimLoop(self._keep)
        self.asked: list[str] = []
        self.screen = Screen(self.sim, self._chat, random.Random(1))

    async def _keep(self, message: dict) -> None:
        if message["type"] == contract.MSG_STATE:
            self.states.append(message)

    async def _chat(self, messages) -> str:
        self.asked.append(messages[-1]["content"])
        return "はい"

    def sounds(self) -> list[str]:
        """Those since the last call."""
        names = [name for name, _volume in self.sim._sounds]
        self.sim._sounds.clear()
        return names

    async def watch(self, work: Awaitable) -> list[tuple[float, str, str]]:
        """(seconds, expression, bubble) at each change until ``work`` ends, and its end."""
        loop = asyncio.get_running_loop()
        task, start, seen = asyncio.ensure_future(work), loop.time(), []
        while not task.done():
            now = contract.EXPRESSION_BY_INDEX[self.sim.expression], self.sim.speech_text
            if not seen or seen[-1][1:] != now:
                seen.append((round(loop.time() - start, 1), *now))
            await asyncio.sleep(0.01)
        await task
        now = contract.EXPRESSION_BY_INDEX[self.sim.expression], self.sim.speech_text
        return [*seen, (round(loop.time() - start, 1), *now)]


def _with(scenario: Callable[[Robot], Awaitable[None]]) -> None:
    run(scenario(Robot()))


def test_the_battery_level_comes_after_a_beep_and_a_smile() -> None:
    async def scenario(robot: Robot) -> None:
        seen = await robot.watch(robot.screen.press(contract.AREA_BATTERY))
        said = "バッテリーのレベルは100％です。"
        assert seen == [(0.0, "neutral", ""), (0.5, "happy", ""), (1.5, "happy", said)]
        assert robot.sounds() == [BEEP]

    _with(scenario)


def test_the_beep_is_as_loud_as_the_square_of_the_volume() -> None:
    async def scenario(robot: Robot) -> None:
        for volume, percent in ((255, 100), (128, 25), (0, 0)):
            robot.sim.set_setting(volume=volume)
            await robot.screen.press(contract.AREA_HEAD)
            assert robot.sim._sounds.pop() == (BEEP, percent)

    _with(scenario)


def test_the_middle_fixes_the_head_at_once_even_while_it_speaks() -> None:
    async def scenario(robot: Robot) -> None:
        robot.sim.speak("長い話")
        for fixed in (True, False):
            seen = await robot.watch(robot.screen.press(contract.AREA_HEAD))
            assert seen[-1] == (0.0, "happy", "長い話")
            assert robot.states[-1]["head_fixed"] == fixed
        with robot.sim.occupy():
            await robot.screen.press(contract.AREA_HEAD)
        assert len(robot.states) == 2

    _with(scenario)


def test_not_understanding_is_told_for_two_seconds() -> None:
    async def scenario(robot: Robot) -> None:
        robot.sim.monologue_at = 50.0
        press = asyncio.ensure_future(robot.watch(robot.screen.press(contract.AREA_LISTEN)))
        await asyncio.sleep(1.0)
        assert robot.states[-1]["listening"] and robot.states[-1]["recording"]
        assert not robot.states[-1]["monologue"]
        robot.screen.recorded()
        assert not robot.sim.recording
        await asyncio.sleep(0.5)
        await robot.screen.hear("")
        await robot.screen.hear("もう一度")  # too late
        assert await press == [
            (0.0, "neutral", ""),
            (0.5, "happy", "御用でしょうか？"),
            (1.0, "happy", "わかりました"),
            (1.5, "sad", "聞き取れませんでした"),
            (3.5, "neutral", ""),
        ]
        assert not (robot.states[-1]["listening"] or robot.states[-1]["recording"])
        assert robot.asked == []

    _with(scenario)


def test_without_an_answer_of_the_page_it_listens_for_a_quarter_of_a_minute() -> None:
    async def scenario(robot: Robot) -> None:
        seen = await robot.watch(robot.screen.press(contract.AREA_LISTEN))
        assert [t for t, *_ in seen] == [0.0, 0.5, 15.5, 17.5]
        # What it hears afterwards is said to it without a press.
        await robot.screen.hear("やあ")
        assert robot.asked == ["やあ"]
        await robot.screen.hear("")
        assert robot.asked == ["やあ"]

    _with(scenario)


def test_like_the_device_it_records_for_three_seconds_and_three_quarters() -> None:
    async def scenario(robot: Robot) -> None:
        robot.sim.like_device = True
        press = asyncio.ensure_future(robot.watch(robot.screen.press(contract.AREA_LISTEN)))
        await asyncio.sleep(0.6)
        robot.screen.recorded()
        assert robot.sim.recording
        await asyncio.sleep(4.0)
        assert [s["recording"] for s in robot.states] == [True, False]
        await robot.screen.hear("")
        seen = await press
        assert seen[2][0] in (4.2, 4.3) and seen[2][1:] == ("happy", "わかりました")

    _with(scenario)


def test_recorded_does_nothing_unless_it_listens() -> None:
    async def scenario(robot: Robot) -> None:
        robot.screen.recorded()
        assert robot.sim.speech_text == ""
        robot.screen.hear_pcm(b"\0\0")

    _with(scenario)


@pytest.mark.parametrize("area", [contract.AREA_LISTEN, contract.AREA_WAKEWORD_VOICE])
def test_it_does_not_listen_while_it_speaks(area) -> None:
    async def scenario(robot: Robot) -> None:
        robot.sim.memory.store(wake_word=True)
        await robot.screen.press(contract.AREA_WAKEWORD)
        robot.sim.speak("長い話")
        robot.sounds()
        assert (await robot.watch(robot.screen.press(area)))[-1] == (0.0, "happy", "長い話")
        assert robot.sounds() == []

    _with(scenario)


def test_an_announcement_during_speech_leaves_that_on_until_its_own() -> None:
    async def scenario(robot: Robot) -> None:
        robot.sim.speak("長い話" * 9)
        robot.sim.set_expression(4)
        task = asyncio.ensure_future(robot.screen.press(contract.AREA_BATTERY))
        await asyncio.sleep(1.0)
        assert robot.sim.speaking and robot.sim.expression == 1
        await task
        assert robot.sim.last_speech.startswith("バッテリー")

    _with(scenario)


def test_an_announcement_leaves_the_bubble_until_it_speaks() -> None:
    """The device changes only the face before it speaks."""

    async def scenario(robot: Robot) -> None:
        begun = "ウェイクワード登録開始"
        await robot.screen.press(contract.AREA_WAKEWORD_NEW)
        seen = await robot.watch(robot.screen.press(contract.AREA_BATTERY))
        said = "バッテリーのレベルは100％です。"
        assert seen == [(0.0, "neutral", begun), (0.5, "happy", begun), (1.5, "happy", said)]

    _with(scenario)


def test_what_is_said_after_a_press_that_is_no_question_is_answered() -> None:
    async def scenario(robot: Robot) -> None:
        for area in (contract.AREA_BATTERY, contract.AREA_MONOLOGUE):
            await robot.screen.press(area)
            robot.sim.show_face("neutral")
            await robot.screen.hear(area)
            robot.sim.show_face("neutral")
        assert robot.asked == [contract.AREA_BATTERY, contract.AREA_MONOLOGUE]

    _with(scenario)


def test_the_wake_word_is_answered_with_a_beep_before_it_listens() -> None:
    async def scenario(robot: Robot) -> None:
        robot.sim.memory.store(wake_word=True)
        await robot.screen.press(contract.AREA_WAKEWORD)
        robot.sounds()
        task = asyncio.ensure_future(
            robot.watch(robot.screen.press(contract.AREA_WAKEWORD_VOICE))
        )
        await asyncio.sleep(1.0)
        assert robot.sounds() == [BEEP]
        await robot.screen.hear("やあ")
        assert (await task)[1] == (0.5, "happy", "御用でしょうか？")

    _with(scenario)


def test_the_topics_follow_the_given_random_numbers() -> None:
    async def scenario(robot: Robot) -> None:
        # Without a seed, the tests would use that of conftest.py.
        robot.screen = Screen(robot.sim, robot._chat, random.Random(7))
        task = asyncio.ensure_future(robot.screen.run())
        await robot.screen.press(contract.AREA_MONOLOGUE)
        expected = random.Random(7)
        assert robot.sim.monologue_at == pytest.approx(expected.randint(40, 69), abs=5)
        for _ in range(5):
            robot.sim.show_face("neutral")
            robot.sim._t = robot.sim.monologue_at
            await asyncio.sleep(0.1)
            pause = expected.randint(40, 69)
            assert robot.sim.monologue_at - robot.sim._t == pytest.approx(pause)
            assert robot.asked[-1] == expected.choice(MONOLOGUE_TOPICS)
        task.cancel()

    _with(scenario)


def test_registering_a_wake_word() -> None:
    async def scenario(robot: Robot) -> None:
        robot.sim.monologue_at = 50.0
        seen = await robot.watch(robot.screen.press(contract.AREA_WAKEWORD_NEW))
        assert [(t, text) for t, _, text in seen] == [(0.0, ""), (2.0, "ウェイクワード登録開始")]
        assert robot.sounds() == [BEEP, LOW_BEEP]
        assert robot.states[-1]["head_fixed"] and not robot.states[-1]["monologue"]
        # Button A does nothing meanwhile, not even a beep.
        assert (await robot.watch(robot.screen.press(contract.AREA_WAKEWORD)))[-1][0] == 0.0
        assert robot.sounds() == []
        seen = await robot.watch(robot.screen.press(contract.AREA_WAKEWORD_VOICE))
        assert [(t, text) for t, _, text in seen] == [
            (0.0, "ウェイクワード登録開始"), (1.0, "ウェイクワード登録終了"), (2.0, ""),
        ]
        assert not robot.states[-1]["head_fixed"] and robot.sim.memory["wake_word"]
        # It is registered once; saying it again is not another registration.
        robot.sim.memory.store(wake_word=False)
        await robot.screen.press(contract.AREA_WAKEWORD_VOICE)
        assert not robot.sim.memory["wake_word"]

    _with(scenario)


def test_a_registered_wake_word_is_there_after_a_restart(tmp_path) -> None:
    async def scenario(robot: Robot) -> None:
        robot.sim.memory = DeviceMemory(tmp_path / "memory.json")
        await robot.screen.press(contract.AREA_WAKEWORD_NEW)
        await robot.screen.press(contract.AREA_WAKEWORD_VOICE)
        assert DeviceMemory(tmp_path / "memory.json")["wake_word"]

    _with(scenario)


def test_a_reset_cancels_the_registration() -> None:
    async def scenario(robot: Robot) -> None:
        await robot.screen.press(contract.AREA_WAKEWORD_NEW)
        robot.sim.reset()
        await robot.screen.press(contract.AREA_WAKEWORD_VOICE)
        assert not robot.sim.memory["wake_word"]

    _with(scenario)


def test_speech_that_goes_on_cancels_the_registration_too() -> None:
    async def scenario(robot: Robot) -> None:
        robot.sim.speak("長い話" * 9)
        await robot.screen.press(contract.AREA_WAKEWORD_NEW)
        robot.sim.show_face("neutral")
        await robot.screen.press(contract.AREA_WAKEWORD_VOICE)
        assert not robot.sim.memory["wake_word"]

    _with(scenario)


def test_button_a_switches_the_wake_word_on_and_off() -> None:
    on, off = "ウェイクワード有効", "ウェイクワード無効"

    async def scenario(robot: Robot) -> None:
        async def press() -> str:
            seen = await robot.watch(robot.screen.press(contract.AREA_WAKEWORD))
            assert [t for t, *_ in seen] == [0.0, 0.5, 1.5]
            assert (robot.sounds(), seen[-1][2]) == ([BEEP], "")
            return seen[1][2]

        assert [await press() for _ in range(3)] == [on, off, on]
        # While it speaks, the wake word is off for the moment, so that this puts it on.
        robot.sim.speak("話")
        robot.sim.show_face("neutral")
        robot.sim.speaking = True
        assert await press() == on
        robot.sim.speaking = False
        robot.sim.wake_word_sleeps = True
        assert await press() == on
        assert not robot.sim.wake_word_sleeps
        assert await press() == off
        robot.sim.memory.store(wake_word=True)
        seen = await robot.watch(robot.screen.press(contract.AREA_WAKEWORD_VOICE))
        assert seen[-1][0] == 0.0
        assert await press() == on
        robot.sim.wake_word_sleeps = True
        seen = await robot.watch(robot.screen.press(contract.AREA_WAKEWORD_VOICE))
        assert seen[-1][0] == 0.0

    _with(scenario)


def test_others_are_not_noticed_while_the_wake_word_is_set() -> None:
    async def scenario(robot: Robot) -> None:
        task = asyncio.ensure_future(robot.screen.press(contract.AREA_WAKEWORD))
        await asyncio.sleep(0.1)
        assert robot.sim.occupied
        await robot.screen.press(contract.AREA_BATTERY)
        await task
        assert robot.sim.last_speech == ""

    _with(scenario)


def test_the_monologue_is_told_to_the_pages_and_goes_on_every_40_to_69_seconds() -> None:
    async def scenario(robot: Robot) -> None:
        sim = robot.sim
        task = asyncio.ensure_future(robot.screen.run())
        await robot.screen.press(contract.AREA_MONOLOGUE)
        assert robot.states[-1]["monologue"]
        pauses = []
        for _ in range(400):
            sim.show_face("neutral")
            sim._t = sim.monologue_at - 0.01
            before = len(robot.asked)
            await asyncio.sleep(0.1)
            assert len(robot.asked) == before
            sim._t = sim.monologue_at
            await asyncio.sleep(0.1)
            assert len(robot.asked) == before + 1
            pauses.append(round(sim.monologue_at - sim._t))
        assert (min(pauses), max(pauses)) == (40, 69)
        assert set(robot.asked) == set(MONOLOGUE_TOPICS)

        # While it does something else, it leaves one out.
        for busy in ("speaking", "speech_stuck", "_occupied"):
            sim.show_face("neutral")
            before, history = len(robot.asked), list(sim.chat_history)
            setattr(sim, busy, True)
            sim._t = sim.monologue_at
            await asyncio.sleep(0.1)
            setattr(sim, busy, False)
            await asyncio.sleep(0.1)
            assert len(robot.asked) == before and sim.monologue_at >= sim._t + 40
            assert sim.chat_history == history
        await robot.screen.press(contract.AREA_MONOLOGUE)
        assert not robot.states[-1]["monologue"]
        task.cancel()

    _with(scenario)
