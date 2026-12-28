"""Tests for the commands that the product's ways in share (web/m5stack_control.py)."""

from __future__ import annotations

import pytest

from stackchan_sim.web import contract
from stackchan_sim.web.m5stack_control import Control, parse_color, read_json
from stackchan_sim.web.simloop import SimLoop


def test_ten_levels_of_nesting_are_read_and_not_more() -> None:
    assert read_json(b"[" * 10 + b"]" * 10) == [[[[[[[[[[]]]]]]]]]]
    with pytest.raises(ValueError, match="TooDeep"):
        read_json(b"[" * 11 + b"]" * 11)


@pytest.fixture
def control() -> Control:
    async def nobody(_message: dict) -> None:
        return None

    control = Control(SimLoop(nobody, profile="m5stack"), lambda: control.changes.append(control._sim.mode))
    control.changes = []
    return control


def test_a_color_without_its_sign_is_off() -> None:
    assert parse_color("1102030") == (0, 0, 0)


def test_the_pitch_cannot_turn_on_and_on(control: Control) -> None:
    control.move_head({"pitchServo": {"rotate": 500}})
    assert control._sim._motion.yaw._rotation == control._sim._motion.pitch._rotation == 0
    control.move_head({"yawServo": {"rotate": 500}})
    assert control._sim._motion.yaw._rotation > 0 == control._sim._motion.pitch._rotation


@pytest.mark.parametrize("command", [{"rotate": 500}, {"angle": 100}])
def test_only_what_ends_another_mode_is_told(control: Control, command: dict) -> None:
    control.move_head({"yawServo": command})
    assert control.changes == []
    control._sim.set_mode(contract.MODE_IDLE)
    control.move_head({"yawServo": command})
    assert control.changes == [contract.MODE_MANUAL]


@pytest.mark.parametrize("value, used", [(-5, 0.0), (50, 50.0), (10**6, 10_000.0)])
def test_a_spring_stays_within_what_can_be_computed(control: Control, value, used) -> None:
    control.move_head({"yawServo": {"angle": 100, "spring": {"stiffness": value, "damping": value}}})
    assert control._sim._motion.yaw._spring.options == (used, used)


def test_a_color_that_is_no_text_leaves_the_leds(control: Control) -> None:
    control.light({"leftRgbDuration": 0, "leftRgbColor": "#102030"})
    control._sim._tick(8)
    assert control._sim.leds[0] == (16, 32, 48)
    control.light({"leftRgbColor": 5, "rightRgbColor": None})
    for _ in range(100):
        control._sim._tick(8)
    assert control._sim.leds[0] == (16, 32, 48)


def test_the_first_movement_starts_at_the_measured_angle(control: Control) -> None:
    assert control.sync_angle
