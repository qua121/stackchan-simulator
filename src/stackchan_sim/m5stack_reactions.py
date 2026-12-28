"""Reactions of the official M5Stack StackChan (K151) to touch and shaking.

Written for this project from the behaviour of ``m5stack/StackChan`` (0ba4c6b,
``firmware/main/hal/hal_head_touch.cpp`` and ``stackchan/modifiers``): stroking the
three touch zones on the head makes it happy, and shaking the body makes it dizzy.
The device reacts like this on its AI agent screen only.

Not modelled: the accelerometer. The firmware reports a shake after three strong
jolts; here the caller reports the shake itself.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from typing import Protocol

from .m5stack_avatar import Avatar

ZONES = 3
MAX_INTENSITY = 3

_SAMPLE_S = 0.05
_SWIPE_DISTANCE = 40  # of the 200 between the outer zones
_PET_RESTORE_S = 3.0  # after letting go
_SHAKE_S = 4.0
_MOUTH_INTERVAL_S = 0.6


class Body(Protocol):
    """What the reactions act on."""

    avatar: Avatar
    expression: int

    def set_expression(self, index: int) -> None: ...

    @property
    def head_is_moving(self) -> bool: ...

    def head_angles(self) -> tuple[int, int]:
        """Measured (yaw, pitch) in 0.1 deg."""

    def react_with_head(self, yaw: int, pitch: int, speed: int) -> None: ...


class TouchGesture:
    """Recognises a swipe from the zones' intensities, once per touch."""

    def __init__(self) -> None:
        self._start: int | None = None  # None while not touched
        self._swiped = False

    def update(self, intensity: Sequence[int]) -> str | None:
        """Take a sample; return ``"swipe"``, ``"release"`` or None."""
        total = sum(intensity)
        if total == 0:
            released = self._start is not None
            self._start, self._swiped = None, False
            return "release" if released else None
        position = int(100 * (intensity[2] - intensity[0]) / total)
        if self._start is None:
            self._start = position
        elif not self._swiped and abs(position - self._start) > _SWIPE_DISTANCE:
            self._swiped = True
            return "swipe"
        return None


class Reactions:
    """Both reactions; times are in seconds of simulation time."""

    def __init__(self, body: Body, happy: int, rng: random.Random | None = None):
        self._body = body
        self._happy = happy
        self._rng = rng or random.Random()
        self.intensity: tuple[int, ...] = (0,) * ZONES
        self._gesture = TouchGesture()
        self._next_sample = 0.0
        self._before: tuple[int, int, int] | None = None  # expression, yaw, pitch
        self._pet_ends: float | None = None
        self._shaken = False
        self._shake_ends: float | None = None
        self._next_mouth = 0.0
        self._mouth_side = 25

    @property
    def active(self) -> bool:
        """Whether a reaction is going on."""
        return self._before is not None or self._shake_ends is not None

    @property
    def dizzy(self) -> bool:
        return self._shake_ends is not None

    def touch(self, intensity: Sequence[int]) -> None:
        """Set how strongly (0-3) each touch zone is touched from now on."""
        values = tuple(intensity)
        if len(values) != ZONES or not all(
            type(v) is int and 0 <= v <= MAX_INTENSITY for v in values
        ):
            raise ValueError(f"invalid touch intensity: {intensity!r}")
        self.intensity = values

    def shake(self) -> None:
        self._shaken = True

    def forget_expression(self, neutral: int) -> None:
        """Go back to ``neutral``: the utterance that the stroke interrupted has ended."""
        if self._before is not None:
            self._before = (neutral, *self._before[1:])

    def stop(self) -> None:
        """End the reactions at once, without moving the head."""
        if self._before is not None:
            self._restore_expression(self._before[0])
        self._before = self._pet_ends = None
        self._shaken = False
        if self._shake_ends is not None:
            self._end_shake()

    def update(self, t: float) -> None:
        if t >= self._next_sample:
            self._next_sample = t + _SAMPLE_S
            gesture = self._gesture.update(self.intensity)
            if gesture == "swipe":
                self._pet(t)
            elif gesture == "release" and self._before is not None:
                self._pet_ends = t + _PET_RESTORE_S
        if self._pet_ends is not None and t >= self._pet_ends:
            self._end_pet()
        if self._shaken:
            self._shaken = False
            self._start_shake(t)
        if self._shake_ends is not None:
            self._continue_shake(t)

    # -- stroking the head --------------------------------------------------- #
    def _pet(self, t: float) -> None:
        body = self._body
        if self._before is None:
            self._before = (body.expression, *body.head_angles())
        self._pet_ends = None
        body.set_expression(self._happy)
        body.avatar.show_affection(self._rng.uniform(1.5, 2.5))
        if self._shake_ends is not None or body.head_is_moving:
            return
        randint = self._rng.randint
        _, yaw, pitch = self._before
        action = randint(0, 2)
        if action == 0:  # look up
            pitch += randint(150, 250)
            yaw += randint(-50, 50)
        elif action == 1:  # turn aside
            pitch -= randint(0, 50)
            yaw += self._rng.choice((150, -150))
        else:  # look up a lot
            pitch += randint(250, 400)
        yaw, pitch = min(max(yaw, -512), 512), min(max(pitch, 0), 540)
        body.react_with_head(yaw, pitch, randint(300, 500))

    def _end_pet(self) -> None:
        expression, yaw, pitch = self._before
        self._before = self._pet_ends = None
        self._body.set_expression(expression)  # even if it was changed meanwhile
        self._body.react_with_head(yaw, pitch, 200)

    def _restore_expression(self, expression: int) -> None:
        # Something else, such as the end of an utterance, may have changed it.
        if self._body.expression == self._happy:
            self._body.set_expression(expression)

    # -- shaking the body ------------------------------------------------------ #
    def _start_shake(self, t: float) -> None:
        if self._shake_ends is None:
            self._body.avatar.dizzy = True
            self.face_forward()
            self._next_mouth = max(self._next_mouth, t)
        self._shake_ends = t + _SHAKE_S

    def face_forward(self) -> None:
        self._body.react_with_head(0, 0, 300)

    def _continue_shake(self, t: float) -> None:
        if t >= self._shake_ends:
            self._end_shake()
        elif t >= self._next_mouth:
            self._next_mouth = t + _MOUTH_INTERVAL_S
            self._mouth_side = -self._mouth_side
            self._body.avatar.mouth.set(rotation=self._mouth_side, weight=65)

    def _end_shake(self) -> None:
        self._shake_ends = None
        self._body.avatar.dizzy = False
        self._body.avatar.mouth.set(weight=0, rotation=0)
