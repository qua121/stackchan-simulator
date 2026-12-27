"""Opens one of the official product's apps that are controlled by radio."""

from __future__ import annotations

from collections.abc import Iterable

from . import contract
from .m5stack_radio import DanceApp, EspNowApp, RadioApp
from .m5stack_setup import SetupApp
from .simloop import SimLoop


def create_app(
    sim: SimLoop,
    name: str,
    *,
    role: str,
    channel: int,
    robot_id: int,
    networks: Iterable[tuple],
) -> RadioApp:
    """The app called ``name``, one of ``contract.PRODUCT_APPS``."""
    if name == contract.APP_ESPNOW:
        return EspNowApp(sim, role, channel, robot_id)
    if name == contract.APP_DANCE:
        return DanceApp(sim)
    if name == contract.APP_SETUP:
        return SetupApp(sim, networks)
    raise ValueError(f"unknown app: {name!r}")
