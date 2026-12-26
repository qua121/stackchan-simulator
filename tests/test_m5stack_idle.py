"""Tests for the product's idle head motion (m5stack_idle.py)."""

from __future__ import annotations

import random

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
