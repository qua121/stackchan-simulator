"""Tests for the main task of the product's AI agent (web/m5stack_main.py)."""

from __future__ import annotations

import asyncio

from virtual_time import run

from stackchan_sim.web.m5stack_main import MainTask, current_task


def test_jobs_are_done_one_after_another_and_first_things_first() -> None:
    done = []

    def job(name: str, seconds: float = 0.0):
        async def work() -> None:
            await asyncio.sleep(seconds)
            done.append(name)

        return work

    async def scenario() -> None:
        main = MainTask()
        main.first = job("first")
        main.schedule(job("slow", 1.0))
        main.schedule(job("quick"))
        await asyncio.sleep(0.5)
        assert main.busy and done == ["first"]
        main.schedule(job("next"))
        await main.settle(5.0)
        assert done == ["first", "slow", "quick", "first", "next"]
        assert not main.busy
        await asyncio.sleep(1.0)
        assert len(done) == 5  # it sleeps
        main.wake()
        await main.settle(5.0)
        assert done[5:] == ["first"]
        main.restart()

    run(scenario())


def test_waiting_for_it_ends_in_time() -> None:
    async def scenario() -> None:
        main = MainTask()
        loop = asyncio.get_running_loop()
        await main.settle(5.0)
        start = loop.time()
        main.schedule(lambda: asyncio.sleep(9))
        await main.settle(0.0)  # it has not begun yet
        await main.settle(2.0)
        assert 2.0 <= loop.time() - start < 2.1
        main.restart()

    run(scenario())


def test_a_job_that_fails_does_not_stop_it(server_log) -> None:
    done = []

    async def fail() -> None:
        raise RuntimeError("x")

    async def work() -> None:
        done.append(1)

    async def scenario() -> None:
        main = MainTask()
        main.schedule(fail)
        main.schedule(work)
        await main.settle(1.0)
        main.restart()

    run(scenario())
    assert done == [1]
    assert server_log.text.count("本体の処理でエラーが起きました") == 1


def test_a_restart_forgets_the_jobs_and_ends_the_one_that_runs() -> None:
    done = []

    async def scenario() -> None:
        main = MainTask()
        main.restart()  # it has not even begun

        async def slow() -> None:
            await asyncio.sleep(1.0)
            done.append("slow")

        async def restarts() -> None:
            main.restart()
            await asyncio.sleep(0.1)
            done.append("finished")  # it is not interrupted

        async def other() -> None:
            done.append("other")

        main.schedule(slow)
        main.schedule(other)
        await asyncio.sleep(0.5)
        main.schedule(other)
        main.restart()
        assert not main.busy
        await asyncio.sleep(2.0)
        assert done == []

        main.schedule(restarts)
        main.schedule(other)
        await asyncio.sleep(1.0)
        assert done == ["finished"] and not main.busy
        main.schedule(other)
        await main.settle(1.0)
        assert done == ["finished", "other"]
        main.restart()

    run(scenario())


def test_a_restart_needs_no_event_loop() -> None:
    assert current_task() is None
    MainTask().restart()


def test_it_begins_again_after_a_job_was_cancelled() -> None:
    done = []

    async def cancelled() -> None:
        raise asyncio.CancelledError

    async def work() -> None:
        done.append(1)

    async def scenario() -> None:
        main = MainTask()
        main.schedule(cancelled)
        await asyncio.sleep(0.1)
        main.schedule(work)
        await asyncio.sleep(0.1)
        assert done == [1]
        main.restart()

    run(scenario())
