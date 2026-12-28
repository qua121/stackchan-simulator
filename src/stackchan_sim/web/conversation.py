"""Conversation flow shared by ``/chat`` and the dashboard microphone.

Follows the observable behaviour of the AI_StackChan2 firmware: a thinking face
while waiting for the LLM, a short error face when it fails, and a bounded
history that is sent with every request and cleared by ``/role_set``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import traceback

import httpx

from . import contract
from .ai.base import ChatBackend, UnreadableReply
from .ai.llm_openai import OpenAICompatChat
from .simloop import SimLoop
from .traffic import CHANNEL_LLM, public_text, public_url

_log = logging.getLogger("uvicorn.error")

MAX_TURNS = 5
#: Memory in which the device builds the request (ArduinoJson 6 on 32 bits).
_DOCUMENT_BYTES = 10240
_HEADER_BYTES = 3 * 16 + 45  # "model", its value, "messages" and the keys of a message
_MESSAGE_BYTES = 3 * 16  # an element with two members; the names are not copied
#: What /role_get shows on a new device.
FIRST_MESSAGES = [{"role": "user", "content": ""}]
THINKING_TEXT = "考え中…"
FAILURE_TEXT = "わかりません"
UNREADABLE_TEXT = "エラーです"  # the reply of the LLM server is not JSON or too long
FAILURE_SECONDS = 1.0
BUSY_TEXT = "busy"  # while it still wants to say something


class NoRole(ValueError):
    """A new device has nothing to ask the LLM server until a role is set."""


class NotText(TypeError):
    """The developer's function gave something else; ``str()`` names its type."""


def request_messages(sim: SimLoop) -> list[dict[str, str | None]] | None:
    """The device's chat ``messages``: role header, then the history.

    A text that no longer fits into the device's memory is None. A new device has nothing
    to begin the request with until a role is set, not even an empty one: its request is
    then ``null``. That is None here, and only if ``sim.like_device``.
    """
    if sim.like_device and not sim.role_saved:
        return None
    messages = list(FIRST_MESSAGES)
    if sim.role:
        messages.append({"role": "system", "content": sim.role})
    messages += sim.chat_history
    free = _DOCUMENT_BYTES - _HEADER_BYTES
    stored = set()
    result = []
    for message in messages:
        free -= _MESSAGE_BYTES
        text = message["content"]
        size = 0 if text in stored else len(text.encode(errors="replace")) + 1
        fits = size <= free
        if fits:
            free -= size
            stored.add(text)
        result.append({**message, "content": text if fits else None})
    return result


def _remember(history: list[dict[str, str]], text: str) -> None:
    """The device takes every other text for its own, also after an unanswered one."""
    role = "assistant" if len(history) % 2 else "user"
    history.append({"role": role, "content": text})


def _reason(exc: Exception) -> str:
    """Why the LLM gave no answer. The text of other exceptions may hold an API key."""
    if isinstance(exc, httpx.HTTPError):
        request = getattr(exc, "_request", None)  # its property raises without one
        url = public_url(str(request.url)) if request else ""
        if isinstance(exc, httpx.HTTPStatusError):
            text = f"HTTP {exc.response.status_code} が返りました: {url}"
        else:
            text = f"要求を送れませんでした ({type(exc).__name__}): {url}"
        if "/v1/v1/" in url:
            text += " (STACKCHAN_LLM_BASE_URL の終わりの /v1 は要りません)"
        return text
    if isinstance(exc, httpx.InvalidURL):
        return "LLM サーバーの住所が正しくありません"
    if isinstance(exc, NotText):
        return f"chat_backend が文字列ではなく {exc} を返しました"
    if isinstance(exc, json.JSONDecodeError):
        return "応答が JSON ではありません"
    if isinstance(exc, UnreadableReply):
        return "応答が長すぎて、本体のメモリーに入りません"
    if isinstance(exc, NoRole):
        return "役割を一度も設定していません (/role_set を送ると答えます)"
    cause = exc.__cause__ if isinstance(exc, RuntimeError) else None
    name = type(cause if isinstance(cause, StopIteration) else exc).__name__
    return f"{name} が起きました"


def report_failure(sim: SimLoop, backend: ChatBackend | None, exc: Exception) -> None:
    """Tell the developer why the device says that it does not know."""
    details = ""
    # The error of a function that the developer wrote is shown with its place.
    own = backend is not None and not isinstance(backend, OpenAICompatChat)
    if own and not isinstance(exc, (NoRole, NotText, UnreadableReply)):
        details = "\n" + public_text("".join(traceback.format_exception(exc))).rstrip()
    tell_failure(sim, _reason(exc), details)


def tell_failure(sim: SimLoop, reason: str, details: str = "") -> None:
    """Put the ``reason`` into the terminal, there with ``details``, and into the traffic."""
    _log.warning("LLM から答えを得られませんでした: %s%s", reason, details)
    sim.traffic.add(CHANNEL_LLM, "エラー", response=reason, ok=False)


async def _ask(sim: SimLoop, backend: ChatBackend) -> str | None:
    messages = sim.chat_messages
    if isinstance(backend, OpenAICompatChat):
        key = sim.api_keys.get("openai") if sim.like_device else None
        return await backend(messages, api_key=key)
    if messages is None:
        raise NoRole("no LLM server answers a request without messages")
    return await backend(list(messages))


async def converse(sim: SimLoop, backend: ChatBackend | None, text: str) -> str:
    """Answer ``text``, start speaking the answer and return it.

    Without a backend the input is echoed (a simulator stub, not device
    behaviour). A failing backend gives one of the device's fixed failure replies, and an
    earlier answer that could not be spoken "busy".
    """
    with sim.occupy():
        _remember(sim.chat_history, text)
        if len(sim.chat_history) > MAX_TURNS * 2:
            del sim.chat_history[:2]
        history = sim.chat_history  # replaced, not mutated, when the role changes
        sim.chat_messages = request_messages(sim)
        if sim.speech_stuck:
            return BUSY_TEXT

        if backend is None and sim.chat_messages is not None:
            sim.show_face("neutral")  # as after thinking
            reply = text
        else:
            sim.show_face("doubt", THINKING_TEXT)
            try:
                reply = await _ask(sim, backend) or ""
            except Exception as exc:
                report_failure(sim, backend, exc)
                unreadable = isinstance(
                    exc, (json.JSONDecodeError, UnreadableReply)
                )
                reply = UNREADABLE_TEXT if unreadable else FAILURE_TEXT
                sim.show_face("sad", reply)
                await asyncio.sleep(FAILURE_SECONDS)
            finally:
                sim.show_face(contract.EXPRESSION_BY_INDEX[contract.EXPRESSION_NEUTRAL])
        # A lone surrogate cannot be sent as UTF-8.
        reply = reply.replace("\n", " ").encode(errors="replace").decode()
        _remember(history, reply)
        if reply:
            sim.speak(reply, waits=True)
        return reply
