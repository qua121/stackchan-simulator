"""Tests for the pages of AI_StackChan_Ex (AiStackChanMod, StatusMonitorMod and
VolumeSettingMod of the device)."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable

import pytest
from virtual_time import run

from stackchan_sim.web import contract
from stackchan_sim.web.ai_stackchan_ex import ExScreen, Robot
from stackchan_sim.web.simloop import SimLoop

START = "AI Stack-chan"
NEXT, PREVIOUS = contract.AREA_NEXT_PAGE, contract.AREA_PREVIOUS_PAGE


class Device:
    """The robot with its simulation, and what it has shown and played."""

    def __init__(self, chat) -> None:
        self.shown: list[tuple[str, str]] = []  # face and text, each time they change
        self.sounds: list[tuple[str, int]] = []
        self.sim = SimLoop(self._keep)
        self.sim.watchers.append(self._look)
        self.robot = Robot(self.sim, chat)
        self.screen = ExScreen(self.robot)

    async def _keep(self, message: dict) -> None:
        if message["type"] == "sound":
            self.sounds.append((message["name"], message["volume"]))

    def _look(self) -> None:
        seen = (contract.EXPRESSION_BY_INDEX[self.sim.expression], self.sim.speech_text)
        if seen not in self.shown[-1:]:
            self.shown.append(seen)

    async def press(self, *areas: str) -> None:
        for area in areas:
            await self.screen.press(area)
        await asyncio.sleep(0.1)  # until the page shows it


async def _yes(_messages: list[dict]) -> str:
    return "はい"


def _use(scenario: Callable[[Device], Awaitable[None]], chat=_yes) -> None:
    async def main() -> None:
        device = Device(chat)
        parts = (device.sim, device.robot, device.screen)
        tasks = [asyncio.create_task(part.run()) for part in parts]
        await asyncio.sleep(0.1)
        await scenario(device)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    run(main())


def _config(robot: Robot, **llm) -> None:
    robot.config.save({"ex": {"llm": llm}})
    robot.sim.reset()


# -- pages ----------------------------------------------------------------- #
def test_the_pages_follow_each_other_in_a_circle() -> None:
    async def scenario(device: Device) -> None:
        seen = []
        for area in (NEXT, NEXT, NEXT, PREVIOUS, PREVIOUS, PREVIOUS):
            await device.press(area)
            seen.append((device.sim.page, device.sim.panel.split(":")[0]))
        status, volume, talk = ("status", "Firmware Version"), ("volume", "Volume"), ("talk", "")
        assert seen == [status, volume, talk, volume, status, talk]
        assert device.sim.speech_text == START

    _use(scenario)


def test_the_code_covers_the_face_until_the_next_press() -> None:
    async def scenario(device: Device) -> None:
        device.robot.url = "http://192.0.2.1"
        assert (device.sim.panel, device.sim.speech_text) == ("", START)
        await device.press(contract.AREA_QR)
        assert (device.sim.panel, device.sim.speech_text) == ("http://192.0.2.1", "")
        await device.press(contract.AREA_QR)
        assert (device.sim.panel, device.sim.speech_text) == ("", "")

    _use(scenario)


def test_the_status_page() -> None:
    servers = [
        {"name": "天気", "disabled": True, "url": "example.local", "port": 8000},
        {"name": "b", "disabled": True, "url": "192.0.2.7", "port": 80},
    ]

    async def scenario(device: Device) -> None:
        device.robot.url = "http://192.0.2.1"
        device.sim.set_battery(42, False)
        await device.press(NEXT)
        assert device.sim.panel == (
            "Firmware Version:0.26.1\nWifi:\n  IP addr:192.0.2.1\nBattery level:  42 %\n"
        )
        await device.press(contract.AREA_TAB_AI)
        assert device.sim.panel == (
            "Service:\n  OpenAI Realtime\nMemory: Disabled\nMCP Servers:\n  (none)\n"
        )
        await device.press(NEXT, PREVIOUS)
        assert device.sim.panel.startswith("Service:")  # it keeps the tab
        await device.press(contract.AREA_TAB_SYSTEM)
        assert device.sim.panel.startswith("Firmware")

        _config(device.robot, type=3, enableMemory=True, mcpServers=servers)
        await device.press(NEXT, contract.AREA_TAB_AI)
        assert device.sim.panel == (
            "Service:\n  Gemini Live\nMemory: Enabled\nMCP Servers:\n"
            "  - 天気 [disabled]\n    example.local:8000\n  - b [disabled]\n    192.0.2.7:80\n"
        )

    _use(scenario)


@pytest.mark.parametrize(
    "kind, name", [(1, "Module LLM"), (2, "Module LLM Function"), (4, "Custom OpenAI"), (9, "Unknown")]
)
def test_the_name_of_the_ai_service(kind, name) -> None:
    device = Device(_yes)
    device.robot.llm = {**device.robot.llm, "type": kind}
    assert device.screen._ai_status().startswith(f"Service:\n  {name}\nMemory")


def test_a_server_without_a_name() -> None:
    device = Device(_yes)
    server = {"name": "", "disabled": False, "url": "a", "port": 1}
    device.robot.llm = {**device.robot.llm, "mcpServers": [server]}
    assert device.screen._ai_status().endswith("MCP Servers:\n  - (unnamed)\n    a:1\n")


# -- volume ---------------------------------------------------------------- #
def test_the_volume_page() -> None:
    async def scenario(device: Device) -> None:
        await device.press(PREVIOUS)
        assert ("neutral", "Volume Setting") in device.shown
        assert (device.sim.panel, device.sim.speech_text) == ("Volume: 120", "A:- B:Test C:+")
        await device.press(contract.AREA_VOLUME_UP)
        assert (device.sim.panel, device.robot.volume) == ("Volume: 130", 130)
        await device.press(contract.AREA_VOLUME_DOWN, contract.AREA_VOLUME_DOWN)
        assert device.sim.panel == "Volume: 110"
        # Each beep has the new volume already.
        assert device.sounds == [("beep", round(100 * (v / 255) ** 2)) for v in (130, 120, 110)]
        await device.press(contract.AREA_VOLUME_TEST)
        assert (device.sim.last_speech, device.sim.speaking) == ("volume test", False)
        assert device.sim.head_fixed

    _use(scenario)


@pytest.mark.parametrize(
    "area, before, after",
    [
        (contract.AREA_VOLUME_DOWN, 10, 0),
        (contract.AREA_VOLUME_DOWN, 9, 0),
        (contract.AREA_VOLUME_DOWN, 0, 0),
        (contract.AREA_VOLUME_UP, 245, 255),
        (contract.AREA_VOLUME_UP, 246, 255),
        (contract.AREA_VOLUME_UP, 255, 255),
    ],
)
def test_the_volume_stays_within_its_limits(area, before, after) -> None:
    async def scenario(device: Device) -> None:
        await device.press(PREVIOUS)
        device.robot.volume = before
        await device.press(area)
        assert device.robot.volume == after

    _use(scenario)


# -- talking --------------------------------------------------------------- #
async def _say(device: Device, text: str, area: str = contract.AREA_LISTEN) -> None:
    """Press ``area`` and answer once it listens."""
    task = asyncio.create_task(device.screen.press(area))
    async with asyncio.timeout(5):
        while not device.sim.listening:
            await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)  # until the page shows it
    await device.screen.hear(text)
    await task
    await asyncio.sleep(0.1)


def test_a_touch_starts_a_conversation() -> None:
    heads = []

    async def chat(messages: list[dict]) -> str:
        heads.append(device_of[0].sim.head_fixed)
        assert messages[-1] == {"role": "user", "content": "やあ"}
        return "はい"

    device_of = []

    async def scenario(device: Device) -> None:
        device_of.append(device)
        await _say(device, "やあ")
        assert device.sounds == [("beep", 22)]
        assert ("happy", "御用でしょうか？") in device.shown
        assert device.sim.last_speech == "はい"
        assert heads == [False]  # it looks around already while it thinks
        assert device.sim.head_fixed and not device.sim.occupied

    _use(scenario, chat)


@pytest.mark.parametrize("answers", [True, False])
def test_nothing_understood(answers) -> None:
    async def scenario(device: Device) -> None:
        if answers:
            await _say(device, "")
        else:
            await device.press(contract.AREA_LISTEN)
        assert device.shown[-2:] == [("sad", "聞き取れませんでした"), ("neutral", "")]
        assert (device.sim.last_speech, device.sim.head_fixed) == ("", True)

    _use(scenario)


def test_like_the_device_it_records_for_a_fixed_time() -> None:
    async def scenario(device: Device) -> None:
        device.sim.like_device = True
        task = asyncio.create_task(device.screen.press(contract.AREA_LISTEN))
        await asyncio.sleep(0.8 + 3.7)
        assert device.sim.recording
        await asyncio.sleep(0.1)
        assert not device.sim.recording
        assert device.shown[-1] == ("happy", "御用でしょうか？")  # until it knows the words
        await device.screen.hear("やあ")
        await task
        assert device.sim.last_speech == "はい"

    _use(scenario)


def test_a_conversation_without_an_llm_restarts_the_device() -> None:
    async def scenario(device: Device) -> None:
        _config(device.robot, type=3)
        starts = device.robot.start_count
        device.robot.volume = 50
        await _say(device, "やあ")
        assert device.robot.start_count > starts
        assert device.robot.volume == 120

    _use(scenario)


def test_a_busy_robot_does_not_notice_a_touch() -> None:
    async def scenario(device: Device) -> None:
        for busy in (device.sim.occupy(), contextlib.nullcontext()):
            with busy:
                if not device.sim.occupied:
                    device.sim.speak("あいうえおかきくけこ")
                await device.press(NEXT, contract.AREA_QR, contract.AREA_LISTEN)
                assert (device.sim.page, device.sim.panel) == ("talk", "")
                assert not device.sim.listening and not device.sounds

    _use(scenario)


def test_a_robot_that_is_off_does_nothing() -> None:
    async def scenario(device: Device) -> None:
        await device.press(NEXT)
        device.robot.off = True
        await device.press(NEXT)
        assert (device.sim.page, device.sim.panel) == ("status", "")
        device.sim.page = contract.PAGE_VOLUME
        await device.press(contract.AREA_VOLUME_UP)
        assert device.robot.volume == 120

    _use(scenario)


def test_switching_off_ends_what_it_was_doing() -> None:
    async def scenario(device: Device) -> None:
        task = asyncio.create_task(device.screen.press(contract.AREA_LISTEN))
        await asyncio.sleep(1)
        assert device.sim.listening
        device.robot.off = True
        await task
        await asyncio.sleep(0.1)
        assert not device.sim.listening and not device.sim.occupied

    _use(scenario)


# -- wake word ------------------------------------------------------------- #
VOICE, SWITCH, NEW = (
    contract.AREA_WAKEWORD_VOICE, contract.AREA_WAKEWORD, contract.AREA_WAKEWORD_NEW,
)


def test_the_wake_word_is_switched_on_and_off() -> None:
    async def scenario(device: Device) -> None:
        await device.press(SWITCH)
        await device.press(SWITCH)
        assert [text for _, text in device.shown] == [
            START, "ウェイクワード有効", "", "ウェイクワード無効", "",
        ]
        assert device.sounds == [("beep", 22)] * 2

    _use(scenario)


def test_a_new_wake_word_starts_a_conversation() -> None:
    async def scenario(device: Device) -> None:
        await device.press(VOICE)  # unknown yet
        await device.press(NEW)
        assert device.sounds == [("beep", 22), ("low_beep", 22)]
        assert device.sim.speech_text == "ウェイクワード登録開始"
        await device.press(SWITCH)  # has to wait
        assert device.sim.speech_text == "ウェイクワード登録開始"
        await device.press(VOICE)
        assert device.shown[-2:] == [("neutral", "ウェイクワード#0登録終了"), ("neutral", "")]
        assert device.robot.wake_words == [0]
        await _say(device, "やあ", VOICE)  # it is on now
        assert ("neutral", "ウェイクワード#0") in device.shown
        assert device.sim.last_speech == "はい"
        await device.press(SWITCH)
        shown = len(device.shown)
        await device.press(VOICE)  # off
        assert len(device.shown) == shown

    _use(scenario)


def test_ten_wake_words_fit() -> None:
    async def scenario(device: Device) -> None:
        device.robot.set_wake_words([*range(7), 8])
        for _ in range(3):  # for the last there is no room
            await device.press(NEW)
            await device.press(VOICE)
        assert device.robot.wake_words == list(range(10))
        for number in (7, 9):
            assert ("neutral", f"ウェイクワード#{number}登録終了") in device.shown
        assert device.sim.speech_text == "ウェイクワード登録開始"  # goes on waiting

    _use(scenario)


def test_the_llm_can_ask_for_the_wake_word_on_the_first_page() -> None:
    async def scenario(device: Device) -> None:
        await device.press(NEXT)
        device.robot.wake_word_tools |= {SWITCH, NEW}
        await asyncio.sleep(1)
        assert device.robot.wake_word_tools == {SWITCH, NEW}  # it waits for the page
        await device.press(PREVIOUS)
        start = time.perf_counter()
        while device.sim.speech_text != "ウェイクワード登録開始":
            assert time.perf_counter() < start + 10
            await asyncio.sleep(0.01)
        assert ("neutral", "ウェイクワード有効") in device.shown  # that one first
        assert device.robot.wake_word_tools == set()

    _use(scenario)


def test_a_reset_while_the_page_turns() -> None:
    async def scenario(device: Device) -> None:
        turning = asyncio.create_task(device.screen.press(NEXT))
        await asyncio.sleep(0.1)
        assert device.sim.page_turn == 1
        device.sim.reset()
        assert device.sim.page_turn == 0
        await turning
        await asyncio.sleep(0.1)
        assert (device.sim.page, device.sim.panel) == (contract.PAGE_TALK, "")
        assert device.sim.speech_text == START

    _use(scenario)


# The delays in the firmware's mods.
@pytest.mark.parametrize("before, area, seconds", [
    ((), NEXT, 0.3),
    ((NEXT,), NEXT, 0.3 + 1.0),  # to the volume, which tells its name first
    ((NEXT, NEXT), NEXT, 0.3),
    ((NEXT, NEXT), contract.AREA_VOLUME_UP, 0.3 + 0.5),
    ((), contract.AREA_WAKEWORD, 0.3 + 0.5 + 1.0),
    ((), contract.AREA_WAKEWORD_NEW, 0.5 + 1.5),
    ((contract.AREA_WAKEWORD_NEW,), contract.AREA_WAKEWORD_VOICE, 1.0 + 1.0),
])
def test_how_long_a_press_takes(before: tuple[str, ...], area: str, seconds: float) -> None:
    async def scenario(device: Device) -> None:
        await device.press(*before)
        start = time.perf_counter()
        await device.screen.press(area)
        assert time.perf_counter() - start == pytest.approx(seconds, abs=0.03)

    _use(scenario)


def test_the_two_beeps_before_a_wake_word() -> None:
    async def scenario(device: Device) -> None:
        pressing = asyncio.create_task(device.screen.press(contract.AREA_WAKEWORD_NEW))
        for wait_s, count in ((0.45, 1), (0.1, 2)):
            await asyncio.sleep(wait_s)
            assert len(device.sounds) == count
        await pressing

    _use(scenario)


def test_the_pages_are_told_when_the_page_begins_to_turn_and_when_it_has() -> None:
    async def scenario(device: Device) -> None:
        sim, told = device.sim, []

        async def keep(message: dict) -> None:
            if message["type"] == contract.MSG_STATE:
                told.append((sim.page, sim.page_turn, sim.panel.partition(":")[0]))

        sim._broadcast = keep
        await device.press(NEXT)
        await asyncio.sleep(1)  # nothing more changes
        assert told == [
            (contract.PAGE_TALK, 1, ""),
            (contract.PAGE_STATUS, 0, ""),
            (contract.PAGE_STATUS, 0, "Firmware Version"),
        ]

    _use(scenario)


def test_the_volume_page_leaves_the_bubble_alone_while_it_works_or_is_off() -> None:
    async def scenario(device: Device) -> None:
        await device.press(PREVIOUS)
        with device.sim.occupy():
            device.sim.speech_text = "x"
            await asyncio.sleep(0.2)
            assert device.sim.speech_text == "x"
        device.robot.off = True
        await asyncio.sleep(0.2)
        assert device.sim.speech_text == "x"

    _use(scenario)


def test_the_first_page_does_without_the_areas_of_others() -> None:
    async def scenario(device: Device) -> None:
        await device.press(contract.AREA_VOLUME_UP, contract.AREA_TAB_AI)
        assert (device.robot.volume, device.sounds) == (120, [])
        await device.press(NEXT)
        assert device.sim.panel.startswith("Firmware Version")

    _use(scenario)


def test_hiding_the_code_leaves_the_bubble_alone() -> None:
    async def scenario(device: Device) -> None:
        await device.press(contract.AREA_QR)
        device.sim.speech_text = "x"
        await device.press(contract.AREA_QR)
        assert (device.sim.speech_text, device.sim.panel) == ("x", "")

    _use(scenario)


def test_a_reset_switches_the_wake_word_off() -> None:
    async def scenario(device: Device) -> None:
        await device.press(NEW, VOICE)  # which switches it on
        device.sim.reset()
        await asyncio.sleep(0.1)
        await device.press(VOICE)
        assert (device.sim.listening, device.sim.speech_text) == (False, START)

    _use(scenario)


def test_without_a_registered_word_none_is_recognised() -> None:
    async def scenario(device: Device) -> None:
        await device.press(SWITCH, VOICE)
        assert (device.sim.listening, device.sim.speech_text) == (False, "")

    _use(scenario)


def test_a_reset_hides_the_code_and_ends_the_registration() -> None:
    async def scenario(device: Device) -> None:
        await device.press(NEW, contract.AREA_QR)
        assert device.sim.panel == device.robot.url
        device.sim.reset()
        await asyncio.sleep(0.1)
        assert device.sim.panel == ""
        await device.press(contract.AREA_QR)
        assert device.sim.panel == device.robot.url  # the first press since then
        await device.press(SWITCH)
        assert ("neutral", "ウェイクワード有効") in device.shown  # no longer registering

    _use(scenario)


def test_the_status_page_leaves_the_bubble_as_it_was() -> None:
    async def scenario(device: Device) -> None:
        await device.press(NEXT)
        assert device.sim.speech_text == START

    _use(scenario)
