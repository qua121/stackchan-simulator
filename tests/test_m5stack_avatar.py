"""Tests for the official product's face (m5stack_avatar.py)."""

from __future__ import annotations

import random

from stackchan_sim.m5stack_avatar import Avatar
from stackchan_sim.web.simloop import SimLoop


async def _noop(_msg: dict) -> None:
    return None


def test_emotions_turn_the_eyes_in_opposite_directions() -> None:
    avatar = Avatar()
    avatar.set_emotion("sad")
    frame = avatar.frame(0.0, False)
    assert (frame["left_eye"]["weight"], frame["left_eye"]["rotation"]) == (70, -400)
    assert (frame["right_eye"]["weight"], frame["right_eye"]["rotation"]) == (70, 400)


def test_values_are_limited() -> None:
    avatar = Avatar()
    avatar.left_eye.set(x=500, y=-500, weight=-1, size=101, rotation=3601)
    eye = avatar.left_eye
    assert (eye.weight, eye.size, eye.rotation) == (0, 100, 3601)
    assert (eye.x, eye.y) == (500, -500)  # these and the rotation are not limited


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


def test_idle_face_changes_a_little_every_few_seconds() -> None:
    avatar = Avatar(random.Random(1))
    changes, before = [], None
    for i in range(60 * 60):
        frame = avatar.frame(i / 60, False)
        eyes, mouth = (frame["left_eye"], frame["right_eye"]), frame["mouth"]
        assert eyes[0]["x"] == eyes[1]["x"] and abs(eyes[0]["x"]) <= 20
        assert abs(mouth["rotation"]) <= 30
        now = (eyes[0]["x"], mouth["rotation"])
        if before is not None and now != before:
            changes.append(i / 60)
        before = now
    assert len(changes) >= 8
    assert min(b - a for a, b in zip(changes, changes[1:])) >= 2.0


def test_face_does_not_wander_while_speaking_dizzy_or_remote_controlled() -> None:
    for speaking, dizzy, idle in ((True, False, True), (False, True, True), (False, False, False)):
        avatar = Avatar(random.Random(1))
        avatar.dizzy = dizzy
        frames = [avatar.frame(i / 60, speaking, idle) for i in range(1200)]
        assert {f["left_eye"]["x"] for f in frames} == {0}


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
    sim.speak("こんにちは" * 3)  # does not end during the 0.84 s of playback
    sim.reminders.notices.append("お茶")
    sim.play()
    frames = [sim._tick(1) for _ in range(420)]
    assert {f["avatar"]["left_eye"]["weight"] for f in frames} == {25, 72}
    assert {f["avatar"]["mouth"]["weight"] for f in frames} == {0}
    assert all(f["reminder"] == "お茶" for f in frames)


def test_the_mouth_turns_about_its_centre_when_it_was_turned() -> None:
    avatar = Avatar()
    pivots = []
    # The size it had on the screen counts, not the one it gets at the same time.
    for values in ({"rotation": 300}, {"weight": 100}, {"rotation": 400, "weight": 50}):
        avatar.mouth.set(**values)
        pivots.append(avatar.frame(0.0, False, idle=False)["mouth"]["pivot"])
    assert pivots == [0, 0, 100]


def test_breathing_moves_the_face_from_where_it_is() -> None:
    avatar = Avatar(random.Random(1))
    heights = []
    for i in range(20):
        heights.append(avatar.frame(i * 0.1, False, attentive=True)["mouth"]["y"])
        if i == 6:  # it has breathed by 8 of the 14 to come next
            avatar.mouth.set(y=0)
    assert (heights[6], heights[7], heights[12]) == (8, 0, 6)
    assert avatar.frame(2.0, False, idle=False)["mouth"]["y"] == -8


def test_a_new_emotion_opens_the_eyes_and_lasts_after_the_blink() -> None:
    avatar = Avatar(random.Random(1))
    weights = []
    for i in range(340):
        weights.append(avatar.frame(i / 60, False)["left_eye"]["weight"])
        if weights[-1] == 25:
            avatar.set_emotion("happy")
    assert set(weights) == {100, 25, 72} and weights[-1] == 72 and weights.count(25) == 1
