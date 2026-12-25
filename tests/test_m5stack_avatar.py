"""Tests for the official product's face (m5stack_avatar.py)."""

from __future__ import annotations

import random

from stackchan_sim.m5stack_avatar import Avatar
from stackchan_sim.web.simloop import SimLoop


async def _noop(_msg: dict) -> None:
    return None


def test_emotions_mirror_the_right_eye() -> None:
    avatar = Avatar()
    avatar.set_emotion("sad")
    frame = avatar.frame(0.0, False)
    assert (frame["left_eye"]["weight"], frame["left_eye"]["rotation"]) == (70, -400)
    assert (frame["right_eye"]["weight"], frame["right_eye"]["rotation"]) == (70, 400)


def test_values_are_limited() -> None:
    avatar = Avatar()
    avatar.left_eye.set(x=500, y=-500, weight=-1, size=101)
    eye = avatar.left_eye
    assert (eye.x, eye.y, eye.weight, eye.size) == (100, -100, 0, 100)


def test_blink_closes_eyes_briefly_and_keeps_the_expression() -> None:
    avatar = Avatar(random.Random(1))
    avatar.set_emotion("happy")
    closed = []
    for i in range(1200):  # 20 s at 60 Hz
        frame = avatar.frame(i / 60, False)
        assert frame["left_eye"]["weight"] in (25, 72)
        closed.append(frame["left_eye"]["weight"] == 25)
    blinks = sum(b and not a for a, b in zip(closed, closed[1:]))
    assert blinks == 3
    assert abs(sum(closed) / 60 - 3 * 0.2) < 0.06


def test_mouth_moves_only_while_speaking() -> None:
    avatar = Avatar(random.Random(1))
    weights = {avatar.frame(i / 60, True)["mouth"]["weight"] for i in range(120)}
    assert max(weights) >= 40 and min(weights) <= 20
    assert avatar.frame(2.0, False)["mouth"]["weight"] == 0


def test_only_the_product_sends_its_face() -> None:
    assert SimLoop(_noop)._tick(8)["avatar"] is None
    sim = SimLoop(_noop, profile="m5stack")
    sim.set_expression(5)
    sim.rec_start()
    assert sim._tick(8)["avatar"]["left_eye"]["rotation"] == 450
    sim.play()
    assert sim._tick(8)["avatar"]["left_eye"]["rotation"] == 450


def test_face_and_reminder_stay_alive_during_playback() -> None:
    sim = SimLoop(_noop, profile="m5stack")
    sim.rec_start()
    for _ in range(420):  # 7 s: longer than the time between blinks
        sim._tick(1)
    sim.speak("こんにちは")
    sim.reminders.notices.append("お茶")
    sim.play()
    frames = [sim._tick(1) for _ in range(420)]
    assert {f["avatar"]["left_eye"]["weight"] for f in frames} == {25, 72}
    assert {f["avatar"]["mouth"]["weight"] for f in frames} == {0}
    assert all(f["reminder"] == "お茶" for f in frames)
