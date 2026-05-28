"""OpenAI-compatible chat provider.

A chat backend ``(text, role) -> str | None`` that calls any OpenAI-compatible
``/v1/chat/completions`` endpoint. Configurable via environment variables so the
model can be swapped without code changes:

    STACKCHAN_LLM_BASE_URL   root URL; ``/v1/chat/completions`` is appended
    STACKCHAN_LLM_API_KEY    Bearer token
    STACKCHAN_LLM_MODEL      model name (default: ``gpt-4o-mini``)

Works with AnythingLLM's "Generic OpenAI" wrapper, OpenAI itself, or a local
M5 LLM Module gateway. When env vars are unset, :func:`chat_from_env` returns
None and callers fall back to echoing input.
"""

from __future__ import annotations

import os

import httpx


class OpenAICompatChat:
    """Async client for an OpenAI-compatible ``/v1/chat/completions`` endpoint."""

    def __init__(self, base_url: str, api_key: str, model: str, *, timeout: float = 30.0):
        self._url = base_url.rstrip("/") + "/v1/chat/completions"
        self._api_key = api_key
        self._model = model
        self._timeout = timeout

    async def __call__(self, text: str, role: str) -> str | None:
        messages: list[dict[str, str]] = []
        if role:
            messages.append({"role": "system", "content": role})
        messages.append({"role": "user", "content": text})
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                self._url,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={"model": self._model, "messages": messages},
            )
            resp.raise_for_status()
            data = resp.json()
        return data["choices"][0]["message"]["content"]


def chat_from_env() -> OpenAICompatChat | None:
    """Build an OpenAI-compatible chat backend from env, or None if unconfigured."""
    base = os.environ.get("STACKCHAN_LLM_BASE_URL")
    key = os.environ.get("STACKCHAN_LLM_API_KEY")
    if not base or not key:
        return None
    model = os.environ.get("STACKCHAN_LLM_MODEL", "gpt-4o-mini")
    return OpenAICompatChat(base, key, model)
