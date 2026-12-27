"""Idle head motion modelled on the AI_StackChan2 and AI_StackChan_Ex firmware.

The device picks a random gaze every 0.5-2.4 s (m5stack-avatar) and its servo task
follows it: up to 15 deg of pan and 10 deg of tilt around the home pose, eased in
and out over a time given by a speed of 30 deg/s, with a 50 ms pause between
moves; AI_StackChan_Ex takes 1 s for each move and then pauses for 5 s. These are
firmware behaviour constants, not physical parameters.
"""

from __future__ import annotations

import math
import random
from typing import NamedTuple

from . import params

PAN_RANGE_DEG = 15
TILT_RANGE_DEG = 10
SPEED_DEG_S = 30.0  # average over a move; the longer axis sets the duration
PAUSE_S = 0.05
FIRST_GAZE_S = 1.0


class Timing(NamedTuple):
    move_s: float | None  # duration of a move; None if SPEED_DEG_S sets it
    pause_s: float


AI_STACKCHAN2 = Timing(None, PAUSE_S)
AI_STACKCHAN_EX = Timing(1.0, 5.0)


def _ease_in_out(x: float) -> float:
    """Quadratic ease-in/ease-out for ``x`` in 0..1."""
    return 2.0 * x * x if x <= 0.5 else 1.0 - 2.0 * (1.0 - x) ** 2


class IdleMotion:
    """Generates pan/tilt targets (rad) for the idle head."""

    def __init__(
        self,
        t: float,
        pan: float,
        tilt: float,
        rng: random.Random | None = None,
        limits: params.JointLimits = params.LIMITS,
        timing: Timing = AI_STACKCHAN2,
    ):
        self._timing = timing
        self._limits = limits
        self._rng = rng or random.Random()
        self.gaze = (0.0, 0.0)  # of the eyes, right and down on the screen, -1..1
        self._offset = (0, 0)  # whole degrees, truncated as on the device
        self._next_gaze = t + FIRST_GAZE_S
        self._start = self._goal = (pan, tilt)
        self._t0 = t - timing.pause_s  # the first move starts at once
        self._duration = 0.0

    def target(
        self, t: float, home: tuple[float, float], fixed: bool = False
    ) -> tuple[float, float]:
        """Target at time ``t`` (s), moving around the ``home`` pose (rad).

        If ``fixed``, the head goes to that pose after the present move and stays.
        """
        if t >= self._next_gaze:
            right, down = (self._rng.uniform(-1.0, 1.0) for _ in range(2))
            self.gaze = right, down
            # A larger angle of the device's servos turns the head to its right and down.
            self._offset = int(PAN_RANGE_DEG * right), -int(TILT_RANGE_DEG * down)
            self._next_gaze = t + 0.5 + 0.1 * self._rng.randrange(20)
        if t >= self._t0 + self._duration + self._timing.pause_s:
            self._begin_move(t, home, (0, 0) if fixed else self._offset)
        if t >= self._t0 + self._duration:
            return self._goal
        progress = _ease_in_out((t - self._t0) / self._duration)
        pan, tilt = (a + (b - a) * progress for a, b in zip(self._start, self._goal))
        return pan, tilt

    def _begin_move(
        self, t: float, home: tuple[float, float], offset: tuple[int, int]
    ) -> None:
        limits = self._limits
        pan = home[0] + math.radians(offset[0])
        tilt = home[1] + math.radians(offset[1])
        self._start = self._goal
        self._goal = (
            min(max(pan, limits.pan_min), limits.pan_max),
            min(max(tilt, limits.tilt_min), limits.tilt_max),
        )
        distance = max(abs(b - a) for a, b in zip(self._start, self._goal))
        self._t0 = t
        by_speed = math.degrees(distance) / SPEED_DEG_S
        self._duration = self._timing.move_s or by_speed
