"""Tests for the official M5Stack StackChan configuration and motion."""

from __future__ import annotations

import math

import pytest

from stackchan_sim import m5stack_motion as m5
from stackchan_sim import params
from stackchan_sim.web import contract
from stackchan_sim.web.simloop import SimLoop


async def _noop(_msg: dict) -> None:
    return None


def test_limits_match_firmware() -> None:
    motion = m5.HeadMotion(0.0, 0.0, 0.5, params.MASS_PROFILES["m5stack"].limits)
    for axis, low, high in ((motion.yaw, -1280, 1280), (motion.pitch, 30, 870)):
        for angle, expected in ((-9000, low), (9000, high)):
            axis.move(angle, 0)
            while not axis.done:
                axis.update()
            assert abs(axis.command - expected) < 3.125  # one servo step


def test_speed_mapping() -> None:
    assert m5.spring_for_speed(500) == (170.0, 2 * math.sqrt(170.0))
    assert m5.spring_for_speed(0)[0] == 10.0
    assert m5.spring_for_speed(5000)[0] == 650.0  # clamped to 1000


@pytest.mark.parametrize("speed", [100, 500, 1000])
def test_axis_follows_critically_damped_spring(speed: int) -> None:
    axis = m5.AxisMotion(0, -1280, 1280)
    axis.move(900, 0, m5.spring_for_speed(speed))
    w = math.sqrt(m5.spring_for_speed(speed)[0])
    for i in range(1, 10):
        axis.update()
        t = i * m5.UPDATE_PERIOD_S
        expected = 900 * (1 - math.exp(-w * t) * (1 + w * t))
        assert abs(axis.command - expected) < 4.2  # 0.1 deg truncation + one step


def test_yaw_is_positive_to_the_left() -> None:
    # The simulator's +pan turns toward -y, the robot's right.
    assert m5.to_device(math.radians(-30), math.radians(10)) == (300, 100)
    assert m5.from_device(300, 100) == pytest.approx((math.radians(-30), math.radians(10)))


def _settle_time(speed: int) -> float:
    sim = SimLoop(_noop, profile="m5stack")
    goal = math.radians(60)
    sim.set_target(goal, sim.manual_tilt, m5.spring_for_speed(speed))
    start = sim._t
    while abs(sim._robot.pan - goal) > math.radians(1.0):
        sim._tick(8)
        assert sim._t - start < 10.0
    return sim._t - start


def test_speed_changes_how_fast_the_head_turns() -> None:
    slow, medium, fast = (_settle_time(s) for s in (100, 500, 1000))
    assert slow > 1.5 * medium > 1.5 * fast


def test_switching_profile_clamps_target() -> None:
    sim = SimLoop(_noop)
    sim.set_target(math.radians(150), math.radians(85))
    sim.set_profile("m5stack")
    assert math.isclose(sim.manual_pan, math.radians(128))
    for _ in range(30):
        frame = sim._tick(8)
    assert abs(frame["pan"] - math.radians(128)) < math.radians(0.5)
    sim.set_mode(contract.MODE_GAZE)
    sim.set_gaze(0.0, 0.0, 5.0)  # straight up: tilt limit
    for _ in range(100):
        frame = sim._tick(8)
    assert abs(frame["tilt"] - math.radians(87)) < math.radians(0.5)


def test_new_move_restarts_from_standstill() -> None:
    interrupted = m5.AxisMotion(0, -1280, 1280)
    interrupted.move(900, 0)
    for _ in range(5):
        interrupted.update()
    interrupted.move(900, 200)
    fresh = m5.AxisMotion(200, -1280, 1280)
    fresh.move(900, 200)
    for _ in range(20):
        interrupted.update()
        fresh.update()
        assert interrupted.command == fresh.command
