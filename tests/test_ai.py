"""Tests for the swappable AI component layer (web/ai/)."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from virtual_time import run

from stackchan_sim.web import ai, llm
from stackchan_sim.web.ai import llm_openai
from stackchan_sim.web.ai.base import UnreadableReply
from stackchan_sim.web.ai.llm_openai import OpenAICompatChat, chat_from_env

pytestmark = pytest.mark.usefixtures("dead_proxy")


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


_CLIENT = httpx.AsyncClient


def _answer(content: object) -> str:
    return json.dumps({"choices": [{"message": {"content": content}}]})


def _ask(monkeypatch: pytest.MonkeyPatch, status: int, body: str) -> str | None:
    """What the provider makes of this answer of the LLM server."""
    transport = httpx.MockTransport(lambda _: httpx.Response(status, text=body))
    monkeypatch.setattr(
        llm_openai.httpx, "AsyncClient", lambda **_: _CLIENT(transport=transport)
    )
    return run(OpenAICompatChat("http://host", "k", "m")([]))


def test_answers_are_read_like_the_device_does(monkeypatch) -> None:
    assert _ask(monkeypatch, 200, _answer("はい")) == "はい"
    for body in (_answer(None), _answer(3), '{"error": {}}', "[]", '{"choices": []}'):
        assert _ask(monkeypatch, 200, body) is None
    for status, body in ((201, _answer("はい")), (500, "{}"), (200, "")):
        with pytest.raises(httpx.HTTPStatusError):
            _ask(monkeypatch, status, body)
    with pytest.raises(json.JSONDecodeError):
        _ask(monkeypatch, 200, "<html>")


def test_long_answers_do_not_fit_into_the_device(monkeypatch) -> None:
    # 4 values of 16 bytes; "choices", "message" and "content" with their ends.
    space = 2000 - 4 * 16 - 3 * 8 - 1
    longest = "a" * space
    assert _ask(monkeypatch, 200, _answer(longest)) == longest
    with pytest.raises(UnreadableReply):
        _ask(monkeypatch, 200, _answer(longest + "a"))


@pytest.mark.parametrize("seconds, answers", [(64, True), (66, False)])
def test_the_device_waits_65_seconds_for_an_answer(seconds: float, answers: bool) -> None:
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        await asyncio.sleep(seconds)
        body = _answer("はい").encode()
        head = f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n"
        writer.write(head.encode() + body)
        writer.close()

    async def scenario() -> None:
        async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            chat = OpenAICompatChat(f"http://127.0.0.1:{port}", "k", "m")
            if answers:
                assert await chat([]) == "はい"
            else:
                with pytest.raises(httpx.ReadTimeout):
                    await chat([])
                await asyncio.sleep(2)  # until the server has ended too

    run(scenario())
