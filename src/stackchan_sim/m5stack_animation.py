"""Animated values as in the official M5Stack StackChan (K151) firmware.

Written for this project from the behaviour of the firmware's UI toolkit
(``core/animation`` of ``smooth_ui_toolkit``) and of
``stackchan/addons/neon_light/neon_light.cpp``: the head's angles follow springs and the
colours of the LEDs fade evenly.

The device steps an animation by a fixed time in each update, but a new goal first makes
it catch up with the clock. As the time since the last goal is then counted twice, a
value that is still moving jumps ahead whenever its goal changes.
"""

from __future__ import annotations

import math

import numpy as np

TICK_S = 0.02  # the time that one update of the device moves an animation on

_REST = 0.1  # a spring has settled below this offset and speed
_FADE_S = 0.3

Rgb = tuple[int, int, int]


class Animation:
    """A value on its way from ``start`` to ``end``; it is at rest first."""

    def __init__(self, value: float):
        self.start = self.end = self.value = float(value)
        self.done = True
        self._elapsed = 0.0  # as the animation counts it
        self._last_clock = 0.0  # when it was last compared with the clock

    def advance(self, seconds: float) -> None:
        if not self.done:
            self._elapsed += seconds
            self._show(self._elapsed)

    def move(self, goal: float, now: float) -> None:
        """Go to ``goal`` from the present value; nothing changes if it does already."""
        if goal == self.end:
            return
        self._catch_up(now)
        self.start, self.end = self.value, float(goal)
        self.done = False
        self._elapsed = 0.0
        self._change_goal()

    def teleport(self, value: float, now: float) -> None:
        """Stay at ``value``, as if on the way from there to there."""
        self._catch_up(now)
        if self.done:
            self._elapsed = 0.0
        self.start = self.end = self.value = float(value)
        self.done = False

    def _catch_up(self, now: float) -> None:
        self.advance(max(now - self._last_clock, 0.0))
        self._last_clock = now

    def _change_goal(self) -> None:
        """Prepare for the new ``start`` and ``end``."""

    def _show(self, t: float) -> None:
        """Set ``value`` and ``done`` for the time ``t`` after the start."""
        raise NotImplementedError


class Fade(Animation):
    """A part of a colour."""

    duration = _FADE_S

    def _show(self, t: float) -> None:
        self.done = t >= self.duration
        progress = 1.0 if self.done else t / self.duration
        self.value = self.start + (self.end - self.start) * progress


class Spring(Animation):
    """A value drawn to its goal by a spring (unit mass).

    A new ``options`` (stiffness, damping) counts from the next change of the goal.
    """

    def __init__(self, value: float, options: tuple[float, float]):
        super().__init__(value)
        self.options = options
        self._velocity = 0.0
        self._prepare(0.0)

    def teleport(self, value: float, now: float) -> None:
        """Continue at ``value``, but with the speed that the last goal began with."""
        super().teleport(value, now)
        self._prepare(self._start_velocity)

    def _change_goal(self) -> None:
        self._prepare(self._velocity)

    def _prepare(self, velocity: float) -> None:
        self._start_velocity = velocity
        self._used_options = self.options

    def _show(self, t: float) -> None:
        offset, self._velocity = _spring_after(
            t, self.start - self.end, self._start_velocity, *self._used_options
        )
        self.value = self.end + offset
        self.done = abs(offset) <= _REST and abs(self._velocity) <= _REST


def _spring_after(
    t: float, y: float, v: float, stiffness: float, damping: float
) -> tuple[float, float]:
    """Offset and speed after the time ``t``, as the device computes them.

    That is the solution of ``y'' = -stiffness * y - damping * y'`` unless the spring is
    overdamped: then the device divides a part of it by the frequency once too often, so
    that the value sets off with a jump of its speed. Speeds never lead to such a spring,
    only an app's own stiffness and damping.
    """
    if stiffness == 0:  # nothing draws it; the device computes no number then
        return y, 0.0
    free = math.sqrt(stiffness)
    # In single precision, where a critically damped spring has exactly 1.
    ratio = float(np.float32(damping / (2.0 * free)))
    a = ratio * free
    r = free * math.sqrt(abs(ratio * ratio - 1.0))
    pull = v + a * y
    if ratio < 1:
        c, s, bend = math.cos(r * t), math.sin(r * t) / r, -r * r
    elif ratio == 1:
        c, s, bend = 1.0, t, 0.0
    else:
        angle = min(r * t, 300.0)  # against overflows
        c, s, bend = math.cosh(angle), math.sinh(angle) / r, r * r
        pull /= r
    decay = math.exp(-a * t)
    offset = decay * (y * c + pull * s)
    return offset, decay * (pull * c + bend * y * s) - a * offset


class NeonLight:
    """The LEDs of one side: red, green and blue fade independently."""

    def __init__(self) -> None:
        self._parts = [Fade(0) for _ in range(3)]
        self._settling = False  # whether the goal is still to be shown once more
        self._color: Rgb = (0, 0, 0)  # shown last

    def move(self, color: Rgb, now: float) -> None:
        for part, goal in zip(self._parts, color):
            part.move(goal, now)
        self._settling = True

    def set_duration(self, seconds: float, now: float) -> None:
        """Let changes take this long from now on; one under way ends where it is."""
        for part, value in zip(self._parts, self._color):
            part.duration = seconds
            part.teleport(value, now)

    def update(self) -> Rgb | None:
        """The colour that all LEDs of this side get now, or None to leave them alone."""
        if not all(part.done for part in self._parts):
            for part in self._parts:
                part.advance(TICK_S)
        elif self._settling:
            self._settling = False
        else:
            return None
        self._color = tuple(int(part.value) for part in self._parts)
        return self._color


class NeonLights:
    """Both sides and the colours of the single LEDs."""

    def __init__(self, count: int, now: float = 0.0):
        self.colors: list[Rgb] = [(0, 0, 0)] * count
        self._sides = NeonLight(), NeonLight()
        self._next_update = now

    def move(self, left: Rgb, right: Rgb, now: float) -> None:
        for side, color in enumerate((left, right)):
            self.move_side(side, color, now)

    def move_side(self, side: int, color: Rgb, now: float) -> None:
        """Fade one side, 0 for the left one."""
        self._sides[side].move(color, now)

    def set_duration(self, side: int, seconds: float, now: float) -> None:
        self._sides[side].set_duration(seconds, now)

    def set(self, index: int, color: Rgb) -> None:
        """Change one LED at once, until the next change of its side."""
        self.colors[index] = color

    def update(self, now: float, period_s: float) -> None:
        """Let the time pass until ``now``, with an update every ``period_s``."""
        half = len(self.colors) // 2
        while now >= self._next_update - 1e-9:
            self._next_update += period_s
            for i, side in enumerate(self._sides):
                if (color := side.update()) is not None:
                    self.colors[i * half : (i + 1) * half] = [color] * half
