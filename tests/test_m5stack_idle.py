"""Tests for the product's idle head motion (m5stack_idle.py)."""

from __future__ import annotations

import random

import pytest

from stackchan_sim.m5stack_idle import IdleHead
from stackchan_sim.web import contract
from stackchan_sim.web.simloop import SimLoop


async def _noop(_msg: dict) -> None:
    return None


def test_moves_every_4_to_8_seconds_within_range() -> None:
    idle = IdleHead(0.0, (-1280, 1280), (30, 870), random.Random(1))
    angles, times = (0, 200), []
    for i in range(100 * 1200):
        move = idle.next_move(i / 100, angles, moving=False)
        if move is not None:
            yaw, pitch, speed = move
            assert abs(yaw) <= 800 and 0 <= pitch <= 600 and 100 <= speed <= 400
            angles = yaw, pitch
            times.append(i / 100)
    assert times[0] == 1.0
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert 4.0 <= min(gaps) < 4.5 and 7.5 < max(gaps) <= 8.02


def test_waits_for_the_present_move() -> None:
    idle = IdleHead(0.0, (-1280, 1280), (30, 870), random.Random(1))
    assert idle.next_move(1.0, (0, 200), moving=True) is None
    assert idle.next_move(1.4, (0, 200), moving=False) is None
    assert idle.next_move(1.5, (0, 200), moving=False) is not None


def test_product_looks_around_in_idle_mode_but_not_while_speaking() -> None:
    sim = SimLoop(_noop, profile="m5stack")
    sim.set_mode(contract.MODE_IDLE)
    sim.speak("あ" * 60)  # 7.2 s
    start = sim.head_angles()
    while sim.speaking:
        sim._tick(8)
        assert max(abs(a - b) for a, b in zip(sim.head_angles(), start)) <= 12
    yaws = []
    for _ in range(60 * 60):
        sim._tick(8)
        yaws.append(sim.head_angles()[0])
    assert max(yaws) - min(yaws) > 200


class Dice:
    """Gives the numbers that a test chose, and keeps the ranges that they were asked from."""

    def __init__(self, *numbers: float) -> None:
        self.numbers = list(numbers)
        self.ranges: list[tuple[float, float]] = []

    def randint(self, low: float, high: float) -> float:
        self.ranges.append((low, high))
        return self.numbers.pop(0)

    uniform = randint


# From perform_idle_motion (modifiers/idle_motion.h) and calculateNormalizedLookAngles
# (motion_math.cpp).
@pytest.mark.parametrize("angles, numbers, ranges, move", [
    ((0, 200), (0, 0.25, -0.5, 200), [(-0.4, 0.4), (-0.95, 0.2), (150, 300)], (320, 240, 200)),
    ((0, 200), (49, -0.25, 0.1, 150), [(-0.4, 0.4), (-0.95, 0.2), (150, 300)], (-320, 492, 150)),
    ((10, 200), (50, 100, 50, 120), [(-150, 150), (-80, 80), (100, 250)], (110, 250, 120)),
    ((790, 590), (79, 100, 50, 120), [(-150, 150), (-80, 80), (100, 250)], (800, 600, 120)),
    ((-790, 30), (79, -100, -50, 120), [(-150, 150), (-80, 80), (100, 250)], (-800, 0, 120)),
    ((10, 200), (80, -300, 350, 400), [(-500, 500), (100, 400), (250, 400)], (-300, 350, 400)),
    ((10, 200), (89, -300, 350, 400), [(-500, 500), (100, 400), (250, 400)], (-300, 350, 400)),
    ((10, 200), (90, 60, 110), [(50, 400), (100, 300)], (0, 60, 110)),
])
def test_where_it_looks(angles, numbers, ranges, move) -> None:
    dice = Dice(5000, *numbers)
    idle = IdleHead(0.0, (-1280, 1280), (30, 870), dice)
    assert idle.next_move(1.0, angles, moving=False) == move
    assert dice.ranges == [(4000, 8000), (0, 100), *ranges]


def test_it_looks_around_within_the_limits_that_are_left() -> None:
    idle = IdleHead(0.0, (-1000, 1280), (30, 870), Dice(5000, 0, 0, 0, 200))
    idle.pitch_limits = (30, 330)
    assert idle.next_move(1.0, (0, 200), moving=False) == (140, 180, 200)
