"""Tests for the clock that makes the other tests independent of the computer's speed."""

from __future__ import annotations

import asyncio
import time

import pytest
from virtual_time import run
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve


def test_sleeping_takes_no_time_but_is_exact() -> None:
    async def scenario() -> float:
        start = time.perf_counter()
        await asyncio.sleep(1000)
        return time.perf_counter() - start

    real = time.perf_counter()
    assert run(scenario()) == pytest.approx(1000, abs=1e-6)
    assert time.perf_counter() - real < 5  # the true clock is back


def test_a_message_arrives_before_the_time_goes_on() -> None:
    async def scenario() -> None:
        async def echo(ws) -> None:
            async for message in ws:
                await ws.send(message)

        async with serve(echo, "127.0.0.1", 0) as server:
            async with connect(f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}") as ws:
                start = time.perf_counter()
                for _ in range(20):
                    await ws.send("x")
                    assert await ws.recv() == "x"
                assert time.perf_counter() == start

    run(scenario())


def test_work_in_a_thread_is_waited_for() -> None:
    pause = time.sleep

    async def scenario() -> None:
        async with asyncio.timeout(0.01):
            assert await asyncio.to_thread(lambda: pause(0.05) or "done") == "done"

    run(scenario())


def test_errors_and_time_limits_get_through() -> None:
    async def scenario() -> None:
        async with asyncio.timeout(60):
            await asyncio.Event().wait()

    with pytest.raises(TimeoutError):
        run(scenario())
