"""Analytic 2-DOF gaze inverse kinematics for Stack-chan.

The head looks along its local +z axis. Calibration against the model
(``mj_forward`` sweep) gives, for a gaze direction (gx, gy, gz) in world frame:

    azimuth   = atan2(gy, gx) = -pan
    elevation = atan2(gz, hypot(gx, gy)) = tilt

so to look at a target point we invert these relations and clamp to the joint
limits from the report.
"""

from __future__ import annotations

import math

import numpy as np

from . import params


def gaze_ik(
    target_world,
    pivot_world=(0.0, 0.0, 0.0),
    limits: params.JointLimits = params.LIMITS,
):
    """Return ``(pan, tilt, clamped)`` to aim the head at ``target_world``.

    Parameters
    ----------
    target_world : 3-vector, the point to look at (world frame).
    pivot_world : 3-vector, the gaze ray origin (head pivot). Use
        :meth:`StackchanRobot.head_pivot`.
    limits : joint limits (defaults to the report-derived values).

    ``clamped`` is True if either joint hit a limit (target not reachable).
    """
    t = np.asarray(target_world, dtype=float)
    p = np.asarray(pivot_world, dtype=float)
    dx, dy, dz = t - p

    horiz = math.hypot(dx, dy)
    if horiz < 1e-9 and abs(dz) < 1e-9:
        # Degenerate: target coincides with pivot. Keep neutral pose.
        return 0.0, params.TILT_NEUTRAL, True

    pan = -math.atan2(dy, dx)
    tilt = math.atan2(dz, horiz)

    pan_c = _clamp(pan, limits.pan_min, limits.pan_max)
    tilt_c = _clamp(tilt, limits.tilt_min, limits.tilt_max)
    clamped = (pan_c != pan) or (tilt_c != tilt)
    return pan_c, tilt_c, clamped


def gaze_direction(pan: float, tilt: float) -> np.ndarray:
    """Forward model: unit gaze vector in world frame for given joint angles."""
    az = -pan
    el = tilt
    return np.array(
        [math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)]
    )


def _clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x
