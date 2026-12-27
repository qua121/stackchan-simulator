"""The MCP tools of the official M5Stack StackChan that send and show pictures.

They follow ``78/xiaozhi-esp32`` v2.5.2 (``mcp_server.cc``, ``esp_video.cc``) with the
changes that ``m5stack/StackChan`` 0ba4c6b makes to it. The camera is replaced by a test
picture, and a dashboard page has to be open for a snapshot, because pages draw the face.
"""

from __future__ import annotations

import io
import math
import time
from collections.abc import AsyncIterator, Iterable

import httpx
from PIL import Image

from ..m5stack_motion import read_head
from . import contract
from .m5stack_camera import draw_picture
from .proxy import check_port
from .simloop import SimLoop

# In place of the addresses that a real device has.
MAC = "00:00:00:00:00:00"

_PHOTO_QUALITY = 80
_TIMEOUT_S = 15.0
_MAX_ANSWER_BYTES = 64 * 1024
_MAX_ANSWER_S = 30.0
_MAX_IMAGE_BYTES = 8 * 1024 * 1024  # the memory of the CoreS3 (PSRAM)
_HTTP_ERRORS = (httpx.HTTPError, httpx.InvalidURL, ValueError)
_CONNECT_ERRORS = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.UnsupportedProtocol,
    httpx.InvalidURL,
    ValueError,
)


class PictureError(Exception):
    """The device could not do it; the text is what it answers."""


def _file(boundary: str, name: str, jpeg: bytes) -> list[bytes]:
    """The last field of a form, in the chunks that the device sends."""
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{name}"\r\n'
        "Content-Type: image/jpeg\r\n\r\n"
    )
    return [head.encode(), jpeg, f"\r\n--{boundary}--\r\n".encode()]


async def _chunks(parts: Iterable[bytes]) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


async def _read(
    response: httpx.Response, limit: int, seconds: float = math.inf
) -> bytes | None:
    """The body, or None if it is longer than ``limit``.

    Raises TimeoutError if it goes on for more than ``seconds``.
    """
    ends = time.perf_counter() + seconds
    data = bytearray()
    async for chunk in response.aiter_bytes():
        data += chunk
        if len(data) > limit:
            return None
        if time.perf_counter() >= ends:
            raise TimeoutError
    return bytes(data)


async def take_photo(sim: SimLoop, question: str) -> str:
    """Show a photo, and return what the vision service says about it."""
    sim.play_sound(contract.SOUND_SHUTTER)
    yaw, pitch = (angle / 10 for angle in read_head(*sim.head_pose()))
    jpeg = draw_picture(sim.t, yaw, pitch, _PHOTO_QUALITY)
    await sim.show_preview(jpeg, "image/jpeg")
    url, token = sim.vision_service
    if not url:
        raise PictureError("Image explain URL or token is not set")
    boundary = "----ESP32_CAMERA_BOUNDARY"
    text = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="question"\r\n\r\n'
        f"{question}\r\n"
    )
    headers = {
        "Device-Id": MAC,
        "Client-Id": sim.memory.uuid,
        "Content-Type": f"multipart/form-data; boundary={boundary}",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = _chunks([text.encode(), *_file(boundary, "camera.jpg", jpeg)])
    try:
        check_port(url)
        async with (
            httpx.AsyncClient(timeout=_TIMEOUT_S) as http,
            http.stream("POST", url, headers=headers, content=body) as response,
        ):
            if response.status_code != 200:
                raise PictureError("Failed to upload photo")
            try:
                answer = await _read(response, _MAX_ANSWER_BYTES, _MAX_ANSWER_S)
            except TimeoutError as exc:
                raise PictureError("Image service response timed out") from exc
            except httpx.HTTPError:
                answer = None
    except _CONNECT_ERRORS as exc:
        raise PictureError("Failed to connect to explain URL") from exc
    except httpx.HTTPError as exc:
        raise PictureError("Failed to upload photo") from exc
    if answer is None:
        raise PictureError("Invalid or interrupted image service response")
    if not answer:
        raise PictureError("Empty image service response")
    return answer.decode("utf-8", "replace")


async def upload_snapshot(sim: SimLoop, url: str, quality: int) -> bool:
    """Send a picture of the screen to ``url``."""
    jpeg = await sim.take_snapshot(quality)
    if not jpeg:
        raise PictureError("Failed to snapshot screen")
    boundary = "----ESP32_SCREEN_SNAPSHOT_BOUNDARY"
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    body = _chunks(_file(boundary, "screenshot.jpg", jpeg))
    try:
        check_port(url)
        async with (
            httpx.AsyncClient(timeout=_TIMEOUT_S) as http,
            http.stream("POST", url, headers=headers, content=body) as response,
        ):
            status = response.status_code
    except _CONNECT_ERRORS as exc:
        raise PictureError(f"Failed to open URL: {url} ({exc})") from exc
    except httpx.HTTPError as exc:
        raise PictureError(f"Failed to upload screenshot: {exc}") from exc
    if status != 200:
        raise PictureError(f"Unexpected status code: {status}")
    return True


async def preview_image(sim: SimLoop, url: str) -> bool:
    """Show the picture at ``url`` for a while. The device only reads PNG."""
    try:
        check_port(url)
        async with (
            httpx.AsyncClient(timeout=_TIMEOUT_S) as http,
            http.stream("GET", url) as response,
        ):
            if response.status_code != 200:
                raise PictureError(f"Unexpected status code: {response.status_code}")
            try:
                data = await _read(response, _MAX_IMAGE_BYTES)
            except httpx.HTTPError as exc:
                raise PictureError(f"Failed to download image: {url}") from exc
    except _HTTP_ERRORS as exc:
        raise PictureError(f"Failed to open URL: {url} ({exc})") from exc
    if data is None:
        raise PictureError(f"Failed to allocate memory for image: {url}")
    try:
        with Image.open(io.BytesIO(data), formats=["PNG"]):
            pass  # only the header is checked, as on the device
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise PictureError(f"Downloaded image is invalid: {url}") from exc
    await sim.show_preview(data, "image/png")
    return True
