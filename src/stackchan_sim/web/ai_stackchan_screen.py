"""Touch screen and buttons of the AI_StackChan2 firmware.

Written for this project from the observable behaviour of ``robo8080/AI_StackChan2``
(3022de6, ``main.cpp``): the top starts a voice conversation, the left edge toggles
talking to itself, the right edge says the battery level and the middle keeps the head
facing forward. Button A switches the wake word on and off, button B registers one.

Voices are not told apart: contract.AREA_WAKEWORD_VOICE stands for the user saying the
registered word. The sound of the beep is not modelled; the time it takes is.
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
WAKE_WORD_ON_TEXT = "ウェイクワード有効"
WAKE_WORD_OFF_TEXT = "ウェイクワード無効"
REGISTERING_TEXT = "ウェイクワード登録開始"
REGISTERED_TEXT = "ウェイクワード登録終了"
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
_REGISTER_BEEPS_S = (0.5, 1.0)  # after each of its two beeps begins
_TURN_FORWARD_S = 0.5  # before it asks for the wake word
_PLAYBACK_S = 1.0  # it repeats the new wake word, however long that is
_NOTICE_S = 1.0
_MONOLOGUE_S = (40, 69)
_POLL_S = 0.05
# 400 times 150 samples at 16 kHz. The device never notices that the user has finished.
# Unless the simulator is to be like the device, the browser decides that instead.
_RECORDING_S = 3.75
# This only ends the wait if the answer of the browser never comes.
_LISTEN_TIMEOUT_S = 15.0

_WAKE_WORD_AREAS = (
    contract.AREA_WAKEWORD, contract.AREA_WAKEWORD_NEW, contract.AREA_WAKEWORD_VOICE,
)


class Screen:
    """Reacts to presses, and to what is said to the microphone."""

    def __init__(
        self, sim: SimLoop, chat: ChatBackend | None, rng: random.Random | None = None
    ):
        self._sim = sim
        self._chat = chat
        self._rng = rng or random.Random()
        self._heard: asyncio.Future[str] | None = None  # while listening
        self._wake_word_on = False
        # The number of utterances when registering a wake word began: the next one
        # cancels it. None unless registering.
        self._registering_at: int | None = None
        sim.on_reset.append(self._forget_wake_word)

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
            sim.fix_head(not sim.head_fixed)
            self._play_tone(contract.SOUND_BEEP)
            await sim.broadcast_state()
            return
        if sim.speaking and area in (contract.AREA_LISTEN, contract.AREA_WAKEWORD_VOICE):
            return
        if area in _WAKE_WORD_AREAS:
            with sim.occupy():
                await self._use_wake_word(area)
            return
        if area == contract.AREA_LISTEN:  # an answer may come during the beep
            self._heard = asyncio.get_running_loop().create_future()
        with sim.occupy():
            await self._beep()
            if area == contract.AREA_LISTEN:
                await self._talk()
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

    def _play_tone(self, name: str) -> None:
        self._sim.play_sound(name, round(100 * (self._sim.volume / 255) ** 2))

    async def _beep(self) -> None:
        self._play_tone(contract.SOUND_BEEP)
        await asyncio.sleep(_BEEP_S)

    async def _talk(self) -> None:
        if text := await self._listen():
            await self._answer(text)
        else:
            await self._show_not_heard()

    # -- wake word --------------------------------------------------------- #
    @property
    def _awaits_new_word(self) -> bool:
        return self._registering_at == self._sim.utterances

    def _forget_wake_word(self) -> None:
        """Begin as after switching on. A registered word stays in the memory."""
        self._wake_word_on = False
        self._registering_at = None

    async def _use_wake_word(self, area: str) -> None:
        if area == contract.AREA_WAKEWORD_NEW:
            await self._begin_registering()
        elif area == contract.AREA_WAKEWORD_VOICE:
            await self._hear_wake_word()
        elif not self._awaits_new_word:
            await self._beep()
            # While it speaks, the wake word is off for the moment: this puts it on.
            sleeps = self._sim.speaking or self._sim.wake_word_sleeps
            self._wake_word_on = sleeps or not self._wake_word_on
            self._sim.wake_word_sleeps = False
            await self._notify(WAKE_WORD_ON_TEXT if self._wake_word_on else WAKE_WORD_OFF_TEXT)

    async def _begin_registering(self) -> None:
        sim = self._sim
        for name, seconds in zip((contract.SOUND_BEEP, contract.SOUND_LOW_BEEP), _REGISTER_BEEPS_S):
            self._play_tone(name)
            await asyncio.sleep(seconds)
        sim.monologue_at = None
        self._wake_word_on = False
        sim.head_fixed = True
        await sim.broadcast_state()
        await asyncio.sleep(_TURN_FORWARD_S)
        # The end of an utterance cancels it as well.
        self._registering_at = None if sim.speaking else sim.utterances
        sim.speech_text = REGISTERING_TEXT

    async def _hear_wake_word(self) -> None:
        sim = self._sim
        if self._awaits_new_word:
            await asyncio.sleep(_PLAYBACK_S)
            sim.memory.store(wake_word=True)
            await self._notify(REGISTERED_TEXT)
            self._registering_at = None
            sim.head_fixed = False
            await sim.broadcast_state()
        elif (
            self._wake_word_on and not sim.wake_word_sleeps and sim.memory["wake_word"]
        ):
            self._heard = asyncio.get_running_loop().create_future()
            await self._beep()
            await self._talk()

    async def _notify(self, text: str) -> None:
        self._sim.speech_text = text
        await asyncio.sleep(_NOTICE_S)
        self._sim.speech_text = ""

    # -- voice ------------------------------------------------------------- #
    def recorded(self) -> None:
        """The microphone stopped; what was said is being recognised."""
        if self._sim.listening and not self._sim.like_device:
            self._end_recording()

    def _end_recording(self) -> None:
        self._sim.recording = False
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
        if not self._sim.speech_stuck:
            await converse(self._sim, self._chat, text)

    async def run(self) -> None:
        """Talk to itself now and then, while that is on, until cancelled."""
        sim = self._sim
        while True:
            await asyncio.sleep(_POLL_S)
            if sim.monologue_at is None or sim.t < sim.monologue_at:
                continue
            self._plan_monologue()
            if not (sim.speaking or sim.occupied or sim.speech_stuck):
                await converse(sim, self._chat, self._rng.choice(MONOLOGUE_TOPICS))

    def _plan_monologue(self) -> None:
        self._sim.monologue_at = self._sim.t + self._rng.randint(*_MONOLOGUE_S)

    async def _announce(self, text: str) -> None:
        if self._sim.speaking:  # until the next speech has its sound
            self._sim.set_expression(contract.EXPRESSION_BY_INDEX.index("happy"))
        else:
            self._sim.show_face("happy")
        await asyncio.sleep(_ANNOUNCE_S)
        self._sim.speak(text, waits=True)

    async def _listen(self) -> str:
        """What the user says; empty if nothing was understood."""
        sim = self._sim
        sim.monologue_at = None
        sim.listening = sim.recording = True
        sim.show_face("happy", LISTENING_TEXT)
        try:
            await sim.broadcast_state()
            if sim.like_device:
                await asyncio.sleep(_RECORDING_S)
                self._end_recording()
                await sim.broadcast_state()
            text = ""
            with contextlib.suppress(TimeoutError):
                text = await asyncio.wait_for(self._heard, _LISTEN_TIMEOUT_S)
        finally:
            self._heard = None
            sim.listening = sim.recording = False
        await sim.broadcast_state()
        return text

    async def _show_not_heard(self) -> None:
        self._sim.show_face("sad", NOT_HEARD_TEXT)
        await asyncio.sleep(_NOT_HEARD_S)
        self._sim.show_face("neutral")
