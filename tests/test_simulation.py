"""The servo model, headless runs and the viewer. Expected: the README, and params.py
with what CLAUDE.md says about the torques."""

from __future__ import annotations

import math
import sys
import time
from types import SimpleNamespace

import mujoco
import numpy as np
import pytest

from stackchan_sim import controller, ik, params, sim
from stackchan_sim.robot import StackchanRobot

STALL = params.SERVOS["SCS0009"].stall_torque_Nm


@pytest.fixture
def robot() -> StackchanRobot:
    return StackchanRobot()


# -- the servo -------------------------------------------------------------------- #
@pytest.mark.parametrize("servo", params.SERVOS)
@pytest.mark.parametrize("scale", [1.0, 0.5])
def test_the_command_is_no_faster_than_the_servo(servo: str, scale: float) -> None:
    robot = StackchanRobot(servo=servo)
    servos = controller.ServoController(robot, scale)
    step = params.SERVOS[servo].no_load_speed_rad_s * scale * robot.dt
    start = robot.tilt
    assert servos.command(1.0, start - 0.3) == pytest.approx((step, start - step))
    assert servos.command(1.0, start + 0.3) == pytest.approx((2 * step, start))
    assert tuple(robot.data.ctrl) == pytest.approx((2 * step, start))
    near = 2 * step + step / 2, start + step / 4
    assert servos.command(*near) == pytest.approx(near)  # it stops at the goal
    assert servos.command(*near) == pytest.approx(near)


def test_the_command_starts_where_the_head_is(robot: StackchanRobot) -> None:
    servos = controller.ServoController(robot)
    robot.place(0.4, 1.0)
    servos.reset_command()
    assert servos.command(0.4, 1.0) == pytest.approx((0.4, 1.0))
    servos.shift_pan(-2.0)
    assert servos.command(-1.6, 1.0) == pytest.approx((-1.6, 1.0))


def test_gains_act_on_both_axes(robot: StackchanRobot) -> None:
    controller.set_pd_gains(robot, 2.0, 0.1)
    robot.set_target(robot.pan + 0.05, robot.tilt - 0.02)
    robot.data.qvel[:] = 0.3, -0.2
    mujoco.mj_forward(robot.model, robot.data)
    assert robot.joint_torque == pytest.approx((0.1 - 0.03, -0.04 + 0.02))
    controller.set_pd_gains(robot, 1.0)
    mujoco.mj_forward(robot.model, robot.data)
    assert robot.joint_torque == pytest.approx((0.05, -0.02))
    robot.set_target(9.0, -9.0)
    mujoco.mj_forward(robot.model, robot.data)
    assert robot.joint_torque == pytest.approx((STALL, -STALL))


def test_holding_the_head_needs_little_torque(robot: StackchanRobot) -> None:
    low, middle, high = (
        controller.static_hold_torque(robot, math.radians(tilt)) for tilt in (5, 45, 85)
    )
    assert low < middle < high
    assert high == pytest.approx(0.014, abs=0.001)


def test_a_fast_move_needs_all_the_servo_has(robot: StackchanRobot) -> None:
    move = math.radians(20), math.radians(70)
    assert controller.peak_slew_torque(robot, *move) == pytest.approx(STALL)
    assert controller.peak_slew_torque(robot, *move[::-1]) == pytest.approx(STALL)
    gentle = controller.peak_slew_torque(robot, *move, kp=0.1, kv=0.05)
    assert 0.014 < gentle < STALL / 2
    down = controller.peak_slew_torque(robot, *move[::-1], kp=0.1, kv=0.05)
    assert down == pytest.approx(0.1 * (move[1] - move[0]), rel=0.05)
    assert controller.peak_slew_torque(robot, *move, duration=0) == 0


