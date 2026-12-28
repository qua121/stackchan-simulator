"""Addresses of servers: the computer's proxy, and ports that don't exist."""

from __future__ import annotations

import ipaddress
from typing import Literal
from urllib.parse import urlsplit

import httpx


def check_port(url: str) -> None:
    """Raise ValueError if the port of ``url`` can't exist.

    ``httpx`` only notices it while connecting, and then raises an error of another kind.
    """
    _ = urlsplit(url).port


def proxy_for(url: str) -> Literal[True] | None:
    """The ``proxy`` option of ``websockets`` for ``url``: None is a direct connection.

    A proxy can't reach this computer or its local network, which are where a developer's
    own server runs.
    """
    host = urlsplit(url).hostname or ""
    if host == "localhost" or host.endswith((".localhost", ".local")):
        return None
    try:
        return None if ipaddress.ip_address(host).is_private else True
    except ValueError:  # a name
        return True


def http_client(url: str, timeout_s: float) -> httpx.AsyncClient:
    """A client for requests to ``url``, with the same choice as :func:`proxy_for`."""
    try:
        is_direct = proxy_for(url) is None
    except ValueError:  # the request itself says what is wrong with the address
        is_direct = False
    kinds = ("http://", "https://") if is_direct else ()
    return httpx.AsyncClient(timeout=timeout_s, mounts=dict.fromkeys(kinds))
