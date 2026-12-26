"""Reminders as kept by the official M5Stack StackChan firmware.

Times are in seconds of simulation time. A reminder that is due opens a notice on
the device's screen, which stays until its OK button is pressed. Notices stack:
the newest is on top.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Reminder:
    id: int
    due: float
    duration_ms: int
    message: str
    repeat: bool


class Reminders:
    def __init__(self) -> None:
        self.active: list[Reminder] = []
        self.notices: list[str] = []
        self._next_id = 1

    def create(self, t: float, seconds: int, message: str, repeat: bool) -> int:
        reminder = Reminder(
            self._next_id, t + seconds, seconds * 1000, message, repeat
        )
        self._next_id += 1
        self.active.append(reminder)
        return reminder.id

    def stop(self, reminder_id: int) -> None:
        self.active = [r for r in self.active if r.id != reminder_id]

    def update(self, t: float) -> bool:
        """Show the reminders that are due; return whether there are any."""
        before = len(self.notices)
        for reminder in [r for r in self.active if t >= r.due]:
            self.notices.append(reminder.message)
            if reminder.repeat:
                reminder.due = t + reminder.duration_ms / 1000
            else:
                self.active.remove(reminder)
        return len(self.notices) > before

    def dismiss(self) -> None:
        """Press OK on the top notice."""
        if self.notices:
            self.notices.pop()
