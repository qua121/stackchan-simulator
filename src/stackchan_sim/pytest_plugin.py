"""pytest fixtures, available in every project that has this package installed."""

from __future__ import annotations

import pytest


@pytest.fixture
def stackchan_options() -> dict:
    """Arguments of :class:`~stackchan_sim.emulator.Emulator`; override to change them."""
    return {}


@pytest.fixture
def stackchan(stackchan_options: dict):
    """A simulated Stack-chan, started afresh for each test."""
    from .emulator import Emulator  # slow to import; only for tests that use it

    with Emulator(**stackchan_options) as emulator:
        yield emulator
