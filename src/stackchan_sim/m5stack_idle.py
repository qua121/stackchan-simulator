"""Idle head motion of the official M5Stack StackChan (K151) firmware.

Written for this project from the behaviour of ``m5stack/StackChan`` (0ba4c6b,
``firmware/main/stackchan/modifiers/idle_motion.h``): while the AI agent waits, the
head looks somewhere else every 4-8 s. The numbers are firmware behaviour
constants, not physical parameters; angles are in 0.1 deg (see
:mod:`stackchan_sim.m5stack_motion`).

Not modelled: the setting that makes the device move more or less often, or never.
"""

from __future__ import annotations

import random

_FIRST_MOVE_S = 1.0
_INTERVAL_MS = (4000, 8000)
_RETRY_S = 0.5  # while the head still moves


class IdleHead:
    """Decides when and where the idle head moves; times are in seconds."""

    def __init__(
        self,
        t: float,
        yaw_limits: tuple[int, int],
        pitch_limits: tuple[int, int],
        rng: random.Random | None = None,
    ):
        self._yaw_limits = yaw_limits
        self._pitch_limits = pitch_limits
        self._rng = rng or random.Random()
        self.restart(t)

    def restart(self, t: float) -> None:
        """Begin to wait at time ``t``."""
        self._next = t + _FIRST_MOVE_S

    def next_move(
        self, t: float, angles: tuple[int, int], moving: bool
    ) -> tuple[int, int, int] | None:
        """(yaw, pitch, speed) of a move to start now from ``angles``, or None."""
        if t < self._next:
            return None
        if moving:
            self._next = t + _RETRY_S
            return None
        self._next = t + self._rng.randint(*_INTERVAL_MS) / 1000
        return self._pick(*angles)

    def _pick(self, yaw: int, pitch: int) -> tuple[int, int, int]:
        randint = self._rng.randint
        action = randint(0, 100)
        if action < 50:  # look around, within a part of the range
            return (
                _scale(self._rng.uniform(-0.4, 0.4), *self._yaw_limits),
                _scale(self._rng.uniform(-0.95, 0.2), *self._pitch_limits),
                randint(150, 300),
            )
        if action < 80:  # a small move from the present pose
            return (
                min(max(yaw + randint(-150, 150), -800), 800),
                min(max(pitch + randint(-80, 80), 0), 600),
                randint(100, 250),
            )
        if action < 90:  # a quick glance
            return randint(-500, 500), randint(100, 400), randint(250, 400)
        return 0, randint(50, 400), randint(100, 300)  # face forward


def _scale(value: float, low: int, high: int) -> int:
    """Map -1..1 to ``low``..``high``."""
    return int(low + (value + 1) / 2 * (high - low))
