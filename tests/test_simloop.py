"""Tests for the real-time simulation loop (web/simloop.py)."""

from __future__ import annotations

import math

import pytest

from stackchan_sim.web import contract
from stackchan_sim.web.simloop import SimLoop


async def _noop(_msg: dict) -> None:
    return None


@pytest.mark.parametrize("mode", [contract.MODE_MANUAL, contract.MODE_GAZE])
def test_slew_time_follows_servo_speed(mode: str) -> None:
    """A large pan takes about as long as the servo's no-load speed allows."""
    sim = SimLoop(_noop)
    substeps = round(1.0 / contract.TELEMETRY_HZ / sim._robot.dt)
    goal = math.radians(120.0)
    sim.set_mode(mode)
    sim.set_target(goal, sim.manual_tilt)
    sim.set_gaze(math.cos(goal), -math.sin(goal), 0.1)  # azimuth = -pan

    start = sim._t
    command = sim._controller._cmd[0]
    max_step = sim._controller.max_speed * substeps * sim._robot.dt
    while abs(sim._robot.pan - goal) > math.radians(2.0):
        sim._tick(substeps)
        assert abs(sim._controller._cmd[0] - command) <= max_step + 1e-9
        command = sim._controller._cmd[0]
        assert sim._t - start < 2.0, "head is too slow"

    ideal = goal / sim._controller.max_speed
    # The head lags its command a little, but never beats the speed limit much.
    assert 0.9 * ideal <= sim._t - start <= ideal + 0.2
