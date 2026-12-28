"""Tests for the servos of the official product (m5stack_motion.py)."""

from __future__ import annotations

import pytest

from stackchan_sim import params
from stackchan_sim.m5stack_motion import (
    BUSY_PERIOD_S,
    UPDATE_PERIOD_S,
    AxisMotion,
    HeadMotion,
    rotation_share,
    spring_for_speed,
)

STEP = 1 / 0.32  # 0.1 deg; a servo step is 5/16 deg


def _pitch(goal: int, spring: tuple[float, float] = (170.0, 26.0)) -> AxisMotion:
    axis = AxisMotion(0, 0, 900, gives_up=True)
    axis.move(goal, 0, spring)
    return axis


def _gives_up_after(axis: AxisMotion, held_at, updates: int = 200) -> int | None:
    """The number of updates until it does; ``held_at(i)`` is where the hand holds it."""
    limits = axis.limits
    for i in range(1, updates + 1):
        axis.hold(held_at(i))
        axis.update()
        if axis.limits != limits:
            return i
    return None


def test_commands_are_whole_servo_steps() -> None:
    assert [AxisMotion(angle, 0, 900).command for angle in (0, 3, 4, 10, 900)] == [
        0, 0, STEP, 3 * STEP, 288 * STEP,
    ]


# From hal_servo.cpp: it looks every 50 ms, and an update comes every 20 ms. The first
# look only remembers where the servo is, and the next two have to find it there.
def test_a_held_pitch_gives_up_at_the_third_look() -> None:
    axis = _pitch(700)
    assert _gives_up_after(axis, lambda _: 100) == 9
    assert axis.limits == (0, 100)
    axis.update()
    assert axis.command == 100 and axis.done


def test_a_pitch_held_on_its_way_down_does_not_go_lower_any_more() -> None:
    axis = AxisMotion(700, 0, 900, gives_up=True)
    axis.move(0, 700)
    assert _gives_up_after(axis, lambda _: 600) is not None
    assert axis.limits == (600, 900)


def test_yaw_does_not_give_up() -> None:
    axis = AxisMotion(0, -1280, 1280)
    axis.move(700, 0)
    assert _gives_up_after(axis, lambda _: 100) is None


@pytest.mark.parametrize("goal, gives_up", [(24, False), (27, True), (30, True)])  # 7 to 9 steps
def test_a_hand_near_the_goal_is_not_noticed(goal: int, gives_up: bool) -> None:
    slow = spring_for_speed(0)
    assert (_gives_up_after(_pitch(goal, slow), lambda _: 0) is not None) == gives_up


