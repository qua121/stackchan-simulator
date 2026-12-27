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
* yaw can also turn on and on: the servo is then a motor whose speed is a share of its
  no-load speed. (Assumed: that it is in proportion, as the load is small, and that the
  release of the torque at rest does not stop it.)

Not modelled: torque release at rest, stall protection.
"""

from __future__ import annotations

import math

from . import params
from .m5stack_animation import TICK_S, Spring

UPDATE_PERIOD_S = TICK_S
#: While the AI screen is not on standby, the firmware waits 100 ms more before each
#: update (hal/hal.cpp:156), so that the head moves at a sixth of the speed.
BUSY_PERIOD_S = 0.12
DEFAULT_STIFFNESS = 170.0
DEFAULT_DAMPING = 26.0
DEFAULT_SPRING = (DEFAULT_STIFFNESS, DEFAULT_DAMPING)
MAX_SPEED = 1000
MAX_ROTATION = 1000
_PWM_STEPS = 1023
_MIN_STIFFNESS = 10.0
_MAX_STIFFNESS = 650.0
_STEPS_PER_UNIT = 0.32  # servo steps per 0.1 deg


def spring_for_speed(speed: int) -> tuple[float, float]:
    """(stiffness, damping) the firmware uses for ``speed`` (clamped to 0-1000)."""
    ratio = min(max(int(speed), 0), MAX_SPEED) / MAX_SPEED
    stiffness = _MIN_STIFFNESS + ratio**2 * (_MAX_STIFFNESS - _MIN_STIFFNESS)
    return stiffness, 2.0 * math.sqrt(stiffness)


def rotation_share(velocity: int) -> float:
    """The share (-1..1) of the no-load speed with which ``rotate`` turns the servo."""
    velocity = min(max(velocity, -MAX_ROTATION), MAX_ROTATION)
    return int(velocity * _PWM_STEPS / MAX_ROTATION) / _PWM_STEPS


class AxisMotion:
    """One servo axis. All angles are in 0.1 deg."""

    def __init__(self, angle: float, minimum: int, maximum: int):
        self._min = minimum
        self._max = maximum
        self._spring = Spring(angle, DEFAULT_SPRING)
        self._settling = False  # whether the goal is still to be commanded exactly
        self._rotation = 0.0  # 0.1 deg/s
        self.command = self._quantize(angle)

    @staticmethod
    def _quantize(angle: float) -> float:
        return int(int(angle) * _STEPS_PER_UNIT) / _STEPS_PER_UNIT

    @property
    def limits(self) -> tuple[int, int]:
        return self._min, self._max

    @property
    def goal(self) -> float:
        return self._spring.end

    @property
    def done(self) -> bool:
        return self._spring.done

    def move(
        self,
        angle: int,
        current: float | None,
        spring: tuple[float, float] = DEFAULT_SPRING,
        now: float = 0.0,
    ) -> None:
        """Start moving with a (stiffness, damping) spring at the time ``now`` (s).

        The move starts at the measured ``current`` angle, or with None goes on from the
        present state of the animation, keeping its velocity. In that case the same
        goal as before changes nothing, not even the spring.
        """
        self._spring.options = spring
        if current is not None:
            self._spring.teleport(current, now)
        self._spring.move(min(max(int(angle), self._min), self._max), now)
        self._settling = True

    def rotate(self, speed: float) -> None:
        """Turn on and on with ``speed`` (0.1 deg/s), until 0 or the next move.

        During a move it has no effect, as that commands an angle again.
        """
        self._rotation = speed

    def shift(self, change: float) -> None:
        """Follow a change of the measured angle that is not a movement."""
        self.command += change

    def update(self) -> None:
        """Advance the animation by one 50 Hz tick."""
        if not self._spring.done or self._settling:
            self._rotation = 0.0
        if not self._spring.done:
            self._spring.advance(UPDATE_PERIOD_S)
            self.command = self._quantize(self._spring.value)
        elif self._settling:
            self._settling = False
            self.command = self._quantize(self._spring.end)
        else:
            self.command += self._rotation * UPDATE_PERIOD_S


def to_device(pan: float, tilt: float) -> tuple[int, int]:
    """Simulator joint angles (rad) -> device (yaw, pitch) in 0.1 deg."""
    return round(-math.degrees(pan) * 10), round(math.degrees(tilt) * 10)


def from_device(yaw: float, pitch: float) -> tuple[float, float]:
    """Device (yaw, pitch) in 0.1 deg -> simulator joint angles (rad)."""
    return -math.radians(yaw / 10), math.radians(pitch / 10)


def read_head(pan: float, tilt: float) -> tuple[int, int]:
    """(yaw, pitch) in 0.1 deg as read back from the servos (5/16 deg steps).

    The firmware limits the yaw, which can be out of its range while turning.
    """
    yaw, pitch = (
        int(round(angle * _STEPS_PER_UNIT) / _STEPS_PER_UNIT)
        for angle in to_device(pan, tilt)
    )
    limit, _ = to_device(params.M5STACK_LIMITS.pan_min, 0)
    return min(max(yaw, -limit), limit), pitch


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
