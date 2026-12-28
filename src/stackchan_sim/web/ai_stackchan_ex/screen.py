"""Touch screen and buttons of AI_StackChan_Ex: its three pages and the wake word.

Which areas each page has is in ``contract.EX_AREAS``. A wake word is not recognised by
its sound: ``wakeword_voice`` stands for the user saying it.

Not modelled: the QR code itself (only the address below it), the head sensor of
the official product, and the memory and MAC address among the status.
"""

from __future__ import annotations

import asyncio
import contextlib

from .. import contract
from ..ai_stackchan_screen import Screen
from .robot import START_TEXT, PoweredOff, Robot
from .tools import Crash

_VERSION = "0.26.1"
# The names by LLM type. The device has only these, also in the build without Realtime.
_AI_SERVICES = {
    0: "OpenAI Realtime",
    1: "Module LLM",
    2: "Module LLM Function",
    3: "Gemini Live",
    4: "Custom OpenAI",
}
_PAGES = list(contract.EX_AREAS)
_FLICKS = {contract.AREA_NEXT_PAGE: 1, contract.AREA_PREVIOUS_PAGE: -1}
_AREAS = {*contract.SCREEN_AREAS, *_FLICKS}.union(*contract.EX_AREAS.values())
_MAX_WAKE_WORDS = 10
_VOLUME_STEP = 10
_MAX_VOLUME = 255

_BEEP_S = (0.3, 0.5)  # before and after a beep begins
_NOTICE_S = 1.0
_SLIDE_S = 0.3  # the face moves out 60 px every 50 ms before the page changes
_REGISTER_BEEPS_S = (0.5, 1.5)  # after each of its two beeps begins
_PLAYBACK_S = 1.0  # it repeats the new wake word, however long that is
_POLL_S = 0.05


