"""AI component interfaces and configuration.

The chat component is a plain async callable ``(messages) -> str | None``, where
``messages`` is an OpenAI-style list of role/content dicts. An exception means the
request failed. TTS/STT are Protocols for future server-side adapters; the default
implementation runs in the browser, so these are ``None`` here unless a server
adapter is configured.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Awaitable, Callable, Protocol, runtime_checkable

# messages -> assistant_text, or None if the answer holds no text: nothing is said then.
ChatBackend = Callable[["list[dict[str, str]]"], Awaitable["str | None"]]


class UnreadableReply(Exception):
    """The device could not read the answer of the LLM server."""


@runtime_checkable
class TTSProvider(Protocol):
    """Text-to-speech. Returns audio bytes, or None to defer to the browser."""

    async def synthesize(self, text: str, voice: int | None) -> bytes | None: ...


@runtime_checkable
class STTProvider(Protocol):
    """Speech-to-text. Returns a transcript, or None to defer to the browser."""

    async def transcribe(self, audio: bytes) -> str | None: ...


@dataclass
class AIComponents:
    """The set of swappable AI components used by the web layer."""

    chat: ChatBackend | None = None
    tts: TTSProvider | None = None
    stt: STTProvider | None = None


def from_env() -> AIComponents:
    """Build the configured components from the environment.

    Currently wires the OpenAI-compatible chat provider when configured; TTS/STT
    default to the browser (None here). Extend this to register server-side
    TTS/STT adapters without touching call sites.
    """
    from .llm_openai import chat_from_env

    return AIComponents(chat=chat_from_env(), tts=None, stt=None)
