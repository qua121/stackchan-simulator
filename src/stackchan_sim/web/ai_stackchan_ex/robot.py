"""What AI_StackChan_Ex remembers and says.

The role, the long-term memory and the settings are read when the device starts; changes
reach the LLM only after a restart. The conversation is kept until then.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from .. import arduino_json
from ..ai.base import ChatBackend, UnreadableReply
from ..ai.llm_openai import OpenAICompatChat
from ..conversation import FAILURE_SECONDS, FAILURE_TEXT, THINKING_TEXT, UNREADABLE_TEXT
from ..simloop import SimLoop
from .config import LLM_CHATGPT, LLM_CUSTOM_OPENAI, Config

DEFAULT_MODEL = "gpt-4o"
DEFAULT_ROLE = "You are an AI robot named Stack-chan. Please speak in Japanese."
_WITH_MEMORY = (
    "When the user tells you about themselves (likes, hobbies and so on) or something "
    "worth remembering happens, use the update_memory tool to put a summary into the "
    "User Info of this prompt. Keep what the old User Info says as far as you can."
)
_WITHOUT_MEMORY = "Memory function disabled. Do not use update_memory tool."
_USER_INFO = "User Info: "
_MAX_HISTORY = 20
_NO_MODEL_TEXT = "モデル未設定"
_NO_MODEL_S = 1.5


class Robot:
    """The firmware's state, on the simulated body ``sim``. A reset of that restarts it."""

    def __init__(self, sim: SimLoop, backend: ChatBackend):
        self.sim = sim
        self.config = Config(sim.memory)
        self._backend = backend
        sim.on_reset.append(self._start)
        self._start()

    def _start(self) -> None:
        llm = self.config.llm
        # The other kinds are not part of this build.
        self.llm_ready = llm["type"] in (LLM_CHATGPT, LLM_CUSTOM_OPENAI)
        # It chooses its own server, but /config cannot save the model that this needs.
        self._no_model = llm["type"] == LLM_CUSTOM_OPENAI
        with_memory = llm["enableMemory"]
        self._system = [
            {"role": "system", "content": text}
            for text in (
                self.role,
                _WITH_MEMORY if with_memory else _WITHOUT_MEMORY,
                self.user_info if with_memory else _USER_INFO,
            )
        ]
        self._history: list[dict[str, str]] = []
        self.sim.head_fixed = True  # it looks around only while talking

    async def restart(self) -> None:
        self.sim.reset()
        await self.sim.broadcast_state()

    # -- memory ------------------------------------------------------------ #
    @property
    def role(self) -> str:
        return str(self.sim.memory["ex_role"]) or DEFAULT_ROLE

    def set_role(self, role: str) -> None:
        self.sim.memory.store(ex_role=role)

    @property
    def user_info(self) -> str:
        return _USER_INFO + str(self.sim.memory["ex_user_info"])

    def set_user_info(self, text: str) -> None:
        self.sim.memory.store(ex_user_info=text)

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
        """Answer ``text`` aloud."""
        with self.sim.occupy():
            self._remember("user", text)
            answer = await self._ask()
            self._remember("assistant", answer)
            await self.speech(answer)

    def _remember(self, role: str, text: str) -> None:
        self._history.append({"role": role, "content": text})
        del self._history[:-_MAX_HISTORY]

    async def _ask(self) -> str:
        """The answer of the LLM, or what the device says instead."""
        sim = self.sim
        sim.show_face("doubt", THINKING_TEXT)
        if self._no_model:
            await self._show_failure(_NO_MODEL_TEXT, _NO_MODEL_S)
            return ""
        try:
            payload = await self._post([*self._system, *self._history])
        finally:
            sim.show_face("neutral")
        if not payload:
            await self._show_failure(FAILURE_TEXT)
            return FAILURE_TEXT
        try:
            message = _message(arduino_json.loads(payload))
        except arduino_json.DeserializationError:
            message = {}
        content = message.get("content")
        if not isinstance(content, str):
            await self._show_failure(UNREADABLE_TEXT)
            return UNREADABLE_TEXT
        return content.replace("\n", " ")

    async def _show_failure(self, text: str, seconds: float = FAILURE_SECONDS) -> None:
        self.sim.show_face("sad", text)
        await asyncio.sleep(seconds)
        self.sim.show_face("neutral")

    async def _post(self, messages: list[dict[str, Any]]) -> str:
        """What the LLM server answers; empty if the request failed."""
        backend = self._backend
        if isinstance(backend, OpenAICompatChat):
            document = {"model": backend.model, "messages": messages}
            try:
                response = await backend.post(document)
            except httpx.HTTPError:
                return ""
            return response.content.decode(errors="replace") if response.is_success else ""
        try:
            answer = await backend(messages)
        except (json.JSONDecodeError, UnreadableReply):
            return "unreadable"
        except Exception:
            return ""
        return json.dumps({"choices": [{"message": {"content": answer or ""}}]})


def _message(document: Any) -> dict:
    """The first message in the answer of the LLM server; empty if there is none."""
    try:
        message = document["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        return {}
    return message if isinstance(message, dict) else {}
