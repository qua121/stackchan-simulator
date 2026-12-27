"""Tests for the real-time simulation loop (web/simloop.py)."""

from __future__ import annotations

import asyncio
import math
import time

import pytest

from stackchan_sim.web import contract
from stackchan_sim.web.listening import run_precisely
from stackchan_sim.web.simloop import SimLoop


async def _noop(_msg: dict) -> None:
    return None


@pytest.mark.parametrize("mode", [contract.MODE_MANUAL, contract.MODE_GAZE])
def test_slew_time_follows_servo_speed(mode: str) -> None:
    """A large pan takes about as long as the servo's no-load speed allows."""
    sim = SimLoop(_noop)
    substeps = round(1.0 / contract.TELEMETRY_HZ / sim._robot.dt)
    goal = math.radians(120.0)
    sim.set_mode(mode)
    sim.set_target(goal, sim.manual_tilt)
    sim.set_gaze(math.cos(goal), -math.sin(goal), 0.1)  # azimuth = -pan

    start = sim._t
    command = sim._controller._cmd[0]
    max_step = sim._controller.max_speed * substeps * sim._robot.dt
    while abs(sim._robot.pan - goal) > math.radians(2.0):
        sim._tick(substeps)
        assert abs(sim._controller._cmd[0] - command) <= max_step + 1e-9
        command = sim._controller._cmd[0]
        assert sim._t - start < 2.0, "head is too slow"

    ideal = goal / sim._controller.max_speed
    # The head lags its command a little, but never beats the speed limit much.
    assert 0.9 * ideal <= sim._t - start <= ideal + 0.2


def test_speech_is_happy_then_neutral() -> None:
    sim = SimLoop(_noop)
    sim.set_expression(5)
    sim.speak("こんにちは")
    frame = sim._tick(8)
    assert (frame["expression"], frame["speaking"]) == (1, True)
    assert frame["speech_text"] == "こんにちは"
    while sim.speaking:
        frame = sim._tick(8)
    assert (frame["expression"], frame["mouth_open"]) == (0, 0.0)
    assert (frame["speaking"], frame["speech_text"]) == (False, "")


def test_thinking_bubble_is_not_speech() -> None:
    sim = SimLoop(_noop)
    sim.speak("話の途中")  # interrupted by the microphone
    sim.show_face("doubt", "考え中…")
    frame = sim._tick(8)
    assert (frame["speaking"], frame["mouth_open"]) == (False, 0.0)
    assert (frame["expression"], frame["speech_text"]) == (3, "考え中…")


def _playback(sim: SimLoop) -> list[int]:
    sim.play()
    shown = []
    while sim.rec_state == contract.REC_PLAYING:
        shown.append(sim._tick(8)["frame_idx"])
    return shown


def test_recording_can_be_played_again() -> None:
    sim = SimLoop(_noop)
    sim.rec_start()
    for _ in range(10):
        sim._tick(8)
    sim.rec_stop()
    assert _playback(sim) == _playback(sim) == list(range(10))


def test_robot_goes_on_during_playback() -> None:
    sim = SimLoop(_noop)
    sim.rec_start()
    recorded = [sim._tick(8)["pan"] for _ in range(120)]
    sim.rec_stop()
    sim.set_target(0.5, None)
    sim.speak("あ")  # 0.6 s of the 1.9 s
    reminder = sim.create_reminder(1, "お茶", False)
    sim.play()
    assert [sim._tick(8)["pan"] for _ in range(120)] == recorded
    assert reminder and not sim.speaking and sim.reminders.notices == ["お茶"]
    assert abs(sim.head_pose()[0] - 0.5) < 0.02


def test_fast_playback_still_shows_the_last_frame() -> None:
    frames: list[dict] = []

    async def scenario() -> None:
        async def keep(message: dict) -> None:
            frames.append(message)

        sim = SimLoop(keep, speed=7)
        sim.rec_start()
        for _ in range(10):
            sim._tick(1)
        sim.rec_stop()
        sim.play()
        task = asyncio.create_task(sim.run())
        while sim.rec_state == contract.REC_PLAYING:
            await asyncio.sleep(0.005)
        task.cancel()

    run_precisely(scenario())
    assert 9 in [frame.get("frame_idx") for frame in frames]


