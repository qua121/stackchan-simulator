"""Tests for the state of the simulated robot (robot.py)."""

from __future__ import annotations

import math

import numpy as np
import pytest

from stackchan_sim import params
from stackchan_sim.robot import StackchanRobot


def test_reset_leaves_the_robot_at_rest_at_the_angles() -> None:
    robot = StackchanRobot()
    robot.set_target(-0.5, 1.2)
    robot.step(50)
    robot.reset(0.4, 0.9)
    assert (robot.pan, robot.tilt) == (0.4, 0.9)
    assert robot.qvel == (0.0, 0.0)
    robot.step(500)  # it is also where the servos want to be
    assert (robot.pan, robot.tilt) == pytest.approx((0.4, 0.9), abs=0.02)
    robot.reset()
    assert (robot.pan, robot.tilt) == (0.0, params.TILT_NEUTRAL)


@pytest.mark.parametrize("pan, tilt", [(0.3, None), (None, 0.4), (0.3, 0.4)])
def test_a_hand_stops_only_the_joints_that_it_holds(pan, tilt) -> None:
    robot = StackchanRobot()
    robot.set_target(1.0, 1.2)
    robot.step(20)
    before, moving = (robot.pan, robot.tilt), robot.qvel
    assert min(moving) > 0
    robot.place(pan, tilt)
    held = pan, tilt
    assert (robot.pan, robot.tilt) == tuple(b if h is None else h for h, b in zip(held, before))
    assert robot.qvel == tuple(v if h is None else 0.0 for h, v in zip(held, moving))


@pytest.mark.parametrize("turns, rest", [(0, 1.0), (1, 0.5), (3, -0.5), (-2, 0.25)])
def test_unwinding_takes_off_whole_turns_without_a_movement(turns: int, rest: float) -> None:
    robot = StackchanRobot()
    robot.free_pan()
    robot.reset(rest + turns * 2 * math.pi)
    assert robot.unwind_pan() == pytest.approx(-turns * 2 * math.pi)
    assert robot.pan == pytest.approx(rest)
    robot.step(200)
    assert robot.pan == pytest.approx(rest, abs=0.02)


def test_a_free_pan_goes_beyond_its_range() -> None:
    robot = StackchanRobot()
    beyond = robot.limits.pan_max + 1.0
    robot.set_target(beyond, params.TILT_NEUTRAL)
    robot.step(1500)
    assert robot.pan < robot.limits.pan_max + 0.1
    robot.free_pan()
    robot.step(1500)
    assert robot.pan == pytest.approx(beyond, abs=0.05)


def test_the_gaze_is_a_unit_vector_and_the_pivot_does_not_turn() -> None:
    robot = StackchanRobot()
    pivot = robot.head_pivot()
    robot.reset(0.5, 0.8)
    assert np.linalg.norm(robot.gaze_direction()) == pytest.approx(1.0)
    assert np.allclose(robot.head_pivot()[2], pivot[2], atol=0.02)
