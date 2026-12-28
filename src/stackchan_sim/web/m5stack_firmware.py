"""The firmware upgrade and the restart of the official M5Stack StackChan.

Follows ``78/xiaozhi-esp32`` v2.5.2 (``application.cc`` ``UpgradeFirmware``, ``ota.cc``):
the file is downloaded and checked, and the device restarts. Nothing is installed: the simulator stays the same after the restart.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
import operator
import time

from . import contract
from .proxy import http_client
from .simloop import SimLoop

_log = logging.getLogger("uvicorn.error")

UPGRADING_TEXT = "System is upgrading..."
VERSION_TEXT = "New version "
_MANUAL = "(Manual upgrade)"
SUCCESS_TEXT = "Upgrade successful, rebooting..."
FAILED_TEXT = "Upgrade failed"

_NOTICE_S = 3.0
_BEFORE_DOWNLOAD_S = 1.0
_BEFORE_RESTART_S = 1.0
_AFTER_FAILURE_S = 3.0
_BEFORE_REBOOT_S = 1.0  # after the request of an app
_RESTART_S = 1.0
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
    """The file at ``url``, or None on errors.

    The progress of each second is a job for the main task. As that one is busy here, it
    only shows if the upgrade fails, and then replaces the error.
    """

    def report() -> None:
        text = f"{len(data) * 100 // total}% {recent // 1024}KB/s"

        async def show() -> None:
            sim.speech_text = text

        sim.main_task.schedule(show)

    data = bytearray()
    shown = time.perf_counter()
    recent = 0
    try:
        async with (
            http_client(url, _TIMEOUT_S) as http,
            http.stream("GET", url) as response,
        ):
            total = int(response.headers.get("content-length", 0))
            if response.status_code != 200 or not 0 < total <= _FLASH_BYTES:
                return None
            async for chunk in response.aiter_raw():
                data += chunk
                recent += len(chunk)
                if time.perf_counter() - shown >= _PROGRESS_PERIOD_S:
                    report()
                    shown, recent = time.perf_counter(), 0
    except Exception:  # an odd address fails in many ways; none may stop the device
        _log.warning("ファームウェアを受け取れませんでした", exc_info=True)
        return None
    report()
    return bytes(data)


async def upgrade(sim: SimLoop, url: str, version: str = "") -> None:
    """Download the firmware and restart, or show for a while that it failed."""
    sim.upgrading = True
    sim.hang_up()  # noticed only when this is over
    sim.wake_up()
    sim.show_status()
    sim.show_face("neutral")
    sim.alert(UPGRADING_TEXT, contract.SOUND_UPGRADE)
    await asyncio.sleep(_NOTICE_S)
    sim.speech_text = VERSION_TEXT + (version or _MANUAL)
    await asyncio.sleep(_BEFORE_DOWNLOAD_S)
    image = await _download(sim, url)
    if image is None or not await asyncio.to_thread(is_firmware, image):
        _log.warning("ファームウェアを更新できませんでした: %s", url)
        sim.show_status()
        sim.show_face("neutral")
        sim.alert(FAILED_TEXT, contract.SOUND_ERROR)
        await asyncio.sleep(_AFTER_FAILURE_S)
        return
    sim.speech_text = SUCCESS_TEXT
    await asyncio.sleep(_BEFORE_RESTART_S)
    await restart(sim)


def upgrade_firmware(sim: SimLoop, url: str) -> bool:
    """Start the upgrade; like on the device, the result only shows on the screen."""
    sim.main_task.schedule(functools.partial(upgrade, sim, url))
    return True


async def restart(sim: SimLoop) -> None:
    """Restart the device; to be called in its main task."""
    sim.hang_up()
    await asyncio.sleep(_RESTART_S)
    sim.reset()
    await sim.stop_audio()
    await sim.broadcast_state()


def reboot(sim: SimLoop) -> bool:
    """Restart the device a moment later."""

    async def later() -> None:
        await asyncio.sleep(_BEFORE_REBOOT_S)
        await restart(sim)

    sim.main_task.schedule(later)
    return True
