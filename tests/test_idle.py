"""Tests for the idle head motion (idle.py)."""

from __future__ import annotations

import math
import random

import pytest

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
    for home in (limits.pan_max, limits.tilt_min), (limits.pan_min, limits.tilt_max):
        path = _run(home)
        assert limits.pan_min <= min(path)[0] and max(path)[0] <= limits.pan_max
        tilts = [tilt for _, tilt in path]
        assert limits.tilt_min <= min(tilts) and max(tilts) <= limits.tilt_max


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


class Dice(random.Random):
    """Gives the same gaze and the shortest time to the next one."""

    def uniform(self, _low: float, high: float) -> float:
        return high

    def randrange(self, *_: int) -> int:
        return 0


@pytest.mark.parametrize("timing, move_s, pause_s", [
    (idle.AI_STACKCHAN2, 0.5, 0.05),  # 15 deg at 30 deg/s
    (idle.AI_STACKCHAN_EX, 1.0, 5.0),
])
def test_how_long_the_head_moves_and_rests(timing, move_s: float, pause_s: float) -> None:
    """Like moveRandom of the firmwares."""
    home, start = (0.0, 0.5), 10.0
    motion = idle.IdleMotion(start - 5, *home, rng=Dice(), timing=timing)
    motion.target(start - 5, home)  # nothing to move yet
    first = math.radians(15), 0.5 - math.radians(10)
    motion.target(start + 1, home)
    begin = motion._t0
    assert begin == start + 1
    assert motion.target(begin + move_s / 2, home) == pytest.approx((first[0] / 2, 0.5 - math.radians(5)))
    assert motion.target(begin + move_s - 0.01, home)[0] < first[0]
    away = (0.3, 0.5)
    for rested in (0.01, pause_s - 0.02, pause_s - 0.01):
        assert motion.target(begin + move_s + rested, away) == pytest.approx(first)
    motion.target(begin + move_s + pause_s + 0.01, away)
    assert motion.target(begin + move_s + pause_s + 0.1, away)[0] > first[0]


def test_the_first_gaze_comes_after_a_second() -> None:
    motion = idle.IdleMotion(0.0, 0.0, 0.5, rng=Dice())
    for t, gaze in ((0.0, (0.0, 0.0)), (0.99, (0.0, 0.0)), (1.01, (1.0, 1.0))):
        motion.target(t, (0.0, 0.5))
        assert motion.gaze == gaze


# From m5stack-avatar (Avatar.cpp): 500 ms and 0 to 19 times 100 ms more.
@pytest.mark.parametrize("number, seconds", [(0, 0.5), (5, 1.0), (19, 2.4)])
def test_how_long_a_gaze_lasts(number: int, seconds: float) -> None:
    dice = Dice()
    dice.randrange = lambda count: {20: number}[count]
    motion = idle.IdleMotion(0.0, 0.0, 0.5, rng=dice)
    motion.target(1.01, (0.0, 0.5))
    dice.uniform = lambda low, high: low
    for t, gaze in ((1.0 + seconds, (1.0, 1.0)), (1.02 + seconds, (-1.0, -1.0))):
        motion.target(t, (0.0, 0.5))
        assert motion.gaze == gaze
