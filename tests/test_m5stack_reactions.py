"""Tests for the product's reactions to touch and shaking (m5stack_reactions.py)."""

from __future__ import annotations

import math
import time
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from stackchan_sim.m5stack_reactions import TouchGesture
from stackchan_sim.web import contract
from stackchan_sim.web.server import _dispatch, create_app
from stackchan_sim.web.simloop import SimLoop

NEUTRAL, HAPPY = 0, 1


async def _noop(_msg: dict) -> None:
    return None


@pytest.fixture
def sim() -> SimLoop:
    return SimLoop(_noop, profile="m5stack")


def _run(sim: SimLoop, seconds: float) -> dict:
    end = sim._t + seconds
    while sim._t < end:
        frame = sim._tick(8)
    return frame


def _wait_for(condition: Callable[[], bool]) -> None:
    end = time.perf_counter() + 5.0
    while not condition():
        assert time.perf_counter() < end, "timed out"
        time.sleep(0.01)


def _stroke(sim: SimLoop) -> dict:
    for intensity in ([3, 0, 0], [0, 3, 0], [0, 0, 3]):
        _dispatch(sim, {"type": contract.MSG_TOUCH, "intensity": intensity})
        frame = _run(sim, 0.1)
    return frame


def test_swipe_is_recognised_once_per_touch() -> None:
    gesture = TouchGesture()
    samples = [(0, 0, 0), (3, 0, 0), (2, 1, 0), (1, 2, 0), (0, 0, 3), (3, 0, 0), (0, 0, 0)]
    results = [gesture.update(sample) for sample in samples]
    assert results == [None, None, None, "swipe", None, None, "release"]
    assert [gesture.update(s) for s in ((0, 2, 0), (0, 0, 0))] == [None, "release"]


def test_stroking_makes_it_happy_until_a_while_after_letting_go(sim) -> None:
    sim.set_expression(4)
    before = sim.head_angles()
    frame = _stroke(sim)
    assert frame["expression"] == HAPPY
    decorations = frame["avatar"]["decorations"]
    assert decorations["heart"] in (150, 200) and decorations["blush"]
    frame = _run(sim, 4.0)  # still touched
    assert frame["expression"] == HAPPY
    assert frame["avatar"]["decorations"]["heart"] is None
    sim.touch([0, 0, 0])
    assert _run(sim, 2.8)["expression"] == HAPPY
    assert _run(sim, 0.5)["expression"] == 4
    _run(sim, 2.0)
    # It returns to the angles it measured, which sag a little below the target.
    assert all(abs(a - b) <= 12 for a, b in zip(sim.head_angles(), before))


def test_stroking_moves_the_head(sim) -> None:
    before = sim.head_angles()
    _stroke(sim)
    _run(sim, 1.5)
    assert max(abs(a - b) for a, b in zip(sim.head_angles(), before)) > 30


def test_shaking_makes_it_dizzy_and_face_forward(sim) -> None:
    sim.avatar._next_idle_change = math.inf  # it could twist the mouth right afterwards
    sim.set_target(0.5, 0.8)
    _run(sim, 1.5)
    _dispatch(sim, {"type": contract.MSG_SHAKE})
    frame = _run(sim, 0.1)
    assert frame["avatar"]["decorations"]["dizzy"] == 0
    assert frame["avatar"]["mouth"]["weight"] == 65
    assert _run(sim, 0.4)["avatar"]["decorations"]["dizzy"] == -300
    frame = _run(sim, 3.1)
    yaw, pitch = sim.head_angles()
    assert abs(yaw) <= 4 and abs(pitch - 30) <= 4  # pitch 0 is below the limit
    frame = _run(sim, 0.6)
    assert frame["avatar"]["decorations"] == {"heart": None, "blush": False, "dizzy": None}
    assert (frame["avatar"]["mouth"]["weight"], frame["avatar"]["mouth"]["rotation"]) == (0, 0)


def test_idle_mode_goes_on_after_a_reaction(sim) -> None:
    sim.set_mode(contract.MODE_IDLE)
    home = (sim.manual_pan, sim.manual_tilt)
    _run(sim, 1.0)
    sim.shake()
    _run(sim, 3.0)
    assert abs(sim.head_angles()[0]) <= 4
    _run(sim, 8)
    assert abs(sim.head_angles()[0]) > 4 or abs(sim.head_angles()[1] - 30) > 4
    assert sim.mode == contract.MODE_IDLE
    assert (sim.manual_pan, sim.manual_tilt) == home


def test_no_reaction_elsewhere(sim) -> None:
    sim.agent_screen = False
    sim.shake()
    assert _stroke(sim)["expression"] == NEUTRAL
    other = SimLoop(_noop)
    other.shake()
    assert _stroke(other)["expression"] == NEUTRAL


def test_switching_profile_ends_the_reaction(sim) -> None:
    _stroke(sim)
    sim.shake()
    _run(sim, 0.1)
    sim.set_profile("report")
    assert sim.expression == NEUTRAL
    assert not sim.avatar.dizzy


@pytest.mark.parametrize("intensity", [[], [1, 2], [0, 0, 4], [0, 0, -1], [0, 0, 1.5], ["a"] * 3])
def test_invalid_touch_is_rejected(sim, intensity) -> None:
    with pytest.raises(ValueError):
        sim.touch(intensity)


def test_head_reacts_in_gaze_mode_picked_during_a_move(sim) -> None:
    sim.set_target(0.5, 0.8)
    _run(sim, 0.1)
    sim.set_mode(contract.MODE_GAZE)
    _stroke(sim)
    assert sim._reacting


def test_end_of_speech_during_a_stroke_keeps_the_neutral_face(sim) -> None:
    seconds = sim.speak("こんにちは")
    _stroke(sim)
    _run(sim, seconds)
    assert sim.expression == NEUTRAL
    sim.touch([0, 0, 0])
    _run(sim, 3.5)
    assert sim.expression == NEUTRAL


def test_head_stays_still_while_dizzy_when_the_mode_changes(sim) -> None:
    sim.shake()
    _run(sim, 1.5)
    sim.set_mode(contract.MODE_IDLE)
    for _ in range(4):
        _run(sim, 0.5)
        assert abs(sim.head_angles()[0]) <= 4
    _run(sim, 1.5)
    assert not sim._reacting


def test_playback_ends_the_reaction(sim) -> None:
    sim.rec_start()
    _run(sim, 0.2)
    sim.rec_stop()
    sim.shake()
    _run(sim, 0.1)
    sim.play()
    assert sim._tick(8)["avatar"]["decorations"]["dizzy"] is None


def test_closing_another_page_keeps_the_touch() -> None:
    with TestClient(create_app()) as client:
        loop = client.app.state.sim
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "touch", "intensity": [0, 3, 0]})
            _wait_for(lambda: loop._reactions.intensity == (0, 3, 0))
            with client.websocket_connect("/ws") as other:
                other.receive_json()
            time.sleep(0.1)
            assert loop._reactions.intensity == (0, 3, 0)
        _wait_for(lambda: loop._reactions.intensity == (0, 0, 0))
