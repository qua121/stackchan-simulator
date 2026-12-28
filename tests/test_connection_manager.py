"""One page that does not take its messages must not hold up the robot or other pages."""

from __future__ import annotations

import asyncio
import json
from virtual_time import run

from stackchan_sim.web import server
from stackchan_sim.web.server import ConnectionManager


class Page:
    """Stands in for a WebSocket; takes messages only while ``awake`` is set."""

    def __init__(self) -> None:
        self.awake = asyncio.Event()
        self.awake.set()
        self.received: list[dict] = []
        self.closed: int | None = None

    async def accept(self) -> None:
        pass

    async def send_text(self, text: str) -> None:
        await self.awake.wait()
        self.received.append(json.loads(text.encode()))

    async def close(self, code: int) -> None:
        self.closed = code


def test_a_page_that_sleeps() -> None:
    async def main() -> None:
        manager, asleep, other = ConnectionManager(), Page(), Page()
        await manager.connect(asleep)
        await manager.connect(other)
        asleep.awake.clear()
        async with asyncio.timeout(5):
            for number in range(server._MAX_WAITING + 10):
                await manager.broadcast({"n": number})
                await asyncio.sleep(0)
        await asyncio.sleep(0.01)
        assert [m["n"] for m in other.received] == list(range(server._MAX_WAITING + 10))
        assert asleep.closed is None
        asleep.awake.set()  # it finds the connection closed, and connects again
        await asyncio.sleep(0.01)
        assert asleep.closed == 1013  # "try again later"
        assert len(asleep.received) == 1
        assert other.closed is None

    run(main())


def test_a_page_may_be_ten_seconds_late() -> None:
    async def main() -> None:
        manager, page = ConnectionManager(), Page()
        await manager.connect(page)
        page.awake.clear()
        for number in range(600):  # at 60 a second
            await manager.broadcast({"n": number})
        await asyncio.sleep(0.01)
        page.awake.set()
        await asyncio.sleep(0.01)
        assert len(page.received) == 600 and page.closed is None

    run(main())


def test_text_that_can_not_be_sent_does_not_end_connections() -> None:
    async def main() -> None:
        manager, page = ConnectionManager(), Page()
        await manager.connect(page)
        await manager.broadcast({"text": "a\ud800"})
        manager.send(page, {"n": 1})
        await asyncio.sleep(0.01)
        assert page.received == [{"text": "a?"}, {"n": 1}]

    run(main())
