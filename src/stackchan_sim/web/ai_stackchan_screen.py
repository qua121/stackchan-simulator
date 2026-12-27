"""Touch screen of the AI_StackChan2 firmware: the four areas that do something.

Written for this project from the observable behaviour of ``robo8080/AI_StackChan2``
(3022de6, ``main.cpp``): the top starts a voice conversation, the left edge toggles
talking to itself, the right edge says the battery level and the middle keeps the head
facing forward.

Not modelled: the wake word (buttons A and B) and the sound of the beep when an area is
pressed. The time it takes is.
"""

from __future__ import annotations

import asyncio
import contextlib
import random

from . import contract
from .ai.base import ChatBackend
from .conversation import converse
from .simloop import SimLoop

LISTENING_TEXT = "御用でしょうか？"
RECORDED_TEXT = "わかりました"  # while the speech is recognised
NOT_HEARD_TEXT = "聞き取れませんでした"
MONOLOGUE_ON_TEXT = "独り言始めます。"
MONOLOGUE_OFF_TEXT = "独り言やめます。"
#: What it asks itself, as if the user had said it.
MONOLOGUE_TOPICS = (
    "あなたは誰", "楽しい", "怒った", "可愛い", "悲しい", "眠い", "ジョークを言って",
    "泣きたい", "怒ったぞ", "こんにちは", "お疲れ様", "詩を書いて", "疲れた",
    "お腹空いた", "嫌いだ", "苦しい", "俳句を作って", "歌をうたって",
)

_BEEP_S = 0.5  # the device waits for its beep; not for the middle area
_ANNOUNCE_S = 1.0  # happy face before an announcement
_NOT_HEARD_S = 2.0
_MONOLOGUE_S = (40, 69)
_POLL_S = 0.05
# The device records for 3.75 s. Here the browser decides when the user has finished;
# this only ends the wait if its answer never comes.
_LISTEN_TIMEOUT_S = 15.0


class Screen:
    """Reacts to presses, and to what is said to the microphone."""

    def __init__(
        self, sim: SimLoop, chat: ChatBackend | None, rng: random.Random | None = None
    ):
        self._sim = sim
        self._chat = chat
        self._rng = rng or random.Random()
        self._heard: asyncio.Future[str] | None = None  # while listening

    async def press(self, area: str) -> None:
        """Do what the area does. Like the device, a busy robot does not notice."""
        sim = self._sim
        if area not in contract.SCREEN_AREAS:
            raise ValueError(f"unknown screen area: {area!r}")
        if sim.is_product:
            raise ValueError("画面の操作は M5Stack 製品版の構成では使えません")
        if sim.occupied:
            return
        if area == contract.AREA_HEAD:
            sim.head_fixed = not sim.head_fixed
            await sim.broadcast_state()
            return
        if area == contract.AREA_LISTEN and sim.speaking:
            return
        if area == contract.AREA_LISTEN:  # an answer may come during the beep
            self._heard = asyncio.get_running_loop().create_future()
        with sim.occupy():
            await asyncio.sleep(_BEEP_S)
            if area == contract.AREA_LISTEN:
                if text := await self._listen():
                    await self._answer(text)
                else:
                    await self._show_not_heard()
            elif area == contract.AREA_BATTERY:
                charging = "充電中、" if sim.battery_charging else ""
                await self._announce(
                    f"{charging}バッテリーのレベルは{sim.battery_level}％です。"
                )
            elif sim.monologue_at is None:
                self._plan_monologue()
                await sim.broadcast_state()
                await self._announce(MONOLOGUE_ON_TEXT)
            else:
                sim.monologue_at = None
                await sim.broadcast_state()
                await self._announce(MONOLOGUE_OFF_TEXT)

    def recorded(self) -> None:
        """The microphone stopped; what was said is being recognised."""
        if self._sim.listening:
            self._sim.speech_text = RECORDED_TEXT

    def hear_pcm(self, sound: bytes) -> None:
        """Take sound of the microphone. This firmware gets only the text, by hear()."""

    async def hear(self, text: str) -> None:
        """Take the result of the speech recognition; empty if nothing was understood."""
        if self._heard is not None:
            if not self._heard.done():
                self._heard.set_result(text)
        elif text:
            await self._sim.wait_until_free()  # does not cut off what it is saying
            await self._answer(text)

    async def _answer(self, text: str) -> None:
        await converse(self._sim, self._chat, text)

    async def run(self) -> None:
        """Talk to itself now and then, while that is on, until cancelled."""
        sim = self._sim
        while True:
            await asyncio.sleep(_POLL_S)
            if sim.monologue_at is None or sim.t < sim.monologue_at:
                continue
            self._plan_monologue()
            if not (sim.speaking or sim.occupied):
                await converse(sim, self._chat, self._rng.choice(MONOLOGUE_TOPICS))

    def _plan_monologue(self) -> None:
        self._sim.monologue_at = self._sim.t + self._rng.randint(*_MONOLOGUE_S)

    async def _announce(self, text: str) -> None:
        self._sim.show_face("happy")
        await asyncio.sleep(_ANNOUNCE_S)
        self._sim.speak(text)

    async def _listen(self) -> str:
        """What the user says; empty if nothing was understood."""
        sim = self._sim
        sim.monologue_at = None
        sim.listening = True
        sim.show_face("happy", LISTENING_TEXT)
        try:
            await sim.broadcast_state()
            text = ""
            with contextlib.suppress(TimeoutError):
                text = await asyncio.wait_for(self._heard, _LISTEN_TIMEOUT_S)
        finally:
            self._heard = None
            sim.listening = False
        await sim.broadcast_state()
        return text

    async def _show_not_heard(self) -> None:
        self._sim.show_face("sad", NOT_HEARD_TEXT)
        await asyncio.sleep(_NOT_HEARD_S)
        self._sim.show_face("neutral")
