"""The reactions of the product alone, without the robot. Expected: the official firmware
(``hal_head_touch.cpp``, ``modifiers/head_pet.h`` and ``modifiers/imu.h``)."""

from __future__ import annotations

import random

import pytest

from stackchan_sim.m5stack_avatar import Avatar
from stackchan_sim.m5stack_reactions import Reactions, TouchGesture

HAPPY = 1


class Body:
    def __init__(self) -> None:
        self.avatar = Avatar()
        self.expression = 4
        self.head_is_moving = False
        self.angles = 0, 100
        self.moves: list[tuple[int, int, int]] = []

    def set_expression(self, index: int) -> None:
        self.expression = index

    def head_angles(self) -> tuple[int, int]:
        return self.angles

    def react_with_head(self, yaw: int, pitch: int, speed: int) -> None:
        self.moves.append((yaw, pitch, speed))


class Robot:
    def __init__(self, seed: int = 1) -> None:
        self.body = Body()
        self.reactions = Reactions(self.body, HAPPY, random.Random(seed))
        self.t = 0.0

    def run(self, seconds: float) -> None:
        for _ in range(round(seconds * 100)):
            self.reactions.update(self.t)
            self.t = round(self.t + 0.01, 2)

    def stroke(self) -> None:
        for intensity in ((3, 0, 0), (0, 0, 3)):
            self.reactions.touch(intensity)
            self.run(0.06)

    def let_go(self) -> None:
        self.reactions.touch((0, 0, 0))
        self.run(0.06)

    @property
    def mouth(self) -> tuple[int, int]:
        return self.body.avatar.mouth.rotation, self.body.avatar.mouth.weight


@pytest.mark.parametrize("samples, result", [
    ([(3, 2, 0), (1, 3, 0)], None),  # -60 to -25
    ([(3, 3, 0), (3, 1, 1)], None),
    ([(1, 0, 0), (2, 1, 0), (1, 1, 0), (2, 3, 0)], "swipe"),  # -100 to -50
    ([(0, 3, 0), (0, 3, 2)], None),  # exactly 40 is too little
    ([(0, 3, 1), (0, 1, 2)], "swipe"),  # 41
    ([(1, 3, 3), (3, 3, 2)], None),  # 28 to -12, each without its decimals
    ([(0, 3, 0), (0, 2, 2)], "swipe"),
    ([(0, 3, 0), (2, 2, 0)], "swipe"),
    ([(0, 0, 1), (0, 0, 3)], None),
])
def test_how_far_a_swipe_goes(samples: list, result: str | None) -> None:
    gesture = TouchGesture()
    found = [gesture.update(sample) for sample in samples]
    assert (found[-1] or next((f for f in found if f), None)) == result
    assert gesture.update((0, 0, 0)) == "release"
    assert gesture.update((0, 0, 0)) is None
    assert [gesture.update(sample) for sample in ((3, 0, 0), (0, 0, 3))] == [None, "swipe"]


def test_a_touch_alone_does_nothing() -> None:
    robot = Robot()
    robot.reactions.touch((3, 0, 0))
    robot.run(1)
    robot.let_go()
    robot.run(4)
    assert not robot.reactions.active
    assert (robot.body.expression, robot.body.moves) == (4, [])


def test_the_moves_of_a_stroked_head() -> None:
    kinds = {"up": 0, "aside": 0, "far up": 0}
    ranges: dict[str, list] = {"yaw": [], "pitch": []}
    for seed in range(400):
        robot = Robot(seed)
        robot.stroke()
        ((yaw, pitch, speed),) = robot.body.moves
        assert 300 <= speed <= 500
        if abs(yaw) == 150:
            kinds["aside"] += 1
            assert 50 <= pitch <= 100
        elif yaw == 0 and pitch >= 350:
            kinds["far up"] += 1
            assert pitch <= 500
        else:
            kinds["up"] += 1
            ranges["yaw"].append(yaw)
            ranges["pitch"].append(pitch)
        if abs(yaw) == 150:
            ranges.setdefault("side", []).append(yaw)
    assert min(kinds.values()) > 80
    assert set(ranges["side"]) == {-150, 150}
    for name, least, most in (("yaw", -50, 50), ("pitch", 250, 350)):
        assert least <= min(ranges[name]) < least + 5 and most - 5 < max(ranges[name]) <= most


