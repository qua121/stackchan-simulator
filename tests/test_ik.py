"""Gaze IK correctness, including verification against the MuJoCo model."""

import math

import numpy as np
import pytest

from stackchan_sim import ik, params
from stackchan_sim.robot import StackchanRobot


def test_forward_straight_ahead():
    g = ik.gaze_direction(0.0, 0.0)
    assert np.allclose(g, [1, 0, 0], atol=1e-9)


def test_ik_forward_roundtrip():
    # gaze_ik then gaze_direction should recover the target direction.
    for pan in (-1.0, 0.0, 0.7):
        for tilt in (0.2, 0.7, 1.3):
            d = ik.gaze_direction(pan, tilt)
            p, t, clamped = ik.gaze_ik(d)
            assert not clamped
            assert math.isclose(p, pan, abs_tol=1e-6)
            assert math.isclose(t, tilt, abs_tol=1e-6)


def test_ik_clamps_out_of_range_tilt():
    # Target straight down is below the 5deg tilt limit -> clamped.
    p, t, clamped = ik.gaze_ik([0, 0, -1])
    assert clamped
    assert t == params.LIMITS.tilt_min


def test_ik_pan_sign():
    # Target to the left (+y) requires a negative pan (azimuth = -pan).
    p, t, _ = ik.gaze_ik([0, 1, 0])
    assert p < 0


def test_ik_matches_mujoco_model():
    # The analytic IK must agree with the actual model's gaze direction.
    robot = StackchanRobot()
    pivot = robot.head_pivot()
    targets = [
        pivot + np.array([1.0, 0.0, 0.3]),
        pivot + np.array([0.3, -0.4, 0.6]),
        pivot + np.array([0.5, 0.2, 0.5]),
    ]
    for tgt in targets:
        pan, tilt, clamped = ik.gaze_ik(tgt, pivot)
        if clamped:
            continue
        robot.reset(pan, tilt)
        g = robot.gaze_direction()
        want = (tgt - pivot) / np.linalg.norm(tgt - pivot)
        err = math.degrees(math.acos(np.clip(g @ want, -1, 1)))
        assert err < 0.5, f"gaze error {err} deg for target {tgt}"


def test_model_total_mass():
    robot = StackchanRobot()
    total = float(sum(robot.model.body_mass))
    assert math.isclose(total, 0.1872, abs_tol=1e-3)
