"""An address that can't exist is a failed connection, not the end of a task."""

from __future__ import annotations

import asyncio

import pytest

from stackchan_sim.web import m5stack_pictures
from stackchan_sim.web.ai_stackchan_ex.mcp_client import McpClient
from stackchan_sim.web.listening import run_precisely
from stackchan_sim.web.m5stack_remote import RemoteClient
from stackchan_sim.web.simloop import SimLoop


async def _ignore(_message: dict) -> None:
    return None


@pytest.mark.parametrize("url", ["http://127.0.0.1:99999/x", "http://[::1/x", "http://xn--a/x"])
def test_pictures(url: str) -> None:
    async def main() -> None:
        sim = SimLoop(_ignore, profile="m5stack")

        async def snapshot(_quality: int) -> bytes:
            return b"x"

        sim.take_snapshot = snapshot
        sim.vision_service = (url, "")
        for attempt in (
            m5stack_pictures.take_photo(sim, "?"),
            m5stack_pictures.upload_snapshot(sim, url, 80),
            m5stack_pictures.preview_image(sim, url),
        ):
            with pytest.raises(m5stack_pictures.PictureError):
                await attempt

    run_precisely(main())


@pytest.mark.parametrize("url", ["http://127.0.0.1:99999", "http://[::1"])
def test_remote_control_goes_on_trying(url: str) -> None:
    async def main() -> None:
        sim = SimLoop(_ignore, profile="m5stack")
        running = asyncio.create_task(RemoteClient(sim, url).run())
        await asyncio.sleep(0.2)
        assert not running.done()
        assert not sim.traffic.entries[-1]["ok"]
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)

    run_precisely(main())


def test_mcp_server_of_the_ex_firmware() -> None:
    async def main() -> None:
        server = McpClient("x", "127.0.0.1", 99999, lambda: 0.0)
        await server.connect()
        assert not server.connected

    run_precisely(main())