class ExScreen(Screen):
    """Reacts to presses; :meth:`run` has to run meanwhile."""

    _areas = contract.EX_AREAS

    def __init__(self, robot: Robot):
        super().__init__(robot.sim, None)
        self._robot = robot
        robot.sim.on_reset.append(self._start)
        self._start()

    def _start(self) -> None:
        self._qr_on = False  # changed by each press, even if a page hid the code since
        self._qr_shown = False
        self._shows_ai_tab = False
        self._registering = False
        self._wake_word_on = False

    async def press(self, area: str) -> None:
        """Do what the area does. A busy robot does not notice, nor one that is off."""
        sim, robot = self._sim, self._robot
        if area not in _AREAS:
            raise ValueError(f"unknown screen area: {area!r}")
        if robot.off or self._is_busy():
            return
        if area not in _FLICKS and area not in self._areas[sim.page]:
            return
        if area == contract.AREA_LISTEN:  # an answer may come during the beep
            self._heard = asyncio.get_running_loop().create_future()
        with contextlib.suppress(PoweredOff):
            await robot.until_off(self._do(area))

    def _is_busy(self) -> bool:
        return self._sim.speaking or self._sim.occupied

    async def _do(self, area: str) -> None:
        sim, robot = self._sim, self._robot
        with sim.occupy():
            if area in _FLICKS:
                await self._turn_page(_FLICKS[area])
            elif area == contract.AREA_LISTEN:
                await self._talk()
            elif area == contract.AREA_QR:
                self._qr_on = self._qr_shown = not self._qr_on
                if self._qr_on:
                    sim.speech_text = ""
            elif area == contract.AREA_WAKEWORD:
                await self._switch_wake_word()
            elif area == contract.AREA_WAKEWORD_NEW:
                await self._begin_registering()
            elif area == contract.AREA_WAKEWORD_VOICE:
                await self._hear_wake_word()
            elif area in (contract.AREA_TAB_SYSTEM, contract.AREA_TAB_AI):
                self._shows_ai_tab = area == contract.AREA_TAB_AI
            elif area == contract.AREA_VOLUME_TEST:
                await robot.speech("volume test")
            else:
                step = _VOLUME_STEP if area == contract.AREA_VOLUME_UP else -_VOLUME_STEP
                robot.volume = min(max(robot.volume + step, 0), _MAX_VOLUME)
                await self._beep()

    async def _beep(self) -> None:
        before, after = _BEEP_S
        await asyncio.sleep(before)
        self._robot.play_tone(contract.SOUND_BEEP)
        await asyncio.sleep(after)

    def _end_recording(self) -> None:
        """It goes on showing that it listens while the speech is recognised."""
        self._sim.recording = False

    async def run(self) -> None:
        """Keep the page up to date and do what the LLM asked for, until cancelled."""
        sim, robot = self._sim, self._robot
        while True:
            await asyncio.sleep(_POLL_S)
            if not robot.off:
                if self._is_busy():
                    continue
                if sim.page == contract.PAGE_VOLUME:
                    sim.speech_text = "A:- B:Test C:+"
                elif sim.page == contract.PAGE_TALK:
                    for area in (contract.AREA_WAKEWORD, contract.AREA_WAKEWORD_NEW):
                        if area in robot.wake_word_tools:
                            robot.wake_word_tools.remove(area)
                            await self.press(area)
            panel = "" if robot.off else self._panel()
            if panel != sim.panel:
                sim.panel = panel
                await sim.broadcast_state()

    # -- pages ------------------------------------------------------------- #
    async def _turn_page(self, step: int) -> None:
        sim, page = self._sim, self._sim.page
        start = self._robot.start_count
        sim.page_turn = step
        await sim.broadcast_state()
        try:
            await asyncio.sleep(_SLIDE_S)
        finally:
            sim.page_turn = 0
        if start != self._robot.start_count:
            return  # restarted meanwhile
        sim.page = _PAGES[(_PAGES.index(sim.page) + step) % len(_PAGES)]
        # Its window stays open, so that the next page cannot use it.
        self._qr_shown = self._qr_shown and page == contract.PAGE_TALK
        sim.panel = self._robot.url if self._qr_shown else ""
        if sim.page == contract.PAGE_TALK:
            sim.speech_text = START_TEXT
        elif sim.page == contract.PAGE_VOLUME:
            sim.speech_text = "Volume Setting"
        await sim.broadcast_state()
        if sim.page == contract.PAGE_VOLUME:
            await asyncio.sleep(_NOTICE_S)

    def _panel(self) -> str:
        """The text of the window over the face; empty if there is none."""
        page = self._sim.page
        if self._qr_shown:
            return self._robot.url
        if page == contract.PAGE_VOLUME:
            return f"Volume: {self._robot.volume}"
        if page == contract.PAGE_STATUS:
            return self._ai_status() if self._shows_ai_tab else self._system_status()
        return ""

    def _system_status(self) -> str:
        address = self._robot.url.removeprefix("http://")
        return (
            f"Firmware Version:{_VERSION}\nWifi:\n  IP addr:{address}\n"
            f"Battery level:  {self._sim.battery_level} %\n"
        )

    def _ai_status(self) -> str:
        llm = self._robot.llm
        lines = [
            "Service:",
            f"  {self._service_name()}",
            f"Memory: {'Enabled' if llm['enableMemory'] else 'Disabled'}",
            "MCP Servers:",
        ]
        for server in llm["mcpServers"]:
            mark = " [disabled]" if server["disabled"] else ""
            lines += [
                f"  - {server['name'] or '(unnamed)'}{mark}",
                f"    {server['url']}:{server['port']}",
            ]
        if not llm["mcpServers"]:
            lines.append("  (none)")
        return "\n".join(lines) + "\n"

    def _service_name(self) -> str:
        return _AI_SERVICES.get(self._robot.llm["type"], "Unknown")

    # -- talking ----------------------------------------------------------- #
    async def _talk(self) -> None:
        sim = self._sim
        await self._beep()
        text = await self._listen()
        sim.head_fixed = False  # already while it thinks
        try:
            if text:
                await self._answer(text)
            else:
                await self._show_not_heard()
        finally:
            sim.head_fixed = True

    async def _answer(self, text: str) -> None:
        if self._robot.off:
            return
        try:
            await self._robot.chat(text)
        except Crash:
            await self._robot.restart()

    # -- wake word --------------------------------------------------------- #
    async def _switch_wake_word(self) -> None:
        if self._registering:
            return
        await self._beep()
        self._wake_word_on = not self._wake_word_on
        await self._notify(f"ウェイクワード{'有効' if self._wake_word_on else '無効'}")

    async def _begin_registering(self) -> None:
        for name, seconds in zip((contract.SOUND_BEEP, contract.SOUND_LOW_BEEP), _REGISTER_BEEPS_S):
            self._robot.play_tone(name)
            await asyncio.sleep(seconds)
        self._registering = True
        self._sim.speech_text = "ウェイクワード登録開始"

    async def _hear_wake_word(self) -> None:
        known = self._robot.wake_words
        if self._registering:
            await asyncio.sleep(_PLAYBACK_S)
            free = [n for n in range(_MAX_WAKE_WORDS) if n not in known]
            if not free:
                return
            self._robot.set_wake_words([*known, free[0]])
            self._registering, self._wake_word_on = False, True
            await self._notify(f"ウェイクワード#{free[0]}登録終了")
        elif self._wake_word_on and known:
            self._sim.speech_text = f"ウェイクワード#{known[0]}"
            self._heard = asyncio.get_running_loop().create_future()
            await self._talk()
