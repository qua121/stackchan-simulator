"""A test picture in place of what the camera of the official M5Stack StackChan sees.

It has the size and the JPEG quality of the pictures that the device sends
(``m5stack/StackChan`` 0ba4c6b, ``hal_ws_avatar.cpp``). Colour bars, the head's angles
and a moving mark show that a picture is new and the right way up.
"""

from __future__ import annotations

import io

from PIL import Image, ImageDraw

SIZE = (320, 240)
_STREAM_QUALITY = 20
_BARS = ("#c0c0c0", "#c0c000", "#00c0c0", "#00c000", "#c000c0", "#c00000", "#0000c0")
_MARK_PX_PER_S = 40
_MAX_PIXELS = 4_000_000  # a limit of this simulator, not of the device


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
    data = io.BytesIO()
    picture.save(data, "JPEG", quality=quality)
    return data.getvalue()
