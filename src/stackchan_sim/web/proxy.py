"""Whether a connection to a server goes through the computer's proxy."""

from __future__ import annotations

import ipaddress
from typing import Literal
from urllib.parse import urlsplit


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
