"""Tests for the commands that the product's ways in share (web/m5stack_control.py)."""

from __future__ import annotations

import pytest

from stackchan_sim.web.m5stack_control import read_json


def test_ten_levels_of_nesting_are_read_and_not_more() -> None:
    assert read_json(b"[" * 10 + b"]" * 10) == [[[[[[[[[[]]]]]]]]]]
    with pytest.raises(ValueError, match="TooDeep"):
        read_json(b"[" * 11 + b"]" * 11)
