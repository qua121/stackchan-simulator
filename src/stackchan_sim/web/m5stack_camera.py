"""A picture in place of what the camera of the official M5Stack StackChan sees.

It is a file of the user or else a test picture. It has the size and the JPEG quality of the pictures that the device sends
(``m5stack/StackChan`` 0ba4c6b, ``hal_ws_avatar.cpp``). Colour bars, the head's angles
and a moving mark show that a test picture is new and the right way up.
"""

from __future__ import annotations

import io
import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

_log = logging.getLogger("uvicorn.error")

SIZE = (320, 240)
_STREAM_QUALITY = 20
_BARS = ("#c0c0c0", "#c0c000", "#00c0c0", "#00c000", "#c000c0", "#c00000", "#0000c0")
_MARK_PX_PER_S = 40
_MAX_PIXELS = 4_000_000  # a limit of this simulator, not of the device
_MAX_SCENE_PIXELS = 25_000_000  # likewise, for a file of the user


def can_show(jpeg: bytes) -> bool:
    """Whether the device can decode the picture, which has to be a baseline JPEG."""
    try:
        with Image.open(io.BytesIO(jpeg), formats=["JPEG"]) as picture:
            if picture.info.get("progressive"):
                return False
            if picture.width * picture.height > _MAX_PIXELS:
                return False
            picture.load()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return False
    return True


class Camera:
    """Shows the picture in the file ``path``, also when it changes, or a test picture."""

    def __init__(self, path: Path | None = None) -> None:
        """Raises ``OSError`` or ``ValueError`` if there is no such picture."""
        self._path = path
        self._scene: Image.Image | None = None
        self._version: tuple[int, int] | None = None  # of the file read last
        self._broken = False
        if path is not None:
            self._version = _version(path)
            self._scene = _read_scene(path)

    def take(
        self, t: float, yaw: float, pitch: float, quality: int = _STREAM_QUALITY
    ) -> bytes:
        """The JPEG at time ``t`` (s), with the head at these angles (degrees)."""
        if self._path is None:
            return draw_picture(t, yaw, pitch, quality)
        self._look_again(self._path)
        return _jpeg(self._scene, quality)

    def _look_again(self, path: Path) -> None:
        try:
            version = _version(path)
            if version != self._version:
                self._scene = _read_scene(path)
                self._version = version
            self._broken = False
        except (OSError, ValueError) as exc:  # half written, perhaps: keep the last one
            if not self._broken:
                _log.warning("カメラの画像を読めないため、前の画像を使います: %s", exc)
            self._broken = True


def _version(path: Path) -> tuple[int, int]:
    status = path.stat()
    return status.st_mtime_ns, status.st_size


def _read_scene(path: Path) -> Image.Image:
    """The middle of the picture, in the size of the camera."""
    if not path.is_file():
        raise ValueError(f"ファイルではありません: {path}")
    try:
        with Image.open(path) as picture:
            picture.draft("RGB", (640, 640))  # a large JPEG is read faster
            if picture.width * picture.height > _MAX_SCENE_PIXELS:
                raise ValueError("画像が大きすぎます")
            if picture.mode.startswith(("I", "F")):
                raise ValueError("1色が8ビットより細かい白黒の画像は使えません")
            upright = ImageOps.exif_transpose(picture).convert("RGBA")
    except Exception as exc:  # Pillow raises many kinds for a broken file
        raise ValueError(f"{path}: {exc}") from exc
    scene = Image.new("RGBA", upright.size, "white")
    scene.alpha_composite(upright)
    return ImageOps.fit(scene.convert("RGB"), SIZE)


def draw_picture(
    t: float, yaw: float, pitch: float, quality: int = _STREAM_QUALITY
) -> bytes:
    """The JPEG at time ``t`` (s), with the head at these angles (degrees)."""
    width, height = SIZE
    picture = Image.new("RGB", SIZE, "#202020")
    draw = ImageDraw.Draw(picture)
    for i, color in enumerate(_BARS):
        left, right = (width * n // len(_BARS) for n in (i, i + 1))
        draw.rectangle((left, 0, right - 1, height * 2 // 3), fill=color)
    text = f"SIMULATOR  {t:.1f} s\nyaw {yaw:.0f}  pitch {pitch:.0f}"
    draw.text((10, 172), text, fill="white", font_size=20)
    x = t * _MARK_PX_PER_S % width
    draw.ellipse((x - 5, 225, x + 5, 235), fill="white")
    return _jpeg(picture, quality)


def _jpeg(picture: Image.Image, quality: int) -> bytes:
    data = io.BytesIO()
    picture.save(data, "JPEG", quality=quality)
    return data.getvalue()
