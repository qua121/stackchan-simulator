"""Tests for the official product's face (m5stack_avatar.py)."""

from __future__ import annotations

import random

import pytest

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
    for values in ({"rotation": 300}, {"weight": 100}, {"rotation": 400, "weight": 50}, {"x": 5}):
        avatar.mouth.set(**values)
        pivots.append(avatar.frame(0.0, False, idle=False)["mouth"]["pivot"])
    assert pivots == [0, 0, 100, 100]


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


class Dice:
    """Gives the numbers that a test chose, and keeps the ranges that they were asked from."""

    def __init__(self, *numbers: int) -> None:
        self.numbers = list(numbers)
        self.ranges: list[tuple[int, int]] = []

    def randint(self, low: int, high: int) -> int:
        self.ranges.append((low, high))
        return self.numbers.pop(0)


# From skins/default/eyes.cpp (setEmotion).
@pytest.mark.parametrize("emotion, weight, rotation", [
    ("neutral", 100, 0), ("happy", 72, 1550), ("angry", 70, 450),
    ("sad", 70, -400), ("doubt", 75, 0), ("sleepy", 35, -50),
])
def test_the_eyes_of_each_emotion(emotion: str, weight: int, rotation: int) -> None:
    avatar = Avatar()
    avatar.set_emotion(emotion)
    frame = avatar.frame(0.0, False)
    assert (frame["left_eye"]["weight"], frame["left_eye"]["rotation"]) == (weight, rotation)
    assert (frame["right_eye"]["weight"], frame["right_eye"]["rotation"]) == (weight, -rotation)


@pytest.mark.parametrize("name, low, high", [("weight", 0, 100), ("size", -100, 100)])
def test_the_limits_themselves_are_allowed(name: str, low: int, high: int) -> None:
    eye = Avatar().left_eye
    for given, kept in ((low, low), (low - 1, low), (high, high), (high + 1, high)):
        eye.set(**{name: given})
        assert getattr(eye, name) == kept


def test_breathing_starts_from_the_limited_position() -> None:
    avatar = Avatar()
    avatar.left_eye.set(x=300, y=-300)
    eye = [avatar.frame(t, False, attentive=True)["left_eye"] for t in (0.0, 0.7)][1]
    assert (eye["x"], eye["y"]) == (100, -100 + 8)


# From modifiers/breath.h: 16 * sin, every 0.6 s of a cycle of 6.6 s.
def test_the_steps_of_a_breath() -> None:
    avatar = Avatar()
    heights = [avatar.frame(0.6 * i + (i > 0) * 0.01, False, attentive=True)["mouth"]["y"] for i in range(12)]
    assert heights == [0, 8, 14, 15, 12, 4, -4, -12, -15, -14, -8, 0]


# From modifiers/speaking.h.
def test_the_mouth_opens_and_closes_every_180_ms() -> None:
    avatar = Avatar(dice := Dice(60, 10, 70, 20))
    weights = [avatar.frame(i / 100, True, idle=False)["mouth"]["weight"] for i in range(74)]
    changes = [i for i in range(1, 74) if weights[i] != weights[i - 1]]
    assert changes == [18, 36, 54, 72]
    assert dice.ranges == [(40, 80), (0, 20)] * 2


# From decorators/heart.cpp and dizzy.cpp.
def test_the_heart_swings_every_half_second() -> None:
    avatar = Avatar()
    avatar.show_affection(2.0)
    hearts = [avatar.frame(t, False)["decorations"]["heart"] for t in (0.0, 0.49, 0.51, 0.99, 1.01, 1.99, 2.01)]
    assert hearts == [150, 150, 200, 200, 150, 200, None]


def test_the_spirals_turn_30_degrees_every_300_ms() -> None:
    avatar = Avatar()
    avatar.dizzy = True
    turns = [avatar.frame(t, False)["decorations"]["dizzy"] for t in (1.0, 1.29, 1.31, 1.59, 1.61, 4.59, 4.61)]
    assert turns == [0, 0, -300, -300, -600, -3300, 0]


# From modifiers/idle_expression.h.
@pytest.mark.parametrize("numbers, ranges, eyes, mouth", [
    ((69, 20, -15, 10), [(-20, 20), (-15, 15), (0, 10)], (20, -15, 30), (0, 10, 7, 55)),
    ((70, -30), [(-30, 30)], (5, 5, 30), (5, 5, -30, 55)),
    ((79, 30), [(-30, 30)], (5, 5, 30), (5, 5, 30, 55)),
    ((80,), [], (0, 0, 0), (0, 0, 0, 0)),
])
def test_each_small_change_of_the_idle_face(numbers, ranges, eyes, mouth) -> None:
    avatar = Avatar(dice := Dice(2000, *numbers, 6000, 100, 2000, 100))
    for part in (avatar.left_eye, avatar.right_eye):
        part.set(x=5, y=5, size=30)
    avatar.mouth.set(x=5, y=5, rotation=7, weight=55)

    def look(t: float) -> tuple[tuple, tuple]:
        frame = avatar.frame(t, False)
        left, right, m = frame["left_eye"], frame["right_eye"], frame["mouth"]
        assert left == right
        return (left["x"], left["y"], left["size"]), (m["x"], m["y"], m["rotation"], m["weight"])

    # The time before it breathes for the first time.
    before = (5, 5, 30), (5, 5, 7, 55)
    assert look(0.0) == look(0.49) == before
    assert look(0.51) == (eyes, mouth)
    assert dice.ranges == [(2000, 6000), (0, 100), *ranges]
    count = len(dice.ranges)
    look(2.5)
    assert len(dice.ranges) == count  # the next one comes 2 s after the first, then 6 s
    look(2.52)
    assert len(dice.ranges) == count + 2
    look(8.5)
    assert len(dice.ranges) == count + 2
    look(8.53)
    assert len(dice.ranges) == count + 4


