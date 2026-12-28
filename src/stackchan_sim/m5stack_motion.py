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
* a servo at rest is switched off, so that a hand can turn the head to another angle.
  (Assumed: it is at rest once the animation has ended, and then holds by friction.)
* pitch gives up when a hand holds it during a move, and from then on does not go beyond
  that angle. (Assumed: a held servo pulls hard enough for the firmware to notice.)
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
_STALL_CHECK_S = 0.05
_STALL_LAG = 8  # servo steps between where it is and where it should be
_STALL_MOVED = 1  # servo steps between two checks
_STALL_CHECKS = 2  # after the first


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

    def __init__(
        self, angle: float, minimum: int, maximum: int, gives_up: bool = False
    ):
        self._min = minimum
        self._max = maximum
        self._min_step = -math.inf  # for each command, unlike the limits of a goal
        self._max_step = math.inf
        self._spring = Spring(angle, DEFAULT_SPRING)
        self._settling = False  # whether the goal is still to be commanded exactly
        self._rotation = 0.0  # 0.1 deg/s
        self.command = self._quantize(angle)
        self._gives_up = gives_up  # when it is held
        self._held_at: float | None = None
        self._since_check = 0.0  # s
        self._last_check: tuple[int, bool] | None = None  # its step, whether it pulls up
        self._stuck_checks = 0

    @staticmethod
    def _quantize(angle: float) -> float:
        return int(int(angle) * _STEPS_PER_UNIT) / _STEPS_PER_UNIT

    @property
    def limits(self) -> tuple[int, int]:
        return self._min, self._max

    @limits.setter
    def limits(self, limits: tuple[int, int]) -> None:
        self._min, self._max = limits

    def keep_limits(self, other: AxisMotion) -> None:
        """Take over the limits of ``other``, which may have given up."""
        self.limits = other.limits
        self._min_step, self._max_step = other._min_step, other._max_step

    def _go_to(self, angle: float) -> None:
        step = self._quantize(angle) * _STEPS_PER_UNIT
        self.command = min(max(step, self._min_step), self._max_step) / _STEPS_PER_UNIT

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

    def hold(self, angle: float | None) -> None:
        """Tell that a hand holds the servo at an angle, or with None no longer does."""
        self._held_at = angle
        at_rest = self._spring.done and not self._settling and not self._rotation
        if angle is not None and at_rest:
            self.command = angle

    def _is_stuck(self, period_s: float) -> bool:
        """Whether the checks up to now, ``period_s`` after the last call, tell so."""
        self._since_check += period_s
        if self._since_check < _STALL_CHECK_S:
            return False
        self._since_check = 0.0
        if self._held_at is None:
            self._last_check = None
            return False
        step = round(self._held_at * _STEPS_PER_UNIT)
        lag = round(self.command * _STEPS_PER_UNIT) - step
        if abs(lag) < _STALL_LAG:
            self._last_check = None
            return False
        last, self._last_check = self._last_check, (step, lag > 0)
        if last is None or last[1] != (lag > 0) or abs(step - last[0]) > _STALL_MOVED:
            self._stuck_checks = 0
        else:
            self._stuck_checks += 1
        return self._stuck_checks >= _STALL_CHECKS

    def _give_up(self, now: float) -> None:
        step, upward = self._last_check
        angle = min(max(int(step / _STEPS_PER_UNIT), self._min), self._max)
        if upward:
            self._max, self._max_step = angle, min(step, self._max_step)
        else:
            self._min, self._min_step = angle, max(step, self._min_step)
        self._spring.teleport(angle, now)
        self._settling = False
        self._last_check = None
        self.command = step / _STEPS_PER_UNIT

    def update(self, period_s: float = UPDATE_PERIOD_S, now: float = 0.0) -> None:
        """Advance the animation by one 50 Hz tick, ``period_s`` after the last one.

        ``now`` (s) is the time of this one.
        """
        moves = not self._spring.done or self._settling
        if not self._spring.done or self._settling:
            self._rotation = 0.0
        if not self._spring.done:
            self._spring.advance(UPDATE_PERIOD_S)
            self._go_to(self._spring.value)
        elif self._settling:
            self._settling = False
            self._go_to(self._spring.end)
        else:
            self.command += self._rotation * UPDATE_PERIOD_S
        if moves and self._gives_up and self._is_stuck(period_s):
            self._give_up(now)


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
        self.pitch = AxisMotion(pitch, pitch_min, pitch_max, gives_up=True)
        self._next_update = t
        self.period_s = UPDATE_PERIOD_S  # between updates; each moves on by one tick

    @property
    def done(self) -> bool:
        return self.yaw.done and self.pitch.done

    def hold(self, pan: float | None, tilt: float | None) -> None:
        """Tell at which angles (rad) a hand holds the head; None where it does not."""
        yaw, pitch = to_device(pan or 0, tilt or 0)
        self.yaw.hold(None if pan is None else yaw)
        self.pitch.hold(None if tilt is None else pitch)

    def target(self, t: float) -> tuple[float, float]:
        """Pan/tilt target (rad) at time ``t`` (s)."""
        while t >= self._next_update - 1e-9:
            self.yaw.update(self.period_s, self._next_update)
            self.pitch.update(self.period_s, self._next_update)
            self._next_update += self.period_s
        return from_device(self.yaw.command, self.pitch.command)
