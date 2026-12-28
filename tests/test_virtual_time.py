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
    assert run(scenario(), limit_s=2000) == pytest.approx(1000, abs=1e-6)
    assert time.perf_counter() - real < 5  # the true clock is back


def test_without_connections_nothing_is_waited_for() -> None:
    async def scenario() -> None:
        for _ in range(10_000):
            await asyncio.sleep(0.01)

    real = time.perf_counter()
    run(scenario())
    assert time.perf_counter() - real < 8  # else more than 10 s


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


def test_a_connection_that_is_silent_is_not_waited_for() -> None:
    async def scenario() -> None:
        async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            while data := await reader.read(9):
                writer.write(data)
            writer.close()

        async with await asyncio.start_server(answer, "127.0.0.1", 0) as server:
            address = server.sockets[0].getsockname()
            reader, writer = await asyncio.open_connection(*address)
            for _ in range(3):
                for _ in range(3000):
                    await asyncio.sleep(0.01)
                start = time.perf_counter()
                writer.write(b"x")  # it still arrives before the time goes on
                assert await reader.read(9) == b"x"
                assert time.perf_counter() == start
            writer.close()
            assert await reader.read() == b"" and time.perf_counter() == start

    real = time.perf_counter()
    run(scenario())
    assert time.perf_counter() - real < 8  # else more than 18 s


def test_work_in_a_thread_is_waited_for(recwarn) -> None:
    pause = time.sleep

    async def scenario() -> None:
        async with asyncio.timeout(0.01):
            assert await asyncio.to_thread(lambda: pause(0.05) or "done") == "done"

    run(scenario())
    assert [str(warning.message) for warning in recwarn] == []  # also at the end


def test_errors_and_time_limits_get_through() -> None:
    async def scenario() -> None:
        async with asyncio.timeout(60):
            await asyncio.Event().wait()

    with pytest.raises(TimeoutError):
        run(scenario())


def test_a_refused_connection_is_faster_than_a_deadline() -> None:
    """Windows takes two real seconds for it."""

    async def main() -> None:
        server = await asyncio.start_server(lambda reader, writer: None, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        server.close()
        await server.wait_closed()

        async def busy() -> None:
            while True:
                await asyncio.sleep(0.01)

        task = asyncio.create_task(busy())
        with pytest.raises(ConnectionRefusedError):
            await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 0.5)
        task.cancel()

    run(main())


def test_what_never_comes_is_not_awaited_forever() -> None:
    """A broken program makes a test fail, and does not keep the computer busy."""

    async def main() -> None:
        while True:
            await asyncio.sleep(0.1)

    with pytest.raises(TimeoutError, match="virtual"):
        run(main())
