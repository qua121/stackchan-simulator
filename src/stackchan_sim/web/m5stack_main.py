"""The main task of the official M5Stack StackChan's AI agent.

Follows ``Application::Run`` of ``78/xiaozhi-esp32`` v2.5.2 (``main/application.cc``):
one task carries out jobs in the order in which they were given, so that a long one,
such as connecting to a server or a photo, holds up everything after it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

_log = logging.getLogger("uvicorn.error")

Job = Callable[[], Awaitable[object]]


class MainTask:
    def __init__(self) -> None:
        #: Called before each batch of jobs and after :meth:`wake`.
        self.first: Job | None = None
        self.busy = False  # while a job runs
        self._jobs: list[Job] = []
        self._task: asyncio.Task | None = None
        self._wake: asyncio.Event | None = None
        self._run_number = 0

    def schedule(self, job: Job) -> None:
        """Carry out ``job`` after those given before."""
        self._jobs.append(job)
        self.wake()

    def wake(self) -> None:
        """Let the task look for something to do."""
        if self._task is None or self._task.done():
            self._wake = asyncio.Event()
            self._task = asyncio.create_task(self._run(self._run_number))
        self._wake.set()

    async def settle(self, timeout: float) -> None:
        """Wait until there is nothing to do, or until ``timeout``."""
        end = asyncio.get_running_loop().time() + timeout
        while self._has_work() and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(0.001)

    def _has_work(self) -> bool:
        woken = self._wake is not None and self._wake.is_set()
        return self.busy or bool(self._jobs) or woken

    def restart(self) -> None:
        """Forget all jobs. One that calls this itself is finished."""
        self._run_number += 1
        self._jobs = []
        self.busy = False
        task, self._task = self._task, None
        if task is not None and task is not current_task():
            task.cancel()

    async def _run(self, number: int) -> None:
        while number == self._run_number:
            self._wake.clear()
            batch, self._jobs = self._jobs, []
            for job in [self.first, *batch]:
                if job is None:
                    continue
                self.busy = True
                try:
                    await job()
                except Exception:  # a bad message must not stop the device
                    _log.exception("本体の処理でエラーが起きました")
                if number != self._run_number:
                    return
                self.busy = False
            if not self._jobs:
                await self._wake.wait()


def current_task() -> asyncio.Task | None:
    """The task that runs now; None outside an event loop."""
    try:
        return asyncio.current_task()
    except RuntimeError:  # no event loop
        return None
