"""Tests for the idle head motion (idle.py)."""

from __future__ import annotations

import math
import random

from stackchan_sim import idle, params
from stackchan_sim.web import contract
from stackchan_sim.web.simloop import SimLoop


async def _noop(_msg: dict) -> None:
    return None


def _run(home: tuple[float, float], seconds: float = 120.0) -> list[tuple[float, float]]:
    motion = idle.IdleMotion(0.0, *home, rng=random.Random(1))
    return [motion.target(i * 0.01, home) for i in range(int(seconds * 100))]


def test_idle_range_and_speed() -> None:
    home = (0.0, params.TILT_NEUTRAL)
    path = _run(home)
    pan = [math.degrees(p) for p, _ in path]
    tilt = [math.degrees(t - home[1]) for _, t in path]
    # Uses most of the device's range without leaving it.
    assert 12 <= max(pan) <= 15 and -15 <= min(pan) <= -12
    assert 8 <= max(tilt) <= 10 and -10 <= min(tilt) <= -8
    # Quadratic easing peaks at twice the 30 deg/s average.
    speed = max(abs(b - a) for a, b in zip(pan, pan[1:])) / 0.01
    assert 45 <= speed <= 60 + 1e-6


def test_idle_stays_within_joint_limits() -> None:
    limits = params.LIMITS
    path = _run((limits.pan_max, limits.tilt_min))
    assert max(p for p, _ in path) <= limits.pan_max
    assert min(t for _, t in path) >= limits.tilt_min


def test_idle_mode_moves_head_around_manual_target() -> None:
    sim = SimLoop(_noop)
    center = math.radians(40.0)
    sim.set_mode(contract.MODE_IDLE)
    sim.set_target(center, sim.manual_tilt)
    for _ in range(200):  # reach the new centre
        sim._tick(8)
    pans = [sim._tick(8)["pan"] for _ in range(1000)]
    assert max(pans) - min(pans) > math.radians(5.0)
    assert all(abs(p - center) < math.radians(17.0) for p in pans)
    # Back to manual: the head settles on the target.
    sim.set_mode(contract.MODE_MANUAL)
    for _ in range(100):
        sim._tick(8)
    assert abs(sim._robot.pan - center) < math.radians(1.0)


def test_idle_head_and_eyes_look_the_same_way() -> None:
    """Eyes: right and down on the screen. The device gives both the same gaze."""
    sim = SimLoop(_noop)
    assert sim._tick(8)["eyes"] is None
    sim.set_mode(contract.MODE_IDLE)
    sim._idle._rng = random.Random(1)
    seen = []
    for _ in range(3000):
        frame = sim._tick(8)
        # Eyes jump, and the head comes after them.
        pan, tilt = sim._idle._goal
        if sim._idle._offset == (round(math.degrees(pan)), round(math.degrees(tilt - sim.manual_tilt))):
            seen.append((frame["eyes"], sim._idle._offset))
    assert len(seen) > 1000
    for (right, down), (pan, tilt) in seen:
        assert (pan, tilt) == (int(15 * right), -int(10 * down))
    assert max(right for (right, _), _ in seen) > 0.7
