"""Swappable AI component layer for the virtual Stack-chan.

Groups the pluggable AI providers behind small, stable interfaces so models can
be swapped/operated easily:

- LLM (chat): server-side, OpenAI-compatible (:mod:`.llm_openai`).
- TTS / STT: provider protocols (:mod:`.base`). The default audio path is the
  browser (Web Speech API, wired in the frontend); server-side adapters
  (VOICEVOX, Whisper, ...) can be added later by implementing the protocols.

Use :func:`from_env` to build the configured set of components.
"""

from .base import (
    AIComponents,
    ChatBackend,
    STTProvider,
    TTSProvider,
    chat_or_echo,
    from_env,
)

__all__ = [
    "AIComponents",
    "ChatBackend",
    "STTProvider",
    "TTSProvider",
    "chat_or_echo",
    "from_env",
]
