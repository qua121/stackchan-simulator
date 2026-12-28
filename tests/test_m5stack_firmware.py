"""Tests for the product's firmware upgrade (web/m5stack_firmware.py)."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import operator

import pytest
from virtual_time import run

from stackchan_sim.web import m5stack_firmware
from stackchan_sim.web.m5stack_firmware import is_firmware, upgrade_firmware
from stackchan_sim.web.simloop import SimLoop

pytestmark = pytest.mark.usefixtures("dead_proxy")


def _image(chip: int = 9, app_magic: int = 0xABCD5432) -> bytes:
    segment = app_magic.to_bytes(4, "little") + bytes(range(200))
    header = bytes([0xE9, 1]) + bytes(10) + bytes([chip]) + bytes(10) + b"\x01"
    image = header + bytes(4) + len(segment).to_bytes(4, "little") + segment
    image += bytes(15 - len(image) % 16)
    image += bytes([functools.reduce(operator.xor, segment, 0xEF)])
    return image + hashlib.sha256(image).digest()


def test_only_intact_images_for_this_chip_are_accepted() -> None:
    image = _image()
    assert is_firmware(image)
    assert not is_firmware(_image(chip=0))
    assert not is_firmware(_image(app_magic=0))
    for end in (0, 10, 30, 100, len(image) - 40, len(image) - 1):
        assert not is_firmware(image[:end])
    for position in (0, 1, 50, len(image) - 33, len(image) - 1):
        damaged = bytearray(image)
        damaged[position] ^= 0xFF
        assert not is_firmware(bytes(damaged))


async def _noop(_message: dict) -> None:
    return None


def test_upgrade_shows_the_result_and_restarts(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("_NOTICE_S", "_BEFORE_DOWNLOAD_S", "_BEFORE_RESTART_S", "_RESTART_S"):
        monkeypatch.setattr(m5stack_firmware, name, 0.05)
    monkeypatch.setattr(m5stack_firmware, "_AFTER_FAILURE_S", 0.2)

    async def upgrade(sim: SimLoop, image: bytes) -> list[str]:
        async def web(reader, writer) -> None:
            await reader.readuntil(b"\r\n\r\n")
            head = f"HTTP/1.1 200 OK\r\nContent-Length: {len(image)}\r\n\r\n"
            writer.write(head.encode() + image)
            await writer.drain()
            writer.close()

        async with await asyncio.start_server(web, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            assert upgrade_firmware(sim, f"http://127.0.0.1:{port}/")
            texts = []
            async with asyncio.timeout(5):
                while not texts or sim.main_task.busy:
                    await asyncio.sleep(0.01)
                    if sim.speech_text not in texts[-1:]:
                        texts.append(sim.speech_text)
            await asyncio.sleep(0.01)
            return texts

    async def main() -> None:
        sim = SimLoop(_noop, profile="m5stack")
        for image, last in ((b"nothing", "100% 0KB/s"), (b"", "")):
            texts = await upgrade(sim, image)
            assert texts[2] == m5stack_firmware.FAILED_TEXT
            # The progress was waiting for the upgrade to end.
            assert sim.speech_text == (last or m5stack_firmware.FAILED_TEXT)
            assert sim.upgrading
        assert upgrade_firmware(sim, "nonsense")
        sim.reset()
        await asyncio.sleep(0.3)  # the reset has stopped it
        assert (sim.speech_text, sim.upgrading) == ("", False)
        sim._t = 100.0
        await upgrade(sim, _image())
        assert (sim.speech_text, sim.upgrading, sim.t) == ("", False, 0.0)

    run(main())


def test_images_without_a_hash_and_with_wrong_lengths() -> None:
    image = _image()
    unhashed = bytearray(image[:-32])
    unhashed[23] = 0
    assert is_firmware(bytes(unhashed))
    assert is_firmware(image + b"what follows")
    unhashed[23] = 1
    assert not is_firmware(bytes(unhashed))
    without_checksum = image[: image.rindex(bytes(range(200))) + 200]
    assert not is_firmware(without_checksum)
    more_segments = bytearray(image)
    more_segments[1] = 9
    assert not is_firmware(bytes(more_segments))


class _Screen(SimLoop):
    """Remembers every text that it shows."""

    def __setattr__(self, name: str, value: object) -> None:
        super().__setattr__(name, value)
        if name == "speech_text":
            self.__dict__.setdefault("texts", []).append(value)


def _served(answer: bytes, *later: bytes) -> list[str]:
    """The texts of an upgrade from a server that sends ``later`` every 0.7 s."""

    async def web(reader, writer) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(answer)
        for part in later:
            await asyncio.sleep(0.7)
            writer.write(part)
        await writer.drain()
        writer.close()

    async def main() -> list[str]:
        sim = _Screen(_noop, profile="m5stack")
        async with await asyncio.start_server(web, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            assert upgrade_firmware(sim, f"http://127.0.0.1:{port}/")
            await asyncio.sleep(12)
        assert not sim.main_task.busy
        return sim.texts

    return run(main())


def test_the_progress_of_each_second_shows_after_a_failure() -> None:
    head = b"HTTP/1.1 200 OK\r\nContent-Length: 10240\r\n\r\n"
    texts = _served(head + bytes(1024), bytes(1024), bytes(2048), bytes(6144))
    assert texts[-3:] == [m5stack_firmware.FAILED_TEXT, "40% 4KB/s", "100% 6KB/s"]


@pytest.mark.parametrize("head", [
    "404 Not Found\r\nContent-Length: 4",
    "200 OK",  # of unknown length
    "200 OK\r\nContent-Length: x",
    f"200 OK\r\nContent-Length: {16 * 1024 * 1024 + 1}",
    "200 OK\r\nContent-Length: 9999",  # ends early
])
def test_answers_that_are_no_file(head: str) -> None:
    texts = _served(f"HTTP/1.1 {head}\r\n\r\nfile".encode())
    assert texts[-1] == m5stack_firmware.FAILED_TEXT


def test_a_restart_by_an_app() -> None:
    async def main() -> None:
        sim = SimLoop(_noop, profile="m5stack")
        sim._t, sim.speech_text = 100.0, "text"
        assert m5stack_firmware.reboot(sim)
        await asyncio.sleep(1.9)
        assert (sim.t, sim.speech_text) == (100.0, "text")
        await asyncio.sleep(0.2)
        assert (sim.t, sim.speech_text) == (0.0, "")

    run(main())
