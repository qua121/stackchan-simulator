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

    def _show(self, t: float) -> None:
        self.done = t >= _FADE_S
        progress = 1.0 if self.done else t / _FADE_S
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
        self._catch_up(now)
        if self.done:
            self._elapsed = 0.0
        self.start = self.end = self.value = float(value)
        self.done = False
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
    """Solution of ``y'' = -stiffness * y - damping * y'`` after the time ``t``."""
    a = damping / 2.0
    disc = a * a - stiffness
    r = math.sqrt(abs(disc))
    if r * t < 1e-6:  # critically damped
        c, s = 1.0, t
    elif disc > 0:
        angle = min(r * t, 300.0)  # as the device does, against overflows
        c, s = math.cosh(angle), math.sinh(angle) / r
    else:
        c, s = math.cos(r * t), math.sin(r * t) / r
    decay = math.exp(-a * t)
    return (
        decay * ((c + a * s) * y + s * v),
        decay * (-stiffness * s * y + (c - a * s) * v),
    )


class NeonLight:
    """The LEDs of one side: red, green and blue fade independently."""

    def __init__(self) -> None:
        self._parts = [Fade(0) for _ in range(3)]
        self._settling = False  # whether the goal is still to be shown once more

    def move(self, color: Rgb, now: float) -> None:
        for part, goal in zip(self._parts, color):
            part.move(goal, now)
        self._settling = True

    def update(self) -> Rgb | None:
        """The colour that all LEDs of this side get now, or None to leave them alone."""
        if not all(part.done for part in self._parts):
            for part in self._parts:
                part.advance(TICK_S)
        elif self._settling:
            self._settling = False
        else:
            return None
        return tuple(int(part.value) for part in self._parts)


class NeonLights:
    """Both sides and the colours of the single LEDs."""

    def __init__(self, count: int, now: float = 0.0):
        self.colors: list[Rgb] = [(0, 0, 0)] * count
        self._sides = NeonLight(), NeonLight()
        self._next_update = now

    def move(self, left: Rgb, right: Rgb, now: float) -> None:
        for side, color in zip(self._sides, (left, right)):
            side.move(color, now)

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
