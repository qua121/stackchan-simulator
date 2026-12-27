"""Simulation run helpers: headless rollouts and the interactive viewer."""

from __future__ import annotations

from typing import Callable

import numpy as np

from .robot import StackchanRobot

_VIEWER_PERIOD_S = 1 / 60
#: Most simulated time (s) to catch up on at once; after a longer delay it lags behind.
_MAX_CATCH_UP_S = 0.25


def rollout(
    robot: StackchanRobot,
    duration: float,
    control: Callable[[StackchanRobot, float], None] | None = None,
) -> dict[str, np.ndarray]:
    """Step the model for ``duration`` seconds, logging state each step.

    ``control(robot, t)`` is called before every step to update targets. Returns
    arrays keyed by: t, pan, tilt, pan_vel, tilt_vel, pan_torque, tilt_torque.
    """
    n = int(round(duration / robot.dt))
    log = {k: np.empty(n) for k in (
        "t", "pan", "tilt", "pan_vel", "tilt_vel", "pan_torque", "tilt_torque"
    )}
    for i in range(n):
        t = i * robot.dt
        if control is not None:
            control(robot, t)
        robot.step()
        pv, tv = robot.qvel
        pt, tt = robot.joint_torque
        log["t"][i] = t
        log["pan"][i] = robot.pan
        log["tilt"][i] = robot.tilt
        log["pan_vel"][i] = pv
        log["tilt_vel"][i] = tv
        log["pan_torque"][i] = pt
        log["tilt_torque"][i] = tt
    return log


def launch_viewer(
    robot: StackchanRobot,
    control: Callable[[StackchanRobot, float], None] | None = None,
) -> None:
    """Open the interactive MuJoCo viewer.

    Without ``control`` the viewer's Control panel exposes the pan/tilt actuator
    sliders for manual operation. With ``control`` it runs the callback in the
    render loop (used by the gaze demo).
    """
    import time
    import mujoco.viewer

    with mujoco.viewer.launch_passive(robot.model, robot.data) as viewer:
        behind = 0.0  # real time not simulated yet
        last = time.perf_counter()
        while viewer.is_running():
            now = time.perf_counter()
            behind = min(behind + now - last, _MAX_CATCH_UP_S)
            last = now
            while behind >= robot.dt:
                if control is not None:
                    control(robot, robot.data.time)
                robot.step()
                behind -= robot.dt
            viewer.sync()
            time.sleep(_VIEWER_PERIOD_S)
