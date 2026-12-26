"""Conversation flow shared by ``/chat`` and the dashboard microphone.

Follows the observable behaviour of the AI_StackChan2 firmware: a thinking face
while waiting for the LLM, a short error face when it fails, and a bounded
history that is sent with every request and cleared by ``/role_set``.
"""

from __future__ import annotations

import asyncio
import json

from . import contract
from .ai.base import ChatBackend
from .simloop import SimLoop

MAX_TURNS = 5
THINKING_TEXT = "考え中…"
FAILURE_TEXT = "わかりません"
UNREADABLE_TEXT = "エラーです"  # the reply of the LLM server is not JSON
FAILURE_SECONDS = 1.0


def request_messages(sim: SimLoop) -> list[dict[str, str]]:
    """The device's chat ``messages``: role header, then the history."""
    messages = [{"role": "user", "content": ""}]
    if sim.role:
        messages.append({"role": "system", "content": sim.role})
    return messages + sim.chat_history


async def converse(sim: SimLoop, backend: ChatBackend | None, text: str) -> str:
    """Answer ``text``, start speaking the answer and return it.

    Without a backend the input is echoed (a simulator stub, not device
    behaviour). A failing backend gives one of the device's fixed failure replies.
    """
    with sim.occupy():
        sim.chat_history.append({"role": "user", "content": text})
        if len(sim.chat_history) > MAX_TURNS * 2:
            del sim.chat_history[:2]
        history = sim.chat_history  # replaced, not mutated, when the role changes
        sim.chat_messages = request_messages(sim)

        reply: str | None = None
        if backend is not None:
            sim.show_face("doubt", THINKING_TEXT)
            try:
                # The leading empty user message is a device quirk; skip it here.
                reply = await backend(sim.chat_messages[1:])
            except Exception as exc:
                unreadable = isinstance(exc, json.JSONDecodeError)
                reply = UNREADABLE_TEXT if unreadable else FAILURE_TEXT
                sim.show_face("sad", reply)
                await asyncio.sleep(FAILURE_SECONDS)
            finally:
                sim.show_face(contract.EXPRESSION_BY_INDEX[contract.EXPRESSION_NEUTRAL])
        if not reply:
            reply = text
        reply = reply.replace("\n", " ")
        history.append({"role": "assistant", "content": reply})
        sim.speak(reply)
        return reply
