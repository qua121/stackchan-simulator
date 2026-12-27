"""Face of the official M5Stack StackChan (K151) firmware.

Independent implementation of the state behind the default face in
``m5stack/StackChan`` (0ba4c6b, ``firmware/main/stackchan/avatar`` and
``modifiers``): two eyes and a mouth, each with a position (-100..100), a rotation
(0.1 deg), a weight (0..100: how far the eyelid or the mouth is open) and a size
(-100..100). The browser only draws them (``web/static/js/face_renderer.js``).

The firmware also contains decorations for anger and sweat, but never shows them.
"""

from __future__ import annotations

import math
import random
from dataclasses import asdict, dataclass

# Emotion -> (eyelid weight, rotation of the left eye). The right eye is given the
# opposite rotation. As negative ones count as 0, only one of the eyes ever turns.
_EMOTIONS = {
    "neutral": (100, 0),
    "happy": (72, 1550),
    "angry": (70, 450),
    "sad": (70, -400),
    "doubt": (75, 0),
    "sleepy": (35, -50),
}

_BLINK_OPEN_S = 5.2  # plus up to 0.5 s
_BLINK_CLOSED_S = 0.2
_BLINK_WEIGHT = 25
_BREATH_CYCLE_S = 6.6
_BREATH_STEP_S = 0.6
_BREATH_AMPLITUDE = 16
_MOUTH_INTERVAL_S = 0.18
_HEART_INTERVAL_S = 0.5
_FIRST_IDLE_CHANGE_S = 0.5
_IDLE_INTERVAL_MS = (2000, 6000)
_DIZZY_INTERVAL_S = 0.3


_LIMITS = {"weight": (0, 100), "size": (-100, 100)}
_POSITION_LIMIT = 100


@dataclass
class Feature:
    x: int = 0
    y: int = 0
    rotation: int = 0
    weight: int = 0
    size: int = 0

    def set(self, **values: int) -> None:
        """Set some of the values, limited to their ranges.

        The firmware limits the position and the rotation too, but draws them as given.
        """
        for name, value in values.items():
            if name in _LIMITS:
                value = min(max(value, _LIMITS[name][0]), _LIMITS[name][1])
            setattr(self, name, value)

    def move_down(self, distance: int) -> None:
        """Move it from the limited position."""
        limit = _POSITION_LIMIT
        self.x, self.y = (min(max(value, -limit), limit) for value in (self.x, self.y))
        self.y += distance


@dataclass
class Mouth(Feature):
    """It turns about where its centre was when it was given the rotation.

    That is the centre of a mouth with the weight ``pivot`` and the same upper left corner.
    """

    pivot: int = 0

    def __post_init__(self) -> None:
        self._drawn = self.weight

    def set(self, **values: int) -> None:
        if "rotation" in values:
            self.pivot = self._drawn  # the device looks at its size on the screen
        super().set(**values)

    def draw(self) -> dict[str, int]:
        self._drawn = self.weight
        return asdict(self)


