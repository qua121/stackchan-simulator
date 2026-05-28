"""Tests for the swappable AI component layer (web/ai/)."""

from __future__ import annotations

from stackchan_sim.web import ai, llm
from stackchan_sim.web.ai.llm_openai import OpenAICompatChat, chat_from_env


def test_chat_from_env_none_when_unconfigured(monkeypatch) -> None:
    monkeypatch.delenv("STACKCHAN_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("STACKCHAN_LLM_API_KEY", raising=False)
    assert chat_from_env() is None


def test_chat_from_env_builds_provider(monkeypatch) -> None:
    monkeypatch.setenv("STACKCHAN_LLM_BASE_URL", "http://host:3001")
    monkeypatch.setenv("STACKCHAN_LLM_API_KEY", "k")
    monkeypatch.setenv("STACKCHAN_LLM_MODEL", "m")
    backend = chat_from_env()
    assert isinstance(backend, OpenAICompatChat)
    # base_url gets the chat-completions path appended.
    assert backend._url == "http://host:3001/v1/chat/completions"


def test_openai_compat_chat_strips_trailing_slash() -> None:
    c = OpenAICompatChat("http://host/", "k", "m")
    assert c._url == "http://host/v1/chat/completions"


def test_from_env_returns_components(monkeypatch) -> None:
    monkeypatch.delenv("STACKCHAN_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("STACKCHAN_LLM_API_KEY", raising=False)
    comps = ai.from_env()
    assert comps.chat is None  # unconfigured -> no LLM
    assert comps.tts is None and comps.stt is None


def test_llm_facade_reexports() -> None:
    # Backwards-compatible facade still exposes the same names.
    assert llm.ChatBackend is ai.ChatBackend
    assert llm.from_env is chat_from_env