def test_a_blink_that_was_due_while_dizzy_comes_right_after() -> None:
    avatar = Avatar()
    weights = []
    for t, dizzy in ((0.0, False), (1.0, True), (6.0, True), (6.1, False), (6.31, False)):
        avatar.dizzy = dizzy
        weights.append(avatar.frame(t, False, attentive=True)["left_eye"]["weight"])
    assert weights == [100, 100, 100, 25, 100]


def test_a_frozen_face_keeps_the_offset_of_the_breath() -> None:
    avatar = Avatar()
    for t in (0.0, 0.7):
        avatar.frame(t, False, attentive=True)
    avatar.freeze()
    # Later breathing moves it from there.
    heights = [avatar.frame(t, False, attentive=True)["mouth"]["y"] for t in (5.0, 5.7)]
    assert heights == [8, 16]


def _eyes(avatar: Avatar, *times: float, idle: bool = True) -> list[int]:
    return [avatar.frame(t, False, idle, attentive=True)["left_eye"]["weight"] for t in times]


def test_each_change_comes_at_its_time_and_not_after_it() -> None:
    avatar = Avatar(Dice(4000, 80))
    avatar.show_affection(2.0)
    hearts = [avatar.frame(t, False, attentive=True)["decorations"]["heart"] for t in (0.0, 1.5, 2.0)]
    assert hearts == [150, 200, None]
    assert _eyes(Avatar(), 0.0, 5.0, 5.2) == [100, 100, 25]
    avatar = Avatar(dice := Dice(4000, 80))
    for t, asked in ((0.0, 0), (0.25, 0), (0.5, 2)):
        avatar.frame(t, False)
        assert len(dice.ranges) == asked


def test_blinks_are_at_least_5_2_seconds_apart(monkeypatch) -> None:
    chance = random.Random(1)
    monkeypatch.setattr(chance, "uniform", lambda _low, high: high)
    avatar = Avatar(chance)
    # Closed at 5.2, open at 5.4, and closed again 5.7 s later.
    assert _eyes(avatar, 0.0, 5.21, 5.42, 11.1, 11.13) == [100, 25, 100, 100, 25]


def test_the_heart_and_the_spirals_begin_again_each_time() -> None:
    avatar = Avatar()
    avatar.frame(0.0, False)
    avatar.show_affection(2.0)
    hearts = [avatar.frame(t, False)["decorations"]["heart"] for t in (0.75, 1.2, 1.3)]
    assert hearts == [150, 150, 200]
    turns = []
    for t, dizzy in ((5.0, True), (5.4, True), (6.0, False), (7.0, True), (7.4, True)):
        avatar.dizzy = dizzy
        decorations = avatar.frame(t, False)["decorations"]
        turns.append(decorations["dizzy"])
        assert decorations["blush"] == dizzy  # also without a heart
    assert turns == [0, -300, None, 0, -300]


def test_a_position_out_of_range_stays_until_it_breathes() -> None:
    avatar = Avatar()
    avatar.left_eye.set(x=300)
    xs = [avatar.frame(t, False, attentive=True)["left_eye"]["x"] for t in (0.0, 0.5, 0.7)]
    assert xs == [300, 300, 100]


def test_breath_and_blinks_begin_again_after_a_pause() -> None:
    avatar = Avatar()
    # The pause opens closed eyes, and takes the breath back.
    assert _eyes(avatar, 0.0, 5.25) == [100, 25]
    paused = avatar.frame(5.3, False, idle=False)
    assert (paused["left_eye"]["weight"], paused["mouth"]["y"]) == (100, 0)
    heights = [avatar.frame(t, False, attentive=True)["mouth"]["y"] for t in (8.0, 8.5, 8.7)]
    assert heights == [0, 0, 8]
    assert _eyes(avatar, 13.1, 13.25) == [100, 25]


def test_a_frozen_face_keeps_its_eyes_closed() -> None:
    avatar = Avatar()
    assert _eyes(avatar, 0.0, 5.25) == [100, 25]
    avatar.freeze()
    assert _eyes(avatar, 5.5, idle=False) == [25]
    assert _eyes(avatar, 6.0, 11.1, 11.25, 11.5) == [25] * 4  # it blinks between closed and closed


def test_speech_puts_off_the_next_change_of_the_idle_face() -> None:
    avatar = Avatar(dice := Dice(2000, 80, 2000, 80))
    for t, speaking in ((0.0, False), (0.51, False), (1.0, True), (5.0, False), (5.49, False)):
        avatar.frame(t, speaking)
    assert len(dice.ranges) == 2
    avatar.frame(5.51, False)
    assert len(dice.ranges) == 4


def test_each_speech_begins_with_the_mouth_closed_and_opens_it_first() -> None:
    avatar = Avatar(dice := Dice(60, 70, 10))
    weights = [
        avatar.frame(t, speaking, idle=False)["mouth"]["weight"]
        for t, speaking in ((0.0, True), (0.2, True), (0.3, False), (9.0, True), (9.1, True), (9.2, True), (9.4, True))
    ]
    assert weights == [0, 60, 0, 0, 0, 70, 10]
    assert dice.ranges == [(40, 80), (40, 80), (0, 20)]
