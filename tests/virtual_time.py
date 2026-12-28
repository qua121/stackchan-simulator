"""Run a test's coroutine on a clock that stands still while there is work to do.

Time goes on only when every task waits for it, and then jumps to the next moment at which
one of them goes on. So a busy computer cannot make a test miss a deadline, and nobody has
to wait. For tests whose connections all end in the coroutine itself: other threads and
programs live in real time.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import functools
import socket
import sys
import time
from collections.abc import Coroutine, Iterator
from typing import Any, TypeVar
from unittest import mock

_T = TypeVar("_T")

#: Real time that data on its way between two sockets of this computer may take.
_DELIVERY_S = 0.002
#: So often it waits that long after something was done with a socket. Later nothing can be
#: on its way, and the time jumps at once.
_DELIVERY_WAITS = 2
#: What is done with a socket that can make something arrive at another one.
_ACTS = (
    "accept", "close", "connect", "connect_ex", "recv", "recv_into", "send", "sendmsg", "shutdown",
)
#: Real time that a connection may take. Windows needs two seconds to find out that nobody
#: listens at a port.
_CONNECT_S = 10.0


class _Selector:
    """Lets the time jump instead of waiting for it."""

    def __init__(self, selector: Any, loop: _Loop) -> None:
        self._selector = selector
        self._loop = loop

    def __getattr__(self, name: str) -> Any:
        return getattr(self._selector, name)

    @property
    def _has_sockets(self) -> bool:
        """Whether something can arrive, besides at the socket that wakes the loop itself."""
        if sys.platform == "win32":
            return len(self._selector._cache) > 1  # what it waits for
        return len(self._selector.get_map()) > 1

    def select(self, timeout: float | None = None) -> Any:
        if timeout is None or self._loop.threads:
            # A thread wakes the loop when it has finished.
            return self._selector.select(timeout if timeout == 0 else None)
        if self._loop.connecting and timeout > 0:
            events = self._selector.select(_CONNECT_S)
        elif timeout > 0 and self._loop.waits_left > 0 and self._has_sockets:
            self._loop.waits_left -= 1
            events = self._selector.select(min(timeout, _DELIVERY_S))
        else:
            events = self._selector.select(0)
        if not events:
            self._loop.now += timeout
        return events


_BaseLoop = asyncio.ProactorEventLoop if sys.platform == "win32" else asyncio.SelectorEventLoop


class _Loop(_BaseLoop):
    def __init__(self) -> None:
        self.now = 1000.0
        self.threads = 0
        self.connecting = 0
        self.waits_left = _DELIVERY_WAITS
        super().__init__()
        self._selector = _Selector(self._selector, self)
        self._clock_resolution = 1e-9

    def time(self) -> float:
        return self.now

    async def sock_connect(self, sock: Any, address: Any) -> None:
        self.connecting += 1
        try:
            await super().sock_connect(sock, address)
        finally:
            self.connecting -= 1

    def run_in_executor(self, executor: Any, func: Any, *args: Any) -> asyncio.Future:
        self.threads += 1
        future = super().run_in_executor(executor, func, *args)
        future.add_done_callback(self._thread_ended)
        return future

    async def shutdown_default_executor(self, timeout: float | None = None) -> None:
        self.threads += 1  # it waits in one for the others
        try:
            await super().shutdown_default_executor(timeout)
        finally:
            self.threads -= 1

    def _thread_ended(self, _future: asyncio.Future) -> None:
        self.threads -= 1


@contextlib.contextmanager
def _short_waits() -> Iterator[None]:
    """Let Windows wait as briefly as asked; it takes up to 16 ms otherwise."""
    if sys.platform != "win32":
        yield
        return
    ctypes.windll.winmm.timeBeginPeriod(1)
    try:
        yield
    finally:
        ctypes.windll.winmm.timeEndPeriod(1)


@contextlib.contextmanager
def _watched_sockets(loop: _Loop) -> Iterator[None]:
    """Tell the loop when something is done with a socket."""

    def watched(act: Any) -> Any:
        @functools.wraps(act)
        def do(*args: Any, **options: Any) -> Any:
            loop.waits_left = _DELIVERY_WAITS
            return act(*args, **options)

        return do

    kinds = [socket.socket]
    if sys.platform == "win32":  # it does most of it in another way
        kinds.append(asyncio.IocpProactor)
    with contextlib.ExitStack() as patches:
        for kind in kinds:
            for name in _ACTS:
                if hasattr(kind, name):
                    act = watched(getattr(kind, name))
                    patches.enter_context(mock.patch.object(kind, name, act))
        yield


async def _limited(work: Coroutine[Any, Any, _T], limit_s: float) -> _T:
    limit = asyncio.timeout(limit_s)
    try:
        async with limit:
            return await work
    except TimeoutError as exc:
        if limit.expired():
            raise TimeoutError(f"not done after {limit_s:g} s of virtual time") from exc
        raise


def run(work: Coroutine[Any, Any, _T], limit_s: float = 300.0) -> _T:
    """``asyncio.run`` on such a clock, which ``time.perf_counter`` shows too.

    ``limit_s`` of its time ends what waits for something that never comes.
    """
    loop = _Loop()
    with _short_waits(), _watched_sockets(loop), mock.patch.object(time, "perf_counter", loop.time):
        return asyncio.run(_limited(work, limit_s), loop_factory=lambda: loop)
