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
    segment = app_magic.to_bytes(4, "little") + bytes(range(1, 201))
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
    without_checksum = image[: image.rindex(bytes(range(1, 201))) + 200]
    assert not is_firmware(without_checksum)
    more_segments = bytearray(image)
    more_segments[1] = 9
    assert not is_firmware(bytes(more_segments))


def test_what_only_the_hash_would_notice() -> None:
    image = bytearray(_image()[:-32])
    image[23] = 0  # without one
    assert is_firmware(bytes(image))
    for position, value in ((0, 0xE8), (50, 0), (len(image) - 1, image[-1] ^ 1)):
        damaged = bytearray(image)
        damaged[position] = value
        assert not is_firmware(bytes(damaged))
    long = bytearray(image)
    long[28:32] = (len(image) - 32 + 1).to_bytes(4, "little")  # a byte beyond the end
    long[-1] = functools.reduce(operator.xor, long[32:], 0xEF)
    long += bytes(16)
    assert not is_firmware(bytes(long[: len(image)]))


class _Screen(SimLoop):
    """Remembers every text that it shows."""

    def __setattr__(self, name: str, value: object) -> None:
        super().__setattr__(name, value)
        if name == "speech_text":
            self.__dict__.setdefault("texts", []).append(value)


def _served(answer: bytes, *later: bytes, period_s: float = 0.7) -> list[str]:
    """The texts of an upgrade from a server that sends ``later`` every ``period_s``."""

    async def web(reader, writer) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(answer)
        for part in later:
            await asyncio.sleep(period_s)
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
    texts = _served(head + bytes(1024), bytes(1024), bytes(2048), bytes(6144), period_s=0.55)
    assert texts[-3:] == [m5stack_firmware.FAILED_TEXT, "40% 4KB/s", "100% 6KB/s"]


@pytest.mark.parametrize("size, fits", [(16 * 1024 * 1024, True), (16 * 1024 * 1024 + 1, False)])
def test_a_file_as_large_as_the_flash_is_read(size: int, fits: bool) -> None:
    texts = _served(f"HTTP/1.1 200 OK\r\nContent-Length: {size}\r\n\r\n".encode() + bytes(size))
    assert texts[-1].startswith("100% ") == fits


@pytest.mark.parametrize("body, times", [
    # 3 s for the notice, 1 s for the version, and 3 s after an error.
    (b"", [(0, "UPGRADING"), (3, "VERSION"), (4, "FAILED"), (7, "END")]),
    # A server that is silent for 15 s.
    (None, [(0, "UPGRADING"), (3, "VERSION"), (19, "FAILED"), (22, "END")]),
    # 1 s for the message, and 1 s for the restart.
    (_image(), [(0, "UPGRADING"), (3, "VERSION"), (4, "SUCCESS"), (6, "END")]),
], ids=["not a firmware", "silent", "success"])
def test_the_times_of_an_upgrade(body: bytes | None, times: list[tuple[int, str]]) -> None:
    names = {m5stack_firmware.VERSION_TEXT + "(Manual upgrade)": "VERSION"} | {
        getattr(m5stack_firmware, f"{name}_TEXT"): name for name in ("UPGRADING", "FAILED", "SUCCESS")
    }

    async def web(reader, writer) -> None:
        await reader.readuntil(b"\r\n\r\n")
        if body is None:
            await asyncio.sleep(16)
        else:
            writer.write(f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
        writer.close()

    async def main() -> None:
        sim, now = SimLoop(_noop, profile="m5stack"), asyncio.get_running_loop().time
        async with await asyncio.start_server(web, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            assert upgrade_firmware(sim, f"http://127.0.0.1:{port}/")
            start, seen = now(), []
            while len(seen) < len(times):
                await asyncio.sleep(0.02)
                name = names.get(sim.speech_text) if sim.main_task.busy else "END"
                if name and name not in [known for _, known in seen]:
                    seen.append((pytest.approx(now() - start, abs=0.15), name))
            assert times == seen

    run(main())


@pytest.mark.parametrize("head", [
    "404 Not Found\r\nContent-Length: 4",
    "200 OK",  # of unknown length
    "200 OK\r\nContent-Length: x",
    f"200 OK\r\nContent-Length: {16 * 1024 * 1024 + 1}",
    "200 OK\r\nContent-Length: 9999",  # ends early
])
def test_answers_that_are_no_file(head: str, server_log) -> None:
    texts = _served(f"HTTP/1.1 {head}\r\n\r\nfile".encode())
    assert "ファームウェアを更新できませんでした" in server_log.text
    assert texts[-1] == m5stack_firmware.FAILED_TEXT


def test_the_version_that_the_server_named() -> None:
    async def main() -> None:
        sim = _Screen(_noop, profile="m5stack")
        await m5stack_firmware.upgrade(sim, "http://127.0.0.1:1/", "1.2.3")
        assert m5stack_firmware.VERSION_TEXT + "1.2.3" in sim.texts

    run(main())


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
