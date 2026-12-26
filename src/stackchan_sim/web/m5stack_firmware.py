"""The firmware upgrade tool of the official M5Stack StackChan.

Follows ``78/xiaozhi-esp32`` v2.5.2 (``application.cc`` ``UpgradeFirmware``, ``ota.cc``):
the file is downloaded and checked, the screen shows the progress, and the device
restarts. Nothing is installed: the simulator stays the same after the restart.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
import operator
import time

import httpx

from .simloop import SimLoop

_log = logging.getLogger("uvicorn.error")

UPGRADING_TEXT = "System is upgrading..."
VERSION_TEXT = "New version (Manual upgrade)"
SUCCESS_TEXT = "Upgrade successful, rebooting..."
FAILED_TEXT = "Upgrade failed"

_NOTICE_S = 3.0
_BEFORE_DOWNLOAD_S = 1.0
_BEFORE_RESTART_S = 1.0
_PROGRESS_PERIOD_S = 1.0
_TIMEOUT_S = 15.0
_FLASH_BYTES = 16 * 1024 * 1024  # of the CoreS3

# The image format of the ESP32-S3, see Espressif's esptool documentation.
_IMAGE_MAGIC = 0xE9
_CHIP_ID = 9
_HEADER_BYTES = 24
_SEGMENT_HEADER_BYTES = 8
_CHECKSUM_SEED = 0xEF
_APP_MAGIC = (0xABCD5432).to_bytes(4, "little")

_running: dict[SimLoop, asyncio.Task] = {}


def is_firmware(image: bytes) -> bool:
    """Whether ``image`` is an intact application for the ESP32-S3."""
    if len(image) < _HEADER_BYTES or image[0] != _IMAGE_MAGIC:
        return False
    if int.from_bytes(image[12:14], "little") != _CHIP_ID:
        return False
    if not image.startswith(_APP_MAGIC, _HEADER_BYTES + _SEGMENT_HEADER_BYTES):
        return False
    position, checksum = _HEADER_BYTES, _CHECKSUM_SEED
    for _ in range(image[1]):
        size = int.from_bytes(image[position + 4 : position + 8], "little")
        position += _SEGMENT_HEADER_BYTES
        if position + size > len(image):
            return False
        checksum ^= functools.reduce(operator.xor, image[position : position + size], 0)
        position += size
    position = position // 16 * 16 + 16  # padded; the checksum is the last byte
    if position > len(image) or image[position - 1] != checksum:
        return False
    if image[23] != 1:  # no hash
        return True
    digest = hashlib.sha256(image[:position]).digest()
    return image[position : position + len(digest)] == digest


async def _download(sim: SimLoop, url: str) -> bytes | None:
    """The file at ``url``, or None on errors; shows the progress every second."""
    data = bytearray()
    shown = time.monotonic()
    recent = 0
    try:
        async with (
            httpx.AsyncClient(timeout=_TIMEOUT_S) as http,
            http.stream("GET", url) as response,
        ):
            total = int(response.headers.get("content-length", 0))
            if response.status_code != 200 or not 0 < total <= _FLASH_BYTES:
                return None
            async for chunk in response.aiter_raw():
                data += chunk
                recent += len(chunk)
                if time.monotonic() - shown >= _PROGRESS_PERIOD_S:
                    sim.speech_text = _progress(len(data), total, recent)
                    shown, recent = time.monotonic(), 0
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return None
    sim.speech_text = _progress(len(data), total, recent)
    return bytes(data)


def _progress(done: int, total: int, recent: int) -> str:
    return f"{done * 100 // total}% {recent // 1024}KB/s"


async def _upgrade(sim: SimLoop, url: str) -> None:
    sim.upgrading = True
    await sim.hang_up()
    sim.wake_up()
    sim.idle_paused = True
    sim.show_face("neutral", UPGRADING_TEXT)
    await asyncio.sleep(_NOTICE_S)
    sim.speech_text = VERSION_TEXT
    await asyncio.sleep(_BEFORE_DOWNLOAD_S)
    image = await _download(sim, url)
    if image is None or not await asyncio.to_thread(is_firmware, image):
        _log.warning("ファームウェアを更新できませんでした: %s", url)
        sim.show_face("neutral", FAILED_TEXT)
        return
    sim.speech_text = SUCCESS_TEXT
    await asyncio.sleep(_BEFORE_RESTART_S)
    del _running[sim]  # so that the restart does not cancel this
    sim.reset()
    await sim.broadcast_state()


def upgrade_firmware(sim: SimLoop, url: str) -> bool:
    """Start the upgrade; like on the device, the result only shows on the screen."""
    if sim not in _running:
        task = _running[sim] = asyncio.create_task(_upgrade(sim, url))

        def forget(_task: asyncio.Task) -> None:
            if _running.get(sim) is task:
                del _running[sim]
            sim.on_reset.remove(cancel)

        def cancel() -> None:
            if _running.get(sim) is task:
                task.cancel()

        sim.on_reset.append(cancel)
        task.add_done_callback(forget)
    return True