@pytest.mark.parametrize("steps, gives_up", [(1, True), (2, False)])  # between two looks
def test_a_hand_that_moves_is_not_noticed(steps: int, gives_up: bool) -> None:
    after = _gives_up_after(_pitch(800), lambda i: i // 3 * steps * STEP, updates=24)
    assert (after is not None) == gives_up


def test_a_short_touch_is_not_noticed() -> None:
    assert _gives_up_after(_pitch(700), lambda i: 100 if i < 9 else None) is None


# From hal_servo.cpp: whole steps of 1023, and then a share of them.
@pytest.mark.parametrize("velocity, steps", [
    (0, 0), (1, 1), (500, 511), (1000, 1023), (1001, 1023), (-500, -511), (-2000, -1023),
])
def test_the_share_of_the_greatest_speed(velocity: int, steps: int) -> None:
    assert rotation_share(velocity) == steps / 1023


# From hal.cpp: 100 ms more before each update while the AI screen is busy.
def test_the_head_moves_at_a_sixth_of_the_speed_while_the_agent_is_busy() -> None:
    angles = []
    for busy, seconds in ((False, 0.2), (True, 1.2)):
        head = HeadMotion(0.0, 0.0, 0.5, params.M5STACK_LIMITS)
        if busy:
            head.period_s = BUSY_PERIOD_S
        head.yaw.move(900, 0)
        angles.append(head.target(seconds - 0.01))
    assert angles[0] == angles[1] != (0.0, 0.5)
    assert (UPDATE_PERIOD_S, BUSY_PERIOD_S) == (0.02, 0.12)


def _update(axis: AxisMotion, updates: int) -> float:
    for _ in range(updates):
        axis.update()
    return axis.command


def test_after_giving_up_it_stays_at_the_step_where_it_is_held() -> None:
    axis = _pitch(700)
    assert _gives_up_after(axis, lambda _: 103 * STEP) is not None
    assert axis.limits == (0, 321)
    # The angle of that step has no decimals, and as the next command it is a step lower.
    assert [axis.command, _update(axis, 1), _update(axis, 5)] == [103 * STEP, 102 * STEP, 102 * STEP]


# From hal_servo.cpp: _runtime_raw_pos_limit counts for each command, not only for goals.
@pytest.mark.parametrize("start, goal, held", [(0, 700, 300), (900, 200, 600)])
def test_a_spring_does_not_swing_beyond_where_it_was_held(start: int, goal: int, held: int) -> None:
    axis = AxisMotion(start, 0, 900, gives_up=True)
    axis.move(goal, start)
    assert _gives_up_after(axis, lambda _: held) is not None
    stop = AxisMotion(held, 0, 900).command
    axis.hold(None)
    axis.move(450 - (450 - start) // 2, held)
    _update(axis, 200)
    axis.move(goal, None, (100, 1))  # it swings far
    commands = [_update(axis, 1) for _ in range(300)]
    assert (max if goal > start else min)(commands) == stop
    other = AxisMotion(start, 0, 900, gives_up=True)
    other.keep_limits(axis)
    assert other.limits == axis.limits
    other.move(goal, None, (100, 1))
    commands = [_update(other, 1) for _ in range(300)]
    assert (max if goal > start else min)(commands) == stop


def test_a_move_ends_at_the_goal() -> None:
    for current, goal in ((0, 900), (100.9, 100), (800, 3)):
        axis = AxisMotion(current, 0, 900)
        axis.move(goal, current)
        assert _update(axis, 300) == AxisMotion(goal, 0, 900).command


def test_a_rotation_during_a_move_has_no_effect() -> None:
    axis = AxisMotion(0, 0, 900)
    axis.move(500, 0)
    axis.rotate(100)
    assert _update(axis, 300) == _update(axis, 10) == AxisMotion(500, 0, 900).command
    axis.rotate(100)
    assert _update(axis, 50) == pytest.approx(AxisMotion(500, 0, 900).command + 100)


def test_a_hand_turns_only_a_servo_at_rest() -> None:
    axis = AxisMotion(0, 0, 900)
    axis.hold(50)
    assert axis.command == 50
    axis.move(500, 0)
    for updates in (0, 5):
        before = _update(axis, updates)
        axis.hold(80)
        assert axis.command == before
    while not axis.done:  # the goal itself is still to be commanded
        axis.update()
    before = axis.command
    axis.hold(80)
    assert axis.command == before
    axis.update()
    axis.hold(80)
    assert axis.command == 80
    axis.hold(None)
    assert axis.command == 80
    axis.rotate(100)
    axis.hold(200)
    assert axis.command == 80


def test_looks_near_the_goal_start_the_count_again() -> None:
    axis = _pitch(700)
    assert _gives_up_after(axis, lambda _: 0, updates=6) is None
    axis.move(20, 0)
    assert _gives_up_after(axis, lambda _: 0, updates=6) is None
    axis.move(700, 0)
    assert _gives_up_after(axis, lambda _: 0) == 9


def test_pulling_the_other_way_starts_the_count_again() -> None:
    axis = _pitch(700)
    assert _gives_up_after(axis, lambda _: 300, updates=6) is None
    axis.move(0, 300)
    assert _gives_up_after(axis, lambda _: 300) == 9
    assert axis.limits == (300, 900)


# From handle_stall: the angle where it is held counts only within the limits of a goal.
@pytest.mark.parametrize("start, goal, held, limits", [
    (100, 30, 0, (30, 30)), (800, 870, 900, (870, 870)),
])
def test_giving_up_outside_the_limits(start, goal, held, limits) -> None:
    axis = AxisMotion(start, 30, 870, gives_up=True)
    axis.move(goal, start)
    assert _gives_up_after(axis, lambda _: held) is not None
    assert axis.limits == limits


def test_a_speed_below_0_counts_as_0() -> None:
    assert spring_for_speed(-500) == spring_for_speed(0) == (10.0, pytest.approx(40**0.5))


def test_the_head_is_done_when_both_servos_are() -> None:
    head = HeadMotion(0.0, 0.0, 0.5, params.M5STACK_LIMITS)
    assert head.done
    for axis in (head.yaw, head.pitch):
        axis.move(300, 0)
        head.target(0.1)
        assert not head.done
        while not axis.done:
            axis.update()
        assert head.done


def test_letting_go_starts_the_count_again() -> None:
    axis = _pitch(700)
    assert _gives_up_after(axis, lambda _: 300, updates=6) is None
    assert _gives_up_after(axis, lambda _: None, updates=3) is None
    assert _gives_up_after(axis, lambda _: 300) == 9
