"""OpenAI-compatible chat provider.

A chat backend ``(messages) -> str | None`` that calls any OpenAI-compatible
``/v1/chat/completions`` endpoint. Configurable via environment variables so the
model can be swapped without code changes:

    STACKCHAN_LLM_BASE_URL   root URL; ``/v1/chat/completions`` is appended
    STACKCHAN_LLM_API_KEY    Bearer token
    STACKCHAN_LLM_MODEL      model name (default: ``gpt-4o-mini``;
                             ``gpt-4o`` for AI_StackChan_Ex)

Works with AnythingLLM's "Generic OpenAI" wrapper, OpenAI itself, or a local
M5 LLM Module gateway. When env vars are unset, :func:`chat_from_env` returns
None and callers fall back to echoing input.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from typing import Any

import httpx

from ..proxy import http_client
from .base import UnreadableReply

#: Memory in which AI_StackChan2 holds the parsed answer.
_DOCUMENT_BYTES = 2000
_SLOT_BYTES = 16  # of each value inside an object or array: ArduinoJson 6 on 32 bits


def _document_size(document: Any) -> int:
    """The memory that ArduinoJson 6 takes for ``document``; it stores equal strings once."""
    slots = 0
    strings = set()
    pending = [document]
    while pending:
        value = pending.pop()
        if isinstance(value, str):
            strings.add(value)
        elif isinstance(value, (dict, list)):
            slots += len(value)
            pending += value if isinstance(value, list) else [*value, *value.values()]
    # "surrogatepass": JSON can hold half a surrogate pair.
    text = sum(len(s.encode("utf-8", "surrogatepass")) + 1 for s in strings)
    return slots * _SLOT_BYTES + text


def _content(document: Any) -> str | None:
    """The answer's text; like the device, None instead of an error if there is none."""
    try:
        content = document["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None
    return content if isinstance(content, str) else None


class OpenAICompatChat:
    """Async client for an OpenAI-compatible ``/v1/chat/completions`` endpoint."""

    def __init__(self, base_url: str, api_key: str, model: str, *, timeout: float = 65.0):
        self._url = base_url.rstrip("/") + "/v1/chat/completions"
        self._api_key = api_key
        self.model = model
        self._timeout = timeout

    async def post(
        self, document: dict[str, Any] | None, api_key: str | None = None
    ) -> httpx.Response:
        """Send a whole request, ``null`` if None, whatever the answer.

        ``api_key`` replaces the configured key.
        """
        key = self._api_key if api_key is None else api_key
        headers = {"Authorization": f"Bearer {key}".rstrip().encode()}
        if document is None:  # httpx would send nothing
            body = {"content": b"null"}
            headers["Content-Type"] = b"application/json"
        else:
            body = {"json": document}
        async with http_client(self._url, self._timeout) as client:
            return await client.post(self._url, headers=headers, **body)

    async def __call__(
        self,
        messages: Sequence[dict[str, str | None]] | None,
        *,
        api_key: str | None = None,
    ) -> str | None:
        """Ask for the next message; without ``messages`` send the ``null`` of a new device."""
        document = None if messages is None else {"model": self.model, "messages": messages}
        resp = await self.post(document, api_key)
        # The device reads no other answers, not even other successful ones.
        if resp.status_code not in (200, 301) or not resp.content:
            raise httpx.HTTPStatusError(
                f"unusable answer (HTTP {resp.status_code})",
                request=resp.request,
                response=resp,
            )
        document = _first_value(resp.content.decode(errors="replace"))
        if _document_size(document) > _DOCUMENT_BYTES:
            raise UnreadableReply("the answer does not fit into the device's memory")
        return _content(document)


def _first_value(text: str) -> object:
    """Parse the JSON at the start of ``text``; the device ignores what follows."""
    return json.JSONDecoder().raw_decode(text.lstrip(" \t\r\n"))[0]


def chat_from_env(
    default_model: str = "gpt-4o-mini", *, needs_key: bool = True
) -> OpenAICompatChat | None:
    """Build an OpenAI-compatible chat backend from env, or None if unconfigured.

    Unless it ``needs_key``, the server's URL is enough.
    """
    base = os.environ.get("STACKCHAN_LLM_BASE_URL")
    key = os.environ.get("STACKCHAN_LLM_API_KEY", "")
    if not base or (needs_key and not key):
        return None
    model = os.environ.get("STACKCHAN_LLM_MODEL", default_model)
    return OpenAICompatChat(base, key, model)
