"""The reminders alone (web/reminders.py). Expected: the official firmware
(``apps/common/reminder/reminder.cpp``)."""

from __future__ import annotations

import pytest

from stackchan_sim.web.reminders import Reminders


def test_a_reminder_comes_once_when_its_time_has_come() -> None:
    reminders = Reminders()
    assert [reminders.create(10.0, 5, "お茶", False), reminders.create(10.0, 9, "薬", False)] == [1, 2]
    assert not reminders.update(14.9) and reminders.notices == []
    assert reminders.update(15.0) and reminders.notices == ["お茶"]
    assert [reminder.id for reminder in reminders.active] == [2]
    assert not reminders.update(16.0)


def test_a_repeated_reminder_counts_from_when_it_came() -> None:
    reminders = Reminders()
    reminders.create(0.0, 5, "お茶", True)
    came = [t for t in range(0, 30, 2) if reminders.update(t)]
    assert came == [6, 12, 18, 24]


def test_a_stopped_reminder_does_not_come() -> None:
    reminders = Reminders()
    first, second = (reminders.create(0.0, 1, name, True) for name in "ab")
    reminders.stop(first)
    reminders.stop(99)
    assert reminders.update(2.0) and reminders.notices == ["b"]
    reminders.stop(second)
    assert not reminders.update(9.0)
    assert reminders.create(9.0, 1, "c", False) == 3


@pytest.mark.parametrize("presses, left", [(0, ["a", "b"]), (1, ["a"]), (2, []), (3, [])])
def test_ok_closes_the_notice_on_top(presses: int, left: list[str]) -> None:
    reminders = Reminders()
    for name in "ab":
        reminders.create(0.0, 1, name, False)
    reminders.update(1.0)
    for _ in range(presses):
        reminders.dismiss()
    assert reminders.notices == left