# -- headless runs ------------------------------------------------------------------- #
def test_a_run_is_logged_step_by_step(robot: StackchanRobot) -> None:
    other, times = StackchanRobot(), []

    def control(which: StackchanRobot, t: float) -> None:
        assert which is robot
        times.append(t)
        which.set_target(0.5, 1.0)

    log = sim.rollout(robot, 0.1, control)
    count = round(0.1 / robot.dt)
    assert set(log) == {
        "t", "pan", "tilt", "pan_vel", "tilt_vel", "pan_torque", "tilt_torque"
    }
    assert {len(values) for values in log.values()} == {count}
    assert log["t"].tolist() == times == pytest.approx(np.arange(count) * robot.dt)
    other.set_target(0.5, 1.0)
    for i in range(count):
        other.step()
        assert (log["pan"][i], log["tilt"][i]) == (other.pan, other.tilt)
        assert (log["pan_vel"][i], log["tilt_vel"][i]) == other.qvel
        assert (log["pan_torque"][i], log["tilt_torque"][i]) == other.joint_torque


def test_a_run_without_commands_and_one_without_time(robot: StackchanRobot) -> None:
    assert np.ptp(sim.rollout(robot, 0.2)["pan"]) < 1e-3
    assert [len(values) for values in sim.rollout(robot, 0).values()] == [0] * 7


# -- the viewer ------------------------------------------------------------------------ #
class Viewer:
    """Stands in for the window: a clock that the program sleeps on, closed at a time."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, closes_at: float) -> None:
        self.now, self.closes_at = 0.0, closes_at
        self.lag = 0.0  # what drawing takes
        self.synced: list[float] = []  # simulated time of each picture
        self.is_open = False
        module = SimpleNamespace(launch_passive=self._launch)
        monkeypatch.setitem(sys.modules, "mujoco.viewer", module)
        monkeypatch.setattr(mujoco, "viewer", module, raising=False)
        monkeypatch.setattr(time, "perf_counter", lambda: self.now)
        monkeypatch.setattr(time, "sleep", self._sleep)

    def _launch(self, _model: mujoco.MjModel, data: mujoco.MjData) -> Viewer:
        self._data = data
        return self

    def _sleep(self, seconds: float) -> None:
        self.now += seconds

    def __enter__(self) -> Viewer:
        self.is_open = True
        return self

    def __exit__(self, *_: object) -> None:
        self.is_open = False

    def is_running(self) -> bool:
        return self.now < self.closes_at

    def sync(self) -> None:
        self.synced.append(self._data.time)
        self.now += self.lag


def test_the_viewer_runs_in_real_time(robot: StackchanRobot, monkeypatch) -> None:
    viewer, times = Viewer(monkeypatch, 1.0), []
    sim.launch_viewer(robot, lambda _robot, t: times.append(t))
    assert not viewer.is_open
    assert robot.data.time == pytest.approx(1.0, abs=0.04)
    assert len(viewer.synced) == pytest.approx(60, abs=2)
    assert times == pytest.approx(np.arange(len(times)) * robot.dt)


def test_a_slow_viewer_keeps_real_time_up_to_a_limit(robot, monkeypatch) -> None:
    viewer = Viewer(monkeypatch, 2.0)
    viewer.lag = 0.15
    sim.launch_viewer(robot)
    assert robot.data.time == pytest.approx(2.0, abs=0.2)
    viewer = Viewer(monkeypatch, 10.0)
    viewer.lag = 1.0
    robot.reset()
    sim.launch_viewer(robot)
    steps = np.diff(viewer.synced)
    assert steps.max() == pytest.approx(0.25, abs=robot.dt)  # and so it goes on at all


# -- the gaze ----------------------------------------------------------------------------- #
@pytest.mark.parametrize("target, pan, tilt, is_clamped", [
    ((0.0, 0.0, 0.0), 0.0, params.TILT_NEUTRAL, True),  # inside the head
    ((0.0, 0.0, 1.0), 0.0, params.LIMITS.tilt_max, True),  # straight up
    ((-1.0, 0.01, 0.5), params.LIMITS.pan_min, math.atan2(0.5, 1), True),  # behind
    ((-1.0, -0.01, 0.5), params.LIMITS.pan_max, math.atan2(0.5, 1), True),
])
def test_where_the_head_cannot_look(target, pan, tilt, is_clamped) -> None:
    assert ik.gaze_ik(target) == (
        pytest.approx(pan), pytest.approx(tilt, abs=1e-4), is_clamped
    )
