"""Servo control models layered on top of :class:`StackchanRobot`.

The MJCF position actuators already enforce the servo **torque** limit natively
(``forcerange`` = stall torque), and act as a PD law (``kp``/``kv``). This module
adds the servo **speed** limit from the report by rate-limiting the commanded
position so it cannot move faster than the servo's no-load speed.
"""

from __future__ import annotations

import numpy as np

from .robot import StackchanRobot
from . import params


class ServoController:
    """Rate-limited position controller modelling a servo's no-load speed.

    Torque saturation is handled by the model's actuator ``forcerange``; here we
    cap how fast the *commanded* angle advances toward the goal each step, which
    reproduces the servo's finite slew rate (report section 3.2).
    """

    def __init__(self, robot: StackchanRobot, speed_scale: float = 1.0):
        self.robot = robot
        # Allow modelling that real servos rarely reach catalog no-load speed.
        self.max_speed = robot.servo_spec.no_load_speed_rad_s * speed_scale
        self._cmd = np.array([robot.pan, robot.tilt], dtype=float)

    def reset_command(self) -> None:
        self._cmd[:] = (self.robot.pan, self.robot.tilt)

    def shift_pan(self, change: float) -> None:
        """Follow a change of the pan angle that is not a movement."""
        self._cmd[0] += change

    def command(self, pan_goal: float, tilt_goal: float) -> tuple[float, float]:
        """Advance the rate-limited command one timestep toward the goal."""
        dt = self.robot.dt
        max_step = self.max_speed * dt
        goal = np.array([pan_goal, tilt_goal], dtype=float)
        delta = np.clip(goal - self._cmd, -max_step, max_step)
        self._cmd += delta
        self.robot.set_target(float(self._cmd[0]), float(self._cmd[1]))
        return float(self._cmd[0]), float(self._cmd[1])


def set_pd_gains(robot: StackchanRobot, kp: float, kv: float = 0.0) -> None:
    """Override the position-actuator PD gains at runtime.

    Useful for the PD demo: raising ``kp`` while the torque stays clamped to the
    stall limit reproduces the report's "high gain -> effort limit -> oscillation".
    """
    m = robot.model
    for aid in (robot.pan_aid, robot.tilt_aid):
        # position actuator: gainprm[0] = kp; biasprm = (0, -kp, -kv)
        m.actuator_gainprm[aid, 0] = kp
        m.actuator_biasprm[aid, 1] = -kp
        m.actuator_biasprm[aid, 2] = -kv


def static_hold_torque(robot: StackchanRobot, tilt: float) -> float:
    """Steady-state tilt torque (N*m) to hold the head at ``tilt`` (pan=0).

    The base is fixed and the head CoM sits close to the tilt axis, so the
    static demand is small and grows with tilt (gravity). Contrast with
    :func:`peak_slew_torque`, where the top-heavy head's inertia pushes the
    servo to its stall limit during fast moves.
    """
    robot.reset(pan=0.0, tilt=tilt)
    robot.set_target(0.0, tilt)
    robot.step(1500)
    return abs(robot.joint_torque[1])


def peak_slew_torque(
    robot: StackchanRobot,
    tilt_from: float,
    tilt_to: float,
    kp: float = 8.0,
    kv: float = 0.02,
    duration: float = 2.0,
) -> float:
    """Peak tilt torque (N*m) during an aggressive step move between two tilts.

    Reproduces the report's observation that high PD gains drive the actuator
    into its effort (stall-torque) limit during transients.
    """
    robot.reset(pan=0.0, tilt=tilt_from)
    set_pd_gains(robot, kp=kp, kv=kv)
    robot.set_target(0.0, tilt_to)
    peak = 0.0
    for _ in range(int(round(duration / robot.dt))):
        robot.step()
        peak = max(peak, abs(robot.joint_torque[1]))
    return peak
