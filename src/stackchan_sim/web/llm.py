"""Facade over the AI component layer (see :mod:`stackchan_sim.web.ai`).

Kept so existing imports (``web.llm.from_env`` / ``web.llm.ChatBackend``) keep
working; the implementation now lives in ``web/ai/``.
"""

from __future__ import annotations

from .ai.base import ChatBackend
from .ai.llm_openai import OpenAICompatChat, chat_from_env as from_env

__all__ = ["ChatBackend", "OpenAICompatChat", "from_env"]
