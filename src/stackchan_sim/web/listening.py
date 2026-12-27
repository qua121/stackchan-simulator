"""How the scripts and the emulator open their ports and run their servers."""

from __future__ import annotations

import asyncio
import contextlib
import socket
import sys
import time
from collections.abc import Coroutine, Iterator
from typing import Any, TypeVar

import uvicorn

_T = TypeVar("_T")


def listen(host: str, port: int) -> socket.socket:
    """Open the port before anything else, so that a taken port is reported in time."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        return socket.create_server((host, port), family=family)
    except OverflowError as exc:  # no such port
        raise OSError(str(exc)) from exc


def address(host: str, port: int) -> str:
    """``host:port`` for a client on this computer."""
    # Listening on every address is not an address to connect to.
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def run(app: Any, sock: socket.socket, **options: Any) -> None:
    """Serve ``app`` on ``sock`` until Ctrl+C."""
    server = uvicorn.Server(uvicorn.Config(app, **options))
    with contextlib.suppress(KeyboardInterrupt):
        if sys.platform == "win32":
            run_precisely(server.serve(sockets=[sock]))
        else:
            server.run(sockets=[sock])
    if not server.started:
        sys.exit("サーバーを始められませんでした")


def run_precisely(work: Coroutine[Any, Any, _T]) -> _T:
    """``asyncio.run``, with sleeps that are exact to about a millisecond.

    The robot does its work every 20 ms. On Windows, a sleep ends at a tick of 16 ms, and
    so does the clock of asyncio up to Python 3.12, unless told otherwise.
    """
    if sys.platform != "win32":
        return asyncio.run(work)
    with _fine_ticks():
        return asyncio.run(work, loop_factory=_precise_loop)


if sys.platform == "win32":
    import ctypes

    class _PreciseLoop(asyncio.ProactorEventLoop):
        def time(self) -> float:
            return time.perf_counter()

    def _precise_loop() -> asyncio.AbstractEventLoop:
        loop = _PreciseLoop()
        loop._clock_resolution = time.get_clock_info("perf_counter").resolution
        return loop

    @contextlib.contextmanager
    def _fine_ticks() -> Iterator[None]:
        """Ask Windows for ticks of 1 ms while the robot runs."""
        winmm = ctypes.WinDLL("winmm")
        granted = winmm.timeBeginPeriod(1) == 0
        try:
            yield
        finally:
            if granted:
                winmm.timeEndPeriod(1)