@pytest.mark.parametrize("speed", [1, 5])
def test_simulation_keeps_up_with_real_time(speed: int) -> None:
    """The time spent on each frame does not slow the simulation down."""

    async def slow_broadcast(_msg: dict) -> None:
        await asyncio.sleep(0.005)

    async def measure() -> float:
        sim = SimLoop(slow_broadcast, speed=speed)
        task = asyncio.create_task(sim.run())
        await asyncio.sleep(0.1)
        simulated, real = sim._t, time.perf_counter()
        await asyncio.sleep(1.0)
        pace = (sim._t - simulated) / (time.perf_counter() - real)
        sim.stop()
        await task
        return pace

    assert run_precisely(measure()) == pytest.approx(speed, rel=0.04)


def test_product_sleeps_on_battery_until_it_is_charged() -> None:
    sim = SimLoop(_noop, profile="m5stack")

    def wait(seconds: float) -> str:
        sim._t += seconds  # nothing else happens meanwhile
        return sim._tick(8)["speech_text"]

    assert wait(299.0) == ""
    assert wait(1.0) == "Zzz…"
    assert contract.EXPRESSION_BY_INDEX[sim.expression] == "sleepy"
    sim.set_battery(50, charging=True)
    assert wait(0.0) == ""
    assert contract.EXPRESSION_BY_INDEX[sim.expression] == "neutral"
    assert wait(400.0) == ""
    sim.set_battery(50, charging=False)
    assert wait(299.0) == ""
    assert wait(1.0) == "Zzz…"
    sim.reset()
    assert wait(299.0) == ""


def test_only_the_idle_product_sleeps() -> None:
    other = SimLoop(_noop)
    remote = SimLoop(_noop, profile="m5stack")
    remote.agent_screen = False
    talking = SimLoop(_noop, profile="m5stack")
    talking.conversation = contract.CONVERSATION_LISTENING
    for sim in (other, remote, talking):
        sim._t += 400.0
        assert sim._tick(8)["speech_text"] == ""


def test_a_paused_recording_shows_its_head_until_the_head_is_used() -> None:
    sim = SimLoop(_noop)
    sim.rec_start()
    sim.set_target(0.5, None)
    recorded = [sim._tick(8)["pan"] for _ in range(60)]
    sim.rec_stop()
    sim.set_target(-0.5, None)
    for _ in range(120):
        sim._tick(8)

    sim.seek(10)
    sim.speak("やあ")
    frames = [sim._tick(8) for _ in range(3)]
    assert {(f["frame_idx"], f["pan"]) for f in frames} == {(10, recorded[10])}
    assert frames[-1]["speech_text"] == "やあ"  # what other programs do stays visible
    sim.play()
    for _ in range(80):
        frame = sim._tick(8)
    assert (frame["rec_state"], frame["frame_idx"], frame["pan"]) == ("paused", 59, recorded[-1])

    uses = (
        lambda: sim.set_target(None, 0.5),
        lambda: sim.set_mode("idle"),
        lambda: sim.set_gaze(0.3, 0, 0.1),
        sim.reset,
        sim.rec_stop,
    )
    for use in uses:
        sim.seek(10)
        use()
        assert sim._tick(8)["rec_state"] == "idle"


def test_telemetry_tells_the_targets_whoever_set_them() -> None:
    sim = SimLoop(_noop, profile="m5stack")
    sim.move_head(-600, 200, (170.0, 26.0))
    sim.set_gaze(0.1, 0.4, 0.2)
    frame = sim._tick(8)
    assert [round(math.degrees(a)) for a in frame["manual"]] == [60, 20]
    assert frame["gaze"] == [0.1, 0.4, 0.2]


def test_a_head_used_during_playback_is_shown_after_it() -> None:
    sim = SimLoop(_noop)
    sim.rec_start()
    for _ in range(20):
        sim._tick(8)
    uses = (
        lambda: sim.set_target(0.5, None),
        lambda: sim.fix_head(True),
        lambda: sim.set_servo("SG90"),
    )
    sim.rec_stop()
    for use in uses:
        sim.play()
        use()
        states = [sim._tick(8)["rec_state"] for _ in range(21)]
        assert states[18:] == ["playing", "playing", "idle"]
    sim.play()
    assert [sim._tick(8)["rec_state"] for _ in range(21)][-1] == "paused"


def test_telemetry_tells_where_a_hand_holds_the_head() -> None:
    sim = SimLoop(_noop, profile="m5stack")
    assert sim._tick(8)["hand"] is None
    sim.hold_head(0.5, None)
    assert sim._tick(8)["hand"] == [0.5, sim.manual_tilt]
    sim.reset()
    assert sim._tick(8)["hand"] is None