@pytest.mark.parametrize("angles, yaws, pitches", [
    ((500, 530), (450, 512), (480, 540)),
    ((-500, 10), (-512, -350), (0, 410)),
])
def test_a_stroked_head_stays_in_its_range(angles, yaws, pitches) -> None:
    moves = []
    for seed in range(40):
        robot = Robot(seed)
        robot.body.angles = angles
        robot.stroke()
        moves += robot.body.moves
    assert {min(abs(yaw), 512) == abs(yaw) for yaw, *_ in moves} == {True}
    assert yaws[1 if angles[0] > 0 else 0] in {yaw for yaw, *_ in moves}
    assert all(pitches[0] <= pitch <= pitches[1] for _, pitch, _ in moves)
    assert pitches[1 if angles[1] > 100 else 0] in {pitch for _, pitch, _ in moves}


def test_the_end_of_a_stroke() -> None:
    robot = Robot()
    robot.stroke()
    assert robot.reactions.active and not robot.reactions.dizzy
    robot.body.angles = 7, 7  # no longer those before
    robot.body.moves.clear()
    robot.let_go()
    robot.run(2)
    robot.stroke()  # again: the time starts anew, with the end of this one
    robot.run(4)
    assert robot.body.expression == HAPPY
    robot.let_go()
    robot.body.moves.clear()
    robot.body.set_expression(2)
    robot.run(2.8)
    assert robot.reactions.active and robot.body.moves == []
    robot.run(0.3)
    assert not robot.reactions.active
    assert (robot.body.expression, robot.body.moves) == (4, [(0, 100, 200)])


def test_a_moving_head_is_not_moved_by_a_stroke() -> None:
    robot = Robot()
    robot.body.head_is_moving = True
    robot.stroke()
    assert (robot.body.expression, robot.body.moves) == (HAPPY, [])


def test_shaking() -> None:
    robot = Robot()
    robot.reactions.shake()
    robot.run(0.01)
    assert robot.reactions.dizzy and robot.body.avatar.dizzy and robot.reactions.active
    assert robot.body.moves == [(0, 0, 300)]
    assert robot.mouth == (-25, 65)
    robot.run(0.6)
    assert robot.mouth == (25, 65)
    robot.stroke()  # makes it happy, but the head stays
    assert (robot.body.expression, len(robot.body.moves)) == (HAPPY, 1)
    robot.run(1.4)
    robot.reactions.shake()  # it lasts longer, and that is all
    robot.run(3.9)
    assert robot.reactions.dizzy and len(robot.body.moves) == 1
    robot.run(0.2)
    assert not robot.reactions.dizzy and not robot.body.avatar.dizzy
    assert robot.mouth == (0, 0)


def test_shaking_again_right_after_the_end() -> None:
    robot = Robot()
    robot.reactions.shake()
    robot.run(4.05)  # the mouth would have moved next at 4.2 s
    assert not robot.reactions.dizzy
    robot.reactions.shake()
    robot.run(0.1)
    assert robot.reactions.dizzy and robot.mouth == (0, 0)
    robot.run(0.1)
    assert robot.mouth[1] == 65


def test_stopping_everything() -> None:
    robot = Robot()
    robot.reactions.stop()
    assert robot.body.expression == 4
    robot.stroke()
    robot.reactions.shake()
    robot.run(0.05)
    robot.body.moves.clear()
    robot.reactions.shake()
    robot.reactions.stop()
    assert not robot.reactions.active and robot.mouth == (0, 0)
    assert (robot.body.expression, robot.body.moves) == (4, [])
    robot.let_go()
    assert not robot.reactions.active
    robot.run(4)
    assert not robot.reactions.active
    robot.stroke()
    robot.body.set_expression(2)
    robot.reactions.stop()
    assert robot.body.expression == 2  # someone else's


def test_the_expression_after_an_utterance() -> None:
    robot = Robot()
    robot.reactions.forget_expression(0)
    robot.stroke()
    robot.reactions.forget_expression(0)
    robot.let_go()
    robot.run(3.1)
    assert (robot.body.expression, robot.body.moves[-1]) == (0, (0, 100, 200))


# From hal_head_touch.cpp: the zones are read every 50 ms.
def test_a_finger_between_two_samples_is_not_noticed() -> None:
    robot = Robot()
    robot.reactions.touch((3, 0, 0))
    robot.run(0.06)
    robot.reactions.touch((0, 0, 3))
    robot.run(0.03)
    robot.reactions.touch((3, 0, 0))
    robot.run(0.06)
    assert not robot.reactions.active


def test_stopping_without_a_reaction_leaves_the_mouth() -> None:
    robot = Robot()
    robot.body.avatar.mouth.set(rotation=5, weight=40)
    robot.reactions.stop()
    assert robot.mouth == (5, 40)
