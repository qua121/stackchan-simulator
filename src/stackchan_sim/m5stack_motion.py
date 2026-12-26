"""Head motion of the official M5Stack StackChan (K151) firmware.

Independent implementation of the behaviour in ``m5stack/StackChan``
(``firmware/main/stackchan/motion/servo.cpp`` and ``hal/hal_servo.cpp``):

* angles are integers in 0.1 deg; yaw is positive to the robot's *left* and pitch
  positive up. (The BSP's servo examples label +yaw "Turn Left"; the
  ``set_head_angles`` tool text says the opposite.)
* a move is a spring animation, updated at 50 Hz. ``speed`` (0-1000) selects a
  critically damped stiffness; without it a fixed default spring is used.
* the servo position has a resolution of 5/16 deg.

The angle limits are physical numbers and live in :mod:`stackchan_sim.params`.
Not modelled: torque release at rest, stall protection, continuous rotation.
"""

from __future__ import annotations

import math

from . import params

UPDATE_PERIOD_S = 0.02
#: While the AI screen is not on standby, the firmware waits 100 ms more before each
#: update (hal/hal.cpp:156), so that the head moves at a sixth of the speed.
BUSY_PERIOD_S = 0.12
DEFAULT_STIFFNESS = 170.0
DEFAULT_DAMPING = 26.0
DEFAULT_SPRING = (DEFAULT_STIFFNESS, DEFAULT_DAMPING)
MAX_SPEED = 1000
_MIN_STIFFNESS = 10.0
_MAX_STIFFNESS = 650.0
_REST = 0.1  # settled below this offset (0.1 deg) and speed (0.1 deg/s)
_STEPS_PER_UNIT = 0.32  # servo steps per 0.1 deg


def spring_for_speed(speed: int) -> tuple[float, float]:
    """(stiffness, damping) the firmware uses for ``speed`` (clamped to 0-1000)."""
    ratio = min(max(int(speed), 0), MAX_SPEED) / MAX_SPEED
    stiffness = _MIN_STIFFNESS + ratio**2 * (_MAX_STIFFNESS - _MIN_STIFFNESS)
    return stiffness, 2.0 * math.sqrt(stiffness)


def _spring_step(
    y: float, v: float, stiffness: float, damping: float, dt: float
) -> tuple[float, float]:
    """Exact step of ``y'' = -stiffness * y - damping * y'`` (unit mass)."""
    a = damping / 2.0
    disc = a * a - stiffness
    r = math.sqrt(abs(disc))
    if r * dt < 1e-6:  # critically damped
        c, s = 1.0, dt
    elif disc > 0:
        c, s = math.cosh(r * dt), math.sinh(r * dt) / r
    else:
        c, s = math.cos(r * dt), math.sin(r * dt) / r
    decay = math.exp(-a * dt)
    return (
        decay * ((c + a * s) * y + s * v),
        decay * (-stiffness * s * y + (c - a * s) * v),
    )


class AxisMotion:
    """One servo axis. All angles are in 0.1 deg."""

    def __init__(self, angle: float, minimum: int, maximum: int):
        self._min = minimum
        self._max = maximum
        self._value = float(angle)
        self._velocity = 0.0
        self._goal: float = self._value
        self._stiffness, self._damping = DEFAULT_SPRING
        self.command = self._quantize(angle)

    @staticmethod
    def _quantize(angle: float) -> float:
        return int(int(angle) * _STEPS_PER_UNIT) / _STEPS_PER_UNIT

    @property
    def limits(self) -> tuple[int, int]:
        return self._min, self._max

    @property
    def done(self) -> bool:
        return self._value == self._goal and self._velocity == 0.0

    def move(
        self,
        angle: int,
        current: float | None,
        spring: tuple[float, float] = DEFAULT_SPRING,
    ) -> None:
        """Start moving with a (stiffness, damping) spring.

        The move starts from standstill at the measured ``current`` angle, or with
        None goes on from the present state of the animation, keeping its velocity.
        """
        self._stiffness, self._damping = spring
        if current is not None:
            self._value = float(current)
            self._velocity = 0.0
        self._goal = float(min(max(int(angle), self._min), self._max))

    def update(self) -> None:
        """Advance the animation by one 50 Hz tick."""
        if self.done:
            return
        offset, self._velocity = _spring_step(
            self._value - self._goal,
            self._velocity,
            self._stiffness,
            self._damping,
            UPDATE_PERIOD_S,
        )
        self._value = self._goal + offset
        if abs(offset) <= _REST and abs(self._velocity) <= _REST:
            self._value, self._velocity = self._goal, 0.0
        self.command = self._quantize(self._value)


def to_device(pan: float, tilt: float) -> tuple[int, int]:
    """Simulator joint angles (rad) -> device (yaw, pitch) in 0.1 deg."""
    return round(-math.degrees(pan) * 10), round(math.degrees(tilt) * 10)


def from_device(yaw: float, pitch: float) -> tuple[float, float]:
    """Device (yaw, pitch) in 0.1 deg -> simulator joint angles (rad)."""
    return -math.radians(yaw / 10), math.radians(pitch / 10)


def read_head(pan: float, tilt: float) -> tuple[int, int]:
    """(yaw, pitch) in 0.1 deg as read back from the servos (5/16 deg steps)."""
    yaw, pitch = to_device(pan, tilt)
    return tuple(
        int(round(angle * _STEPS_PER_UNIT) / _STEPS_PER_UNIT) for angle in (yaw, pitch)
    )


class HeadMotion:
    """Yaw/pitch motion generator producing simulator pan/tilt targets."""

    def __init__(self, t: float, pan: float, tilt: float, limits: params.JointLimits):
        yaw, pitch = to_device(pan, tilt)
        yaw_a, pitch_min = to_device(limits.pan_max, limits.tilt_min)
        yaw_b, pitch_max = to_device(limits.pan_min, limits.tilt_max)
        self.yaw = AxisMotion(yaw, yaw_a, yaw_b)
        self.pitch = AxisMotion(pitch, pitch_min, pitch_max)
        self._next_update = t
        self.period_s = UPDATE_PERIOD_S  # between updates; each moves on by one tick

    @property
    def done(self) -> bool:
        return self.yaw.done and self.pitch.done

    def target(self, t: float) -> tuple[float, float]:
        """Pan/tilt target (rad) at time ``t`` (s)."""
        while t >= self._next_update - 1e-9:
            self.yaw.update()
            self.pitch.update()
            self._next_update += self.period_s
        return from_device(self.yaw.command, self.pitch.command)