class Avatar:
    def __init__(self, rng: random.Random | None = None):
        self._rng = rng or random.Random()
        self.left_eye = Feature(weight=100)
        self.right_eye = Feature(weight=100)
        self.mouth = Mouth()
        self.dizzy = False  # spirals instead of eyes; no blinking
        self._dizzy_since: float | None = None
        self._affection_ends = 0.0
        self._affection_since: float | None = None
        self._affection_blush = True
        self.talkers = 0  # callers that currently want the mouth to move
        self._idle_since: float | None = None  # None while not idle
        self._breath = 0  # how far it has moved the face
        self._next_blink: float | None = None  # when the eyelids move; None while not idle
        # Weights of the eyes to go back to; None while they are open.
        self._open_weights: tuple[int, int] | None = None
        self._next_mouth: float | None = None  # None while silent
        self._mouth_is_open = False
        self._next_idle_change: float | None = None  # None while not idle

    def set_emotion(self, name: str) -> None:
        weight, rotation = _EMOTIONS[name]
        self.left_eye.set(weight=weight, rotation=rotation)
        self.right_eye.set(weight=weight, rotation=-rotation)
        if self._open_weights is not None:
            self._open_weights = (weight, weight)

    def freeze(self) -> None:
        """Stop breathing, blinking and talking, and stay as this left the face."""
        self._idle_since = self._next_mouth = None
        self._breath = 0
        self._next_blink = self._open_weights = None
        self.talkers = 0

    def show_affection(self, seconds: float, *, blush: bool = True) -> None:
        """Show a heart, and blushing cheeks, for a while from the next frame."""
        self._affection_blush = blush
        self._affection_ends = seconds
        self._affection_since = None

    def _decorations(self, t: float) -> dict[str, int | bool | None]:
        if self._affection_since is None:
            self._affection_since = t
            self._affection_ends += t
        affection = t < self._affection_ends
        heart = None
        if affection:
            swings = int((t - self._affection_since) / _HEART_INTERVAL_S)
            heart = 200 if swings % 2 else 150
        dizzy = None
        if not self.dizzy:
            self._dizzy_since = None
        else:
            if self._dizzy_since is None:
                self._dizzy_since = t
            turns = int((t - self._dizzy_since) / _DIZZY_INTERVAL_S)
            dizzy = -(300 * turns % 3600)
        return {"heart": heart, "blush": affection and self._affection_blush or self.dizzy, "dizzy": dizzy}

    def frame(
        self, t: float, speaking: bool, idle: bool = True, attentive: bool = False
    ) -> dict[str, dict[str, int | bool | None]]:
        """The features and decorations to draw at time ``t`` (s).

        ``idle`` adds blinking, breathing and, in silence, small random changes, the
        latter only if not ``attentive``.
        """
        features = self._features(t, speaking, idle, attentive)
        return {**features, "decorations": self._decorations(t)}

    def _features(
        self, t: float, speaking: bool, idle: bool, attentive: bool
    ) -> dict[str, dict]:
        speaking = speaking or self.talkers > 0
        self._move_mouth(t, speaking)
        self._change_idle_face(t, idle and not speaking and not attentive)
        if idle:
            if self._idle_since is None:
                self._idle_since = t
            breath_t = (t - self._idle_since) // _BREATH_STEP_S * _BREATH_STEP_S
            self._breathe(
                int(_BREATH_AMPLITUDE * math.sin(2 * math.pi * breath_t / _BREATH_CYCLE_S))
            )
            self._blink(t)
        elif self._idle_since is not None:
            self._idle_since = self._next_blink = None
            self._breathe(0)
            self._open_eyes()
        return {
            "left_eye": asdict(self.left_eye),
            "right_eye": asdict(self.right_eye),
            "mouth": self.mouth.draw(),
        }

    def _breathe(self, offset: int) -> None:
        """Move the face by the change only: what else has moved it meanwhile counts."""
        if offset != self._breath:
            for feature in (self.left_eye, self.right_eye, self.mouth):
                feature.move_down(offset - self._breath)
            self._breath = offset

    def _change_idle_face(self, t: float, idle: bool) -> None:
        """Now and then look aside or twist the mouth a little, or undo it."""
        if not idle:
            self._next_idle_change = None
            return
        if self._next_idle_change is None:
            self._next_idle_change = t + _FIRST_IDLE_CHANGE_S
        if self.dizzy or t < self._next_idle_change:
            return
        randint = self._rng.randint
        self._next_idle_change = t + randint(*_IDLE_INTERVAL_MS) / 1000
        action = randint(0, 100)
        if action < 70:
            x, y = randint(-20, 20), randint(-15, 15)
            self.left_eye.set(x=x, y=y)
            self.right_eye.set(x=x, y=y)
            self.mouth.set(x=0, y=randint(0, 10))
        elif action < 80:
            self.mouth.set(rotation=randint(-30, 30))
        else:
            self.left_eye.set(x=0, y=0, size=0)
            self.right_eye.set(x=0, y=0, size=0)
            self.mouth.set(x=0, y=0, rotation=0, weight=0)

    def _blink(self, t: float) -> None:
        if self._next_blink is None:
            self._next_blink = t + _BLINK_OPEN_S
        if self.dizzy or t < self._next_blink:  # when dizzy it is late, not left out
            return
        if self._open_weights is None:
            self._next_blink = t + _BLINK_CLOSED_S
            self._open_weights = (self.left_eye.weight, self.right_eye.weight)
            self.left_eye.weight = self.right_eye.weight = _BLINK_WEIGHT
        else:
            self._next_blink = t + _BLINK_OPEN_S + self._rng.uniform(0.0, 0.5)
            self._open_eyes()

    def _open_eyes(self) -> None:
        if self._open_weights is not None:
            self.left_eye.weight, self.right_eye.weight = self._open_weights
            self._open_weights = None

    def _move_mouth(self, t: float, speaking: bool) -> None:
        if not speaking:
            if self._next_mouth is not None:
                self._next_mouth = None
                self.mouth.weight = 0
        elif self._next_mouth is None:
            self._next_mouth = t + _MOUTH_INTERVAL_S
            self._mouth_is_open = False
        elif t >= self._next_mouth:
            self._next_mouth = t + _MOUTH_INTERVAL_S
            self._mouth_is_open = not self._mouth_is_open
            low, high = (40, 80) if self._mouth_is_open else (0, 20)
            self.mouth.weight = self._rng.randint(low, high)
