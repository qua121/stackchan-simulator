"""What AI_StackChan_Ex remembers and says.

The role, the long-term memory and the settings are read when the device starts; changes
reach the LLM only after a restart. The conversation is kept until then.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
from collections.abc import Coroutine, Iterable
from typing import Any, NamedTuple, TypeVar

import httpx

from .. import arduino_json, contract
from ..ai.base import ChatBackend, UnreadableReply
from ..ai.llm_openai import OpenAICompatChat
from ..conversation import (
    FAILURE_SECONDS,
    FAILURE_TEXT,
    THINKING_TEXT,
    UNREADABLE_TEXT,
    report_failure,
    tell_failure,
)
from ..simloop import SimLoop
from . import tools
from .config import LLM_CHATGPT, LLM_CUSTOM_OPENAI, Config
from .mcp_client import McpClient

DEFAULT_MODEL = "gpt-4o"
DEFAULT_ROLE = "You are an AI robot named Stack-chan. Please speak in Japanese."
WITH_MEMORY = (
    "When the user tells you about themselves (likes, hobbies and so on) or something "
    "worth remembering happens, use the update_memory tool to put a summary into the "
    "User Info of this prompt. Keep what the old User Info says as far as you can."
)
WITHOUT_MEMORY = "Memory function disabled. Do not use update_memory tool."
USER_INFO = "User Info: "
_MAX_HISTORY = 20
_NO_MODEL_TEXT = "モデル未設定"
_NO_MODEL_S = 1.5
_MAX_REQUESTS = 10  # for one question
START_TEXT = "AI Stack-chan"  # until something else is shown
_VOLUME = 120
_BRIGHTNESS = 127
ALARM_S = 6.0
_GOOD_NIGHT_TEXT = "おやすみなさい。"
_GOOD_NIGHT_S = 2.0
POLL_S = 1 / 60
# Its waits at a restart: before it connects to the MCP servers, and after that, even if
# there are none. The time to connect to Wi-Fi is unknown and not included.
_WIFI_S = 1.0
_MCP_WAIT_S = 3.0

_T = TypeVar("_T")


class PoweredOff(Exception):
    """The robot was switched off meanwhile."""


class Timer(NamedTuple):
    end: float  # sim time
    action: str


class Robot:
    """The firmware's state, on the simulated body ``sim``. A reset of that restarts it.

    :meth:`run` has to run meanwhile.
    """

    functions = tools.FUNCTIONS  # what the LLM can call
    can_speak = True  # what others want it to say
    mcp_timeout_s: float | None = None
    llm_types = (LLM_CHATGPT, LLM_CUSTOM_OPENAI)  # the others are not part of this build

    def __init__(self, sim: SimLoop, backend: ChatBackend | None):
        self.sim = sim
        self.config = Config(sim.memory)
        self._backend = backend
        self.url = "http://127.0.0.1"  # shown as a QR code
        self._starting: contextlib.AbstractContextManager | None = None
        sim.on_reset.append(self._start)
        self._start()

    def _start(self, restarted: bool = False) -> None:
        self.llm = llm = self.config.llm  # saving replaces only the one in config
        self.llm_ready = llm["type"] in self.llm_types
        # It chooses its own server, but /config cannot save the model that this needs.
        self._no_model = llm["type"] == LLM_CUSTOM_OPENAI
        self.memory_enabled = with_memory = llm["enableMemory"]
        self._system = [
            {"role": "system", "content": text}
            for text in (
                self.role,
                WITH_MEMORY if with_memory else WITHOUT_MEMORY,
                self.user_info if with_memory else USER_INFO,
            )
        ]
        self._history: list[dict[str, str]] = []
        self.sim.head_fixed = True  # it looks around only while talking
        self.sim.head_shift = self.config.head_shift
        self.sim.page = contract.PAGE_TALK
        self.sim.panel = ""
        self.sim.page_turn = 0
        self.sim.speech_text = START_TEXT
        self.volume = _VOLUME
        self.timer: Timer | None = None
        self._alarm_due = False  # rings when the robot has time
        self.wake_word_tools: set[str] = set()  # called, but not carried out yet
        self.off = False  # until a reset
        self.set_brightness(_BRIGHTNESS)
        self._servers = [
            McpClient(server["name"], server["url"], server["port"], lambda: self.sim.t)
            for server in llm["mcpServers"]
            if self.llm_ready and not server["disabled"]
        ]
        for client in self._servers:
            client.timeout_s = self.mcp_timeout_s
        self.start_count = getattr(self, "start_count", 0) + 1
        self._restarted = restarted
        if (self._servers or restarted) and self._starting is None:  # requests wait for run()
            self._starting = self.sim.occupy()
            self._starting.__enter__()

    @property
    def started(self) -> bool:
        """Whether it has finished starting."""
        return self._starting is None

    def set_brightness(self, brightness: int) -> None:
        """Set the screen's brightness (0-255); the pages show it as at the start at most."""
        self.brightness = brightness
        self.sim.screen_brightness = min(100, round(100 * brightness / _BRIGHTNESS))

    async def restart(self) -> None:
        """Restart as after a crash or by ``/config/restart``, which takes a while."""
        self.sim.reset()
        self._start(restarted=True)
        await self.sim.broadcast_state()

    async def run(self) -> None:
        """Connect to the MCP servers after each start and watch the timer."""
        while True:
            if self._starting is not None:
                await self._finish_start()
            await self._watch_timer()
            await asyncio.sleep(POLL_S)

    async def until_off(self, work: Coroutine[Any, Any, _T]) -> _T:
        """The result of ``work``; raises :class:`PoweredOff` if the power goes first."""
        task = asyncio.ensure_future(work)
        try:
            while not task.done():
                await asyncio.wait([task], timeout=POLL_S)
                if self.off:
                    raise PoweredOff
            return task.result()
        finally:
            task.cancel()

    async def _finish_start(self) -> None:
        start = self.start_count
        if self._restarted and not await self._wait(_WIFI_S):
            return
        for server in self._servers:
            await server.connect()
            if start != self.start_count:
                return  # restarted meanwhile
        if self._restarted and self._waits_for_mcp and not await self._wait(_MCP_WAIT_S):
            return
        self._starting.__exit__(None, None, None)
        self._starting = None

    @property
    def _waits_for_mcp(self) -> bool:
        """Whether it waits after connecting to the MCP servers."""
        return self.llm_ready

    async def _wait(self, seconds: float) -> bool:
        """Wait in the robot's time; false if it was restarted meanwhile."""
        start, end = self.start_count, self.sim.t + seconds
        while self.sim.t < end and start == self.start_count:
            await asyncio.sleep(POLL_S)
        return start == self.start_count

    # -- timer ------------------------------------------------------------- #
    def start_timer(self, seconds: float, action: str) -> None:
        self.timer = Timer(self.sim.t + seconds, action)

    async def _watch_timer(self) -> None:
        sim, timer = self.sim, self.timer
        notices = self._can_notify()
        if self._alarm_due and notices:  # also while the next timer runs
            self._alarm_due = False
            with sim.occupy():
                await self._ring()
        elif timer is None:
            return
        elif (left := timer.end - sim.t) > 0:
            if notices:
                self._show_countdown(left)
        elif timer.action == tools.SHUTDOWN:  # does not wait for the end of a speech
            self.timer = None
            sim.speech_text = _GOOD_NIGHT_TEXT
            start = self.start_count
            await asyncio.sleep(_GOOD_NIGHT_S)
            if start != self.start_count:
                return  # restarted meanwhile
            self.off = True
            self.set_brightness(0)
            sim.show_face("neutral")
            await sim.broadcast_state()
        else:
            self.timer = None
            self._alarm_due = True

    def _show_countdown(self, left: float) -> None:
        self.sim.speech_text = f"残り{math.floor(left)}秒"

    def _can_notify(self) -> bool:
        """Whether it has time for the timer."""
        sim = self.sim
        return sim.page == contract.PAGE_TALK and not (sim.speaking or sim.occupied)

    def play_tone(self, name: str) -> None:
        self.sim.play_sound(name, round(100 * self.loudness))

    @property
    def loudness(self) -> float:
        """How loud the volume makes a sound (0..1)."""
        return (self.volume / 255) ** 2

    async def _ring(self) -> None:
        self.sim.speech_text = ""
        self.play_tone(contract.SOUND_ALARM)
        await asyncio.sleep(ALARM_S)

    # -- memory ------------------------------------------------------------ #
    @property
    def role(self) -> str:
        return str(self.sim.memory["ex_role"]) or DEFAULT_ROLE

    def set_role(self, role: str) -> None:
        self.sim.memory.store(ex_role=role)

    @property
    def user_info(self) -> str:
        return USER_INFO + str(self.sim.memory["ex_user_info"])

    def set_user_info(self, text: str) -> None:
        self.sim.memory.store(ex_user_info=text)

    @property
    def wake_words(self) -> list[int]:
        """Numbers of the registered wake words, in order."""
        return [int(digit) for digit in str(self.sim.memory["ex_wake_words"])]

    def set_wake_words(self, numbers: Iterable[int]) -> None:
        self.sim.memory.store(ex_wake_words="".join(map(str, sorted(numbers))))

    # -- talking ----------------------------------------------------------- #
    async def speech(self, text: str) -> None:
        """Say ``text`` and return at its end."""
        if not text:
            return
        self.sim.head_fixed = False
        self.sim.speak(text, bubble=False)
        await self.sim.wait_until_silent()
        self.sim.head_fixed = True

    async def chat(self, text: str) -> None:
        """Answer ``text`` aloud. Raises :class:`tools.Crash` where the device crashes."""
        if not self.llm_ready:
            raise tools.Crash("no LLM")
        with self.sim.occupy():
            self._remember(role="user", content=text)
            function = ""
            for _ in range(_MAX_REQUESTS):
                answer, function = await self._ask(function)
                await self.sim.broadcast_state()  # a function may change the screen
                if not function:
                    self._remember(role="assistant", content=answer)
                    await self.speech(answer)
                    break
                self._remember(role="function", name=function, content=answer)
            # The results are only for the present answer.
            self._history = [m for m in self._history if m["role"] != "function"]

    def _remember(self, **message: str) -> None:
        self._history.append(message)
        del self._history[:-_MAX_HISTORY]

    async def _ask(self, called: str) -> tuple[str, str]:
        """The answer of the LLM, or what the device says instead.

        If the LLM called a function, its result and its name. If the request fails, the
        device takes its own words for a result of ``called``, the function before.
        """
        sim = self.sim
        sim.show_face("doubt", THINKING_TEXT)
        if self._no_model:
            await self._show_failure(_NO_MODEL_TEXT, _NO_MODEL_S)
            return "", ""
        try:
            payload = await self._post([*self._system, *self._history])
        finally:
            sim.show_face("neutral")
        if payload is None:  # told already
            await self._show_failure(UNREADABLE_TEXT)
            return UNREADABLE_TEXT, called
        if not payload:
            await self._show_failure(FAILURE_TEXT)
            return FAILURE_TEXT, called
        try:
            message = _message(arduino_json.loads(payload))
        except arduino_json.DeserializationError:
            tell_failure(sim, "応答が JSON ではありません")
            await self._show_failure(UNREADABLE_TEXT)
            return UNREADABLE_TEXT, called
        content = message.get("content")
        if isinstance(content, str):
            return content.replace("\n", " "), ""
        function = message.get("function_call")
        name, args = (
            function.get(key) if isinstance(function, dict) else None
            for key in ("name", "arguments")
        )
        name = name if isinstance(name, str) else ""
        if not name:
            tell_failure(sim, "応答に文も関数もありません")
        return await self._call(name, args if isinstance(args, str) else ""), name

    async def _call(self, name: str, text: str) -> str:
        """The result of a function that the LLM called with the JSON ``text``."""
        try:
            args = arduino_json.loads(text)
        except arduino_json.DeserializationError:
            if name:
                tell_failure(self.sim, "関数の引数が JSON ではありません")
            await self._show_failure(UNREADABLE_TEXT)
            return UNREADABLE_TEXT
        for server in self._servers:
            if server.has(name):
                return await server.call(name, args)
        return tools.call(self, name, args)

    async def _show_failure(self, text: str, seconds: float = FAILURE_SECONDS) -> None:
        self.sim.show_face("sad", text)
        await asyncio.sleep(seconds)
        self.sim.show_face("neutral")

    async def _post(self, messages: list[dict[str, Any]]) -> str | None:
        """What the LLM server answers; empty if the request failed, None if unreadable."""
        backend = self._backend
        if isinstance(backend, OpenAICompatChat):
            functions = [f for server in self._servers for f in server.tools]
            document = {
                "model": backend.model,
                "messages": messages,
                "functions": [*functions, *self.functions],
            }
            try:
                response = await backend.post(document)
                response.raise_for_status()
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                report_failure(self.sim, backend, exc)
                return ""
            if not response.content:
                tell_failure(self.sim, "応答が空です")
            return response.content.decode(errors="replace")
        try:
            answer = await backend(messages)
        except (json.JSONDecodeError, UnreadableReply) as exc:
            report_failure(self.sim, backend, exc)
            return None
        except Exception as exc:
            report_failure(self.sim, backend, exc)
            return ""
        return json.dumps({"choices": [{"message": {"content": answer or ""}}]})


def _message(document: Any) -> dict:
    """The first message in the answer of the LLM server; empty if there is none."""
    try:
        message = document["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        return {}
    return message if isinstance(message, dict) else {}
