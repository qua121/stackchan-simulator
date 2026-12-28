"""JSON commands for the face, head and LEDs of the official M5Stack StackChan (K151).

The product's apps take the same JSON from a remote control server and over Bluetooth.
Written for this project from the behaviour of ``m5stack/StackChan`` (0ba4c6b,
``firmware/main/stackchan/json`` and the apps' ``check_auto_angle_sync_mode``).
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from typing import Any

from ..m5stack_avatar import Feature
from ..m5stack_motion import DEFAULT_DAMPING, DEFAULT_STIFFNESS, spring_for_speed
from . import arduino_json
from .simloop import SimLoop

_ANGLE_SYNC_S = 2.0  # commands closer together than this keep the head's momentum
_HEX_NUMBER = re.compile(r"[ \t\n\v\f\r]*([+-]?)(?:0[xX](?=[0-9a-fA-F]))?([0-9a-fA-F]*)")
_NESTING_LIMIT = 10  # of ArduinoJson unless told otherwise
_MAX_SPRING = 10_000.0  # only guards against overflow; far above any useful value
_MAX_FADE_S = 1e6  # likewise


def ints(values: Any, *names: str) -> dict[str, int]:
    """The entries of ``values`` that are integers; others are ignored."""
    if not isinstance(values, dict):
        return {}
    return {
        name: values[name]
        for name in names
        if type(values.get(name)) is int and -(2**31) <= values[name] < 2**31
    }


def _number(value: Any) -> float | None:
    if type(value) not in (int, float) or not math.isfinite(value):
        return None
    return value


def _spring_value(values: dict, name: str, default: float) -> float:
    value = _number(values.get(name))
    return default if value is None else float(min(max(value, 0.0), _MAX_SPRING))


def parse_color(value: Any) -> tuple[int, int, int]:
    """``"#RRGGBB"`` -> rgb; off unless the length and the ``#`` are right.

    As with C's ``strtoul``, the digits before the first other character count.
    """
    if not isinstance(value, str) or not value.startswith("#"):
        return (0, 0, 0)
    if len(value.encode(errors="replace")) != 7:
        return (0, 0, 0)
    sign, digits = _HEX_NUMBER.match(value, 1).groups()
    number = int(digits or "0", 16) * (-1 if sign == "-" else 1)
    return (number >> 16) & 0xFF, (number >> 8) & 0xFF, number & 0xFF


def read_json(payload: bytes) -> Any:
    """The first JSON value, read like the device does; what follows it is ignored."""
    text = payload.decode(errors="replace")
    return arduino_json.loads(text, nesting_limit=_NESTING_LIMIT)


class Control:
    """Carries out commands on ``sim``; ``changed`` is called when its mode changes."""

    def __init__(self, sim: SimLoop, changed: Callable[[], object]):
        self._sim = sim
        self._changed = changed
        self._last_motion = -math.inf
        #: Whether a movement starts at the measured angle, without momentum.
        self.sync_angle = True

    def features(self, content: Any) -> list[tuple[Feature, Any]]:
        if not isinstance(content, dict):
            return []
        avatar = self._sim.avatar
        return [
            (avatar.left_eye, content.get("leftEye")),
            (avatar.right_eye, content.get("rightEye")),
            (avatar.mouth, content.get("mouth")),
        ]

    def move_face(self, content: Any) -> None:
        for feature, values in self.features(content):
            position = ints(values, "x", "y")
            if len(position) == 2:
                feature.set(**position)
            feature.set(**ints(values, "rotation", "weight", "size"))

    def motion_arrived(self) -> None:
        """Note the time of a command for the head, even if it can't be read."""
        now = time.perf_counter()
        self.sync_angle = now - self._last_motion > _ANGLE_SYNC_S
        self._last_motion = now

    def move_head(self, content: Any) -> None:
        if not isinstance(content, dict):
            return
        for axis, name in (("yaw", "yawServo"), ("pitch", "pitchServo")):
            servo = ints(content.get(name), "rotate", "angle", "speed")
            if "rotate" in servo:
                if axis == "yaw":  # the other servo can't
                    self._rotate(servo["rotate"])
                continue
            if "angle" not in servo:
                continue
            spring = content[name].get("spring")
            if "speed" in servo:
                stiffness, damping = spring_for_speed(servo["speed"])
            else:
                spring = spring if isinstance(spring, dict) else {}
                stiffness = _spring_value(spring, "stiffness", DEFAULT_STIFFNESS)
                damping = _spring_value(spring, "damping", DEFAULT_DAMPING)
            self.turn(**{axis: servo["angle"]}, spring=(stiffness, damping))

    def turn(
        self,
        yaw: int | None = None,
        pitch: int | None = None,
        *,
        spring: tuple[float, float],
    ) -> None:
        mode = self._sim.mode
        self._sim.move_head(yaw, pitch, spring, sync=self.sync_angle)
        if self._sim.mode != mode:
            self._changed()

    def _rotate(self, velocity: int) -> None:
        mode = self._sim.mode
        self._sim.rotate_head(velocity)
        if self._sim.mode != mode:
            self._changed()

    def light(self, content: Any) -> None:
        """Fade the LEDs of each side to a colour, maybe in another time than before."""
        if not isinstance(content, dict):
            return
        for side, name in enumerate(("left", "right")):
            duration = _number(content.get(f"{name}RgbDuration"))
            if duration is not None:
                limited = min(max(float(duration), 0.0), _MAX_FADE_S)
                self._sim.set_led_fade(side, limited)
            color = content.get(f"{name}RgbColor")
            if isinstance(color, str):
                self._sim.fade_leds(side, parse_color(color))
