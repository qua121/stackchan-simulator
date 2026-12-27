"""Open the port before anything else, so that a taken port is reported in time."""

from __future__ import annotations

import socket
from typing import Any

import uvicorn


def listen(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    return socket.create_server((host, port), family=family)


def address(host: str, port: int) -> str:
    """``host:port`` for a client on this computer."""
    # Listening on every address is not an address to connect to.
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def run(app: Any, sock: socket.socket, **options: Any) -> None:
    """Serve ``app`` on ``sock`` until Ctrl+C."""
    try:
        uvicorn.Server(uvicorn.Config(app, **options)).run(sockets=[sock])
    except KeyboardInterrupt:
        pass
