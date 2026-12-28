"""Rules of the simulation loop (web/simloop.py), each on its own."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable

import numpy as np
import pytest
from virtual_time import run

from stackchan_sim import idle, params
from stackchan_sim.m5stack_motion import BUSY_PERIOD_S, spring_for_speed
from stackchan_sim.web import contract
from stackchan_sim.web.device_memory import DeviceMemory
from stackchan_sim.web.simloop import SimLoop

NEUTRAL, HAPPY, SLEEPY, DOUBT, SAD = range(5)
SPRING = (170.0, 26.0)


async def _noop(_msg: dict) -> None:
    return None


def _wait(sim: SimLoop, seconds: float) -> dict:
    """Let the time pass; returns the last frame."""
    end = sim.t + seconds - 1e-9
    while True:
        frame = sim._tick(4)
        if sim.t >= end:
            return frame


def _lasts(sim: SimLoop, condition: Callable[[], bool]) -> float:
    start = sim.t
    while condition():
        assert sim.t - start < 400
        sim._tick(4)
    return sim.t - start


def _degrees(sim: SimLoop) -> tuple[int, int]:
    return tuple(round(math.degrees(angle)) for angle in sim.head_pose())


@pytest.fixture
def sim() -> SimLoop:
    return SimLoop(_noop)


@pytest.fixture
def product() -> SimLoop:
    return SimLoop(_noop, profile="m5stack")


# -- the loop ---------------------------------------------------------------- #
class _Page:
    """Runs a simulation and keeps what the pages get."""

    def __init__(self, **options) -> None:
        self.messages: list[dict] = []
        self.fails = False
        self.sim = SimLoop(self._keep, **options)

    async def _keep(self, message: dict) -> None:
        if self.fails and message["type"] != contract.MSG_ERROR:
            raise RuntimeError("so nicht")
        self.messages.append(message)

    def got(self, kind: str) -> list[dict]:
        return [message for message in self.messages if message["type"] == kind]

    def during(self, seconds: float, act: Callable[[], object] = lambda: None) -> None:
        async def scenario() -> None:
            task = asyncio.create_task(self.sim.run())
            await asyncio.sleep(0.1)
            act()
            await asyncio.sleep(seconds)
            task.cancel()
            await task

        run(scenario())


@pytest.mark.parametrize("speed", [0, -1, 1.5])
def test_the_speed_is_a_whole_number_from_one(speed) -> None:
    with pytest.raises(ValueError, match="whole number"):
        SimLoop(_noop, speed=speed)


def test_a_frame_is_sent_sixty_times_a_second() -> None:
    page = _Page()
    page.during(1.0)
    assert len(page.got(contract.MSG_TELEMETRY)) == pytest.approx(66, abs=2)
    assert page.sim.t == pytest.approx(1.1, abs=0.03)


@pytest.mark.parametrize("speed", [1, 5])
def test_after_a_long_delay_it_lags_behind(speed) -> None:
    page = _Page(speed=speed)
    original = page._keep

    async def late(message: dict) -> None:
        await original(message)
        if len(page.messages) == 3:
            await asyncio.sleep(2.0)

    page.sim._broadcast = late
    page.during(3.0)
    # It goes on from there: of the two seconds it makes up for a quarter in all.
    assert page.sim.t == pytest.approx((3.1 - 2.0) * speed + 0.25, abs=0.03 * speed)


def test_time_too_short_for_a_step_is_not_lost(monkeypatch) -> None:
    monkeypatch.setattr(contract, "TELEMETRY_HZ", 1500)
    page = _Page()
    page.during(0.5)
    assert page.sim.t == pytest.approx(0.6, abs=0.01)
    times = [frame["t"] for frame in page.got(contract.MSG_TELEMETRY)]
    assert len(set(times)) == len(times)


def test_work_does_not_make_the_frames_fewer() -> None:
    page = _Page()
    original = page._keep

    async def slow(message: dict) -> None:
        await original(message)
        if len(page.messages) % 2:
            await asyncio.sleep(0.025)  # longer than a frame

    page.sim._broadcast = slow
    page.during(1.0)
    assert len(page.got(contract.MSG_TELEMETRY)) == pytest.approx(66, abs=2)


def test_in_fast_motion_the_last_frame_of_a_recording_is_shown_before_the_present() -> None:
    page = _Page(speed=7)
    _record(page.sim)

    def play() -> None:
        page.sim.play()
        page.sim.set_target(0.5, None)

    page.during(0.2, play)
    shown = [(f["rec_state"], f["frame_idx"]) for f in page.got(contract.MSG_TELEMETRY)]
    assert ("playing", 9) in shown and shown[-1][0] == "idle"


def test_a_failure_is_told_and_the_simulation_goes_on() -> None:
    page = _Page()

    def fail_for_a_while() -> None:
        page.fails = True
        asyncio.get_running_loop().call_later(0.1, setattr, page, "fails", False)

    page.during(0.5, fail_for_a_while)
    errors = page.got(contract.MSG_ERROR)
    assert {e["message"] for e in errors} == {"so nicht"} and len(errors) < 10
    assert page.messages[-1]["type"] == contract.MSG_TELEMETRY


def test_a_state_that_cannot_be_sent_is_no_error(sim) -> None:
    async def fail(_msg: dict) -> None:
        raise RuntimeError

    sim._broadcast = fail
    run(sim.broadcast_state())


def test_sounds_are_played_once_with_their_volume_or_that_of_the_product() -> None:
    page = _Page()

    def play() -> None:
        page.sim.play_sound("a", 20)
        page.sim.play_sound("b")

    page.during(0.2, play)
    assert page.got(contract.MSG_SOUND) == [
        contract.sound_message("a", 20), contract.sound_message("b", 70)
    ]


def test_traffic_is_sent_once() -> None:
    page = _Page()
    page.during(0.2, lambda: page.sim.traffic.add("http", "GET /"))
    (message,) = page.got(contract.MSG_TRAFFIC)
    assert [e["title"] for e in message["entries"]] == ["GET /"]
    assert message == contract.traffic_message(message["entries"], everything=False)


def test_a_picture_is_shown_for_six_seconds_and_the_pages_are_told_its_end() -> None:
    page = _Page(profile="m5stack")
    times = []

    async def scenario() -> None:
        task = asyncio.create_task(page.sim.run())
        await page.sim.show_preview(b"x", "image/png")
        while page.got(contract.MSG_STATE)[-1]["preview_shown"]:
            await asyncio.sleep(0.01)
        times.append(page.sim.t)
        await asyncio.sleep(0.1)
        task.cancel()

    run(scenario())
    assert times == [pytest.approx(6.0, abs=0.05)]
    assert [m["preview_shown"] for m in page.got(contract.MSG_STATE)] == [True, False]
    assert page.got(contract.MSG_PREVIEW_IMAGE) == [page.sim.preview_message]


def test_waiting_ends_when_the_simulation_does() -> None:
    page = _Page()

    async def scenario() -> None:
        task = asyncio.create_task(page.sim.run())
        await asyncio.sleep(0.05)
        page.sim.speak("あ" * 1000)
        waits = [
            asyncio.create_task(wait())
            for wait in (page.sim.wait_until_silent, page.sim.wait_until_free)
        ]
        await asyncio.sleep(0.5)
        assert not any(w.done() for w in waits)
        page.sim.stop()
        async with asyncio.timeout(1.0):
            await asyncio.gather(task, *waits)
        assert page.sim.speaking

    run(scenario())


def test_pages_get_speech_and_pictures() -> None:
    page = _Page(profile="m5stack")
    sim = page.sim
    sim.set_output_volume(33)

    async def scenario() -> None:
        await sim.play_audio(b"opus", 24000)
        await sim.play_pcm(b"pcm", 16000, 0.5)
        await sim.set_video_frame(b"jpeg")
        await sim.show_video(True)
        await sim.show_video(False)

    run(scenario())
    states = page.got(contract.MSG_STATE)
    assert [m["video_shown"] for m in states] == [True, False]
    assert [m for m in page.messages if m not in states] == [
        contract.audio_message(b"opus", 24000, 33),
        contract.pcm_message(b"pcm", 16000, 0.5),
        contract.video_frame(b"jpeg"),
        contract.video_frame(b"jpeg"),  # for a page that has another one
    ]


def test_the_first_page_that_draws_the_screen_counts() -> None:
    page = _Page()
    sim = page.sim

    async def scenario() -> tuple[bytes, float]:
        loop = asyncio.get_running_loop()
        asked = asyncio.create_task(sim.take_snapshot(80))
        await asyncio.sleep(0.1)
        (request,) = page.got(contract.MSG_TAKE_SNAPSHOT)
        sim.snapshot_taken(request["id"] + 5, b"another")
        sim.snapshot_taken(request["id"], b"first")
        sim.snapshot_taken(request["id"], b"second")
        assert await asked == b"first"
        sim.snapshot_taken(request["id"], b"late")
        start = loop.time()
        return await sim.take_snapshot(80), loop.time() - start

    assert run(scenario()) == (b"", pytest.approx(3.0, abs=0.01))
    assert sim._snapshots == {}


# -- speech ------------------------------------------------------------------ #
@pytest.mark.parametrize("text, seconds", [("", 0.6), ("12345", 0.6), ("1234567890", 1.2), ("あ" * 200, 24)])
def test_speech_takes_as_long_as_its_text(sim, text, seconds) -> None:
    assert sim.speak(text) == pytest.approx(seconds)
    assert _lasts(sim, lambda: sim.speaking) == pytest.approx(seconds, abs=0.02)


def test_the_mouth_opens_and_closes_eight_times_a_second(sim) -> None:
    sim.speak("あ" * 20)
    mouth = [sim._tick(1)["mouth_open"] for _ in range(round(1.06 / sim._robot.dt))]
    assert min(mouth) == pytest.approx(0, abs=0.01) and max(mouth) == pytest.approx(1, abs=0.01)
    rises = sum(a < 0.5 <= b for a, b in zip(mouth, mouth[1:]))
    assert rises == 8
    sim.voice_level = 0.3  # speech from a server
    assert sim._tick(1)["mouth_open"] == 0.3
    assert (sim.speaking, sim.spoken_text) == (True, "")


@pytest.mark.parametrize(
    "options, seconds",
    [({}, 0.2), ({"firmware": contract.FIRMWARE_EX}, 0.0), ({"profile": "m5stack"}, 0.0)],
)
def test_only_ai_stackchan2_pauses_after_speech(options, seconds) -> None:
    sim = SimLoop(_noop, **options)
    sim.speak("あ")
    assert not sim.is_free
    _lasts(sim, lambda: sim.speaking)
    assert _lasts(sim, lambda: not sim.is_free) == pytest.approx(seconds, abs=0.02)


def test_speech_without_a_bubble_leaves_the_present_one(sim) -> None:
    sim.speech_text = "先の文"
    sim.speak("こんにちは", bubble=False)
    assert (sim.speech_text, sim.spoken_text) == ("先の文", "こんにちは")
    _lasts(sim, lambda: sim.speaking)
    assert (sim.speech_text, sim.expression) == ("先の文", NEUTRAL)
    sim.like_device = True
    sim.speak("また")
    assert sim.speech_text == "先の文"


def test_the_product_always_shows_its_speech(product) -> None:
    product.like_device = True
    product.speak("こんにちは")
    assert product.speech_text == "こんにちは"


def test_the_bubble_is_read_out_if_nothing_else_is_said(sim) -> None:
    sim.speech_text = "吹き出し"
    assert sim.spoken_text == ""
    sim.speaking = True
    assert sim.spoken_text == "吹き出し"


def test_speech_that_fails_keeps_the_face_and_sticks_only_in_the_main_loop(sim) -> None:
    sim.speech_fails = True
    sim.speech_text = "先の文"
    assert sim.speak("一") == 0.0
    assert (sim.speech_text, sim.expression, sim.speaking) == ("先の文", HAPPY, False)
    assert (sim.speech_stuck, sim.wake_word_sleeps, sim.utterances) == (False, False, 0)
    sim.speak("二", waits=True)
    assert (sim.speech_stuck, sim.wake_word_sleeps, sim.utterances) == (True, True, 1)
    sim.speech_fails = False
    sim.speak("三")
    assert (sim.speech_stuck, sim.utterances) == (True, 2)
    _lasts(sim, lambda: sim.speaking)
    assert (sim.speech_stuck, sim.wake_word_sleeps) == (False, False)


@pytest.mark.parametrize("options", [{"firmware": contract.FIRMWARE_EX}, {"profile": "m5stack"}])
def test_the_speech_of_others_never_fails(options) -> None:
    sim = SimLoop(_noop, **options)
    sim.speech_fails = True
    assert sim.speak("やあ", waits=True) > 0 and sim.speaking and not sim.speech_stuck


def test_the_voice_is_a_number(sim) -> None:
    sim.set_voice("8")
    for odd in ("x", None, ""):
        sim.set_voice(odd)
    assert sim.voice == 8


def test_occupations_can_overlap(sim) -> None:
    with sim.occupy():
        with sim.occupy():
            pass
        assert sim.occupied and not sim.is_free
    assert not sim.occupied and sim.is_free


def test_speech_of_a_server_does_not_hold_up_requests(sim) -> None:
    sim.speaking, sim.voice_level = True, 0.0
    assert sim.is_free


# -- settings ---------------------------------------------------------------- #
def test_settings_are_limited_and_kept(tmp_path) -> None:
    path = tmp_path / "memory.json"
    sim = SimLoop(_noop, memory=DeviceMemory(path))
    assert not sim.role_saved
    sim.set_setting(volume=999, speaker=61, led=False)
    assert (sim.volume, sim.speaker, sim.voice, sim.led) == (255, 60, 60, False)
    sim.set_setting(volume=-1, speaker=-1)
    assert (sim.volume, sim.speaker, sim.led) == (0, 0, False)
    sim.set_output_volume(0)
    sim.set_brightness(0)
    assert (sim.output_volume, sim.brightness) == (0, 0)
    sim.set_role("")

    again = SimLoop(_noop, memory=DeviceMemory(path))
    assert (again.volume, again.speaker, again.voice, again.led) == (0, 0, 0, False)
    # The product starts with 10 instead of 0.
    assert (again.output_volume, again.brightness) == (10, 10)
    assert again.role_saved
    again.set_output_volume(0)
    again.reset()
    assert again.output_volume == 10


def test_a_role_that_was_kept_counts_as_saved() -> None:
    memory = DeviceMemory()
    memory.store(role="先生")
    assert SimLoop(_noop, memory=memory).role_saved


def test_a_new_role_forgets_the_conversation(sim) -> None:
    sim.chat_history = [{"role": "user", "content": "a"}]
    sim.chat_messages = None
    sim.set_role("先生")
    assert (sim.role, sim.role_saved) == ("先生", True)
    assert (sim.chat_history, sim.chat_messages) == ([], [])


def test_the_battery_goes_from_0_to_100(sim) -> None:
    for level in (0, 100):
        sim.set_battery(level, False)
        assert sim.battery_level == level
    for level in (-1, 101, True, 50.0):
        with pytest.raises(ValueError):
            sim.set_battery(level, False)


def test_the_expression_is_that_of_the_product_too(product) -> None:
    product.set_expression(SAD)
    other = SimLoop(_noop, profile="m5stack")
    assert product._tick(4)["avatar"]["left_eye"] != other._tick(4)["avatar"]["left_eye"]
    for index in (-1, 6):
        with pytest.raises(ValueError):
            product.set_expression(index)


@pytest.mark.parametrize("change", ["set_mode", "set_servo", "set_profile"])
def test_unknown_names_are_refused(sim, change) -> None:
    before = sim.state_message()
    with pytest.raises(ValueError, match="unknown"):
        getattr(sim, change)("none")
    assert sim.state_message() == before


def test_gains_and_servo_reach_the_robot(sim) -> None:
    sim.set_gains(2.5, 0.25)
    assert sim._robot.model.actuator_gainprm[sim._robot.pan_aid][0] == 2.5
    sim.set_servo("SG90")
    assert sim._robot.servo_spec is params.SERVOS["SG90"]
    assert sim._robot.model.actuator_gainprm[sim._robot.pan_aid][0] == 2.5


def test_a_new_servo_keeps_the_pose(sim) -> None:
    sim.set_target(0.5, 0.6)
    _wait(sim, 1.5)
    sim.set_servo("SG90")
    frame = _wait(sim, 0.1)
    assert frame["pan"] == pytest.approx(0.5, abs=0.02)
    assert abs(frame["pan_vel"]) < 0.2


def test_another_robot_keeps_what_it_can_reach(product) -> None:
    product.set_target(-9, 0)
    product.monologue_at, product.head_fixed = 3.0, True
    product.speech_stuck = product.wake_word_sleeps = True
    product.hold_head(0.1, 0.2)
    product.set_profile("rt")
    limits = params.LIMITS
    assert product.manual_pan == pytest.approx(max(-math.radians(128), limits.pan_min))
    assert product.manual_tilt == pytest.approx(max(math.radians(3), limits.tilt_min))
    assert (product.monologue_at, product.head_fixed) == (None, False)
    assert not (product.speech_stuck or product.wake_word_sleeps)
    frame = product._tick(4)
    assert (frame["hand"], frame["avatar"]) == (None, None)
    product.set_target(9, 9)
    product.set_profile("m5stack")
    assert _wait(product, 0.1)["manual"] == [
        pytest.approx(min(limits.pan_max, math.radians(128))),
        pytest.approx(min(limits.tilt_max, math.radians(87))),
    ]
    product.set_profile("rt")
    product.set_target(-9, None)
    product.set_profile("m5stack")
    assert product.manual_pan == pytest.approx(max(limits.pan_min, -math.radians(128)))


def test_another_robot_ends_the_reaction_of_the_product(product) -> None:
    product.shake()
    product._tick(4)
    product.set_profile("rt")
    product.set_profile("m5stack")
    assert product._tick(4)["avatar"]["decorations"]["dizzy"] in (None, False)


# -- moving the head --------------------------------------------------------- #
def test_targets_are_limited_and_a_wrong_one_changes_nothing(sim) -> None:
    limits = params.LIMITS
    sim.set_target(99, 99)
    assert (sim.manual_pan, sim.manual_tilt) == (limits.pan_max, limits.tilt_max)
    sim.set_target(-99, -99)
    assert (sim.manual_pan, sim.manual_tilt) == (limits.pan_min, limits.tilt_min)
    with pytest.raises(ValueError):
        sim.set_target(0.5, "x")
    assert sim.manual_pan == limits.pan_min
    sim.rec_start()
    sim._tick(4)
    sim.rec_stop()
    sim.seek(0)
    with pytest.raises(ValueError):
        sim.set_target(0.5, "x")
    assert sim.rec_state == contract.REC_PAUSED


def test_an_axis_that_is_not_named_goes_on(product) -> None:
    product.move_head(600, 100, SPRING)
    _wait(product, 0.1)
    pitch = product._motion.pitch.goal
    product.move_head(None, 400, SPRING)
    assert (product._motion.yaw.goal, pitch) == (600, 100)
    product.move_head(-300, None, SPRING)
    assert (product._motion.yaw.goal, product._motion.pitch.goal) == (-300, 400)
    _wait(product, 0.2)
    pitch = product._motion.pitch._spring
    before = pitch._elapsed
    product.move_head(-300, None, SPRING)
    assert pitch._elapsed == before > 0.1
    _wait(product, 3.0)
    assert _degrees(product) == (30, 40)


@pytest.mark.parametrize("axis", ["yaw", "pitch"])
def test_a_move_begins_at_standstill_only_if_it_syncs(axis) -> None:
    def begin(sync: bool) -> float:
        sim = SimLoop(_noop, profile="m5stack")
        goals = {"yaw": None, "pitch": None}
        sim.move_head(**{**goals, axis: 800}, spring=SPRING)
        _wait(sim, 0.2)
        sim.move_head(**{**goals, axis: 100}, spring=SPRING, sync=sync)
        return getattr(sim._motion, axis)._spring._velocity

    assert abs(begin(True)) < 1 < 100 < abs(begin(False))


def test_a_move_in_another_mode_begins_at_the_present_pose(product) -> None:
    product.move_head(900, 700, SPRING)
    _wait(product, 0.1)
    product.set_mode(contract.MODE_GAZE)
    product.set_gaze(0.0, -0.3, 0.3)
    assert tuple(product._controller._cmd) == product.head_pose()
    _wait(product, 2.0)
    pan, tilt = product.head_pose()
    product.move_head(None, 300, SPRING)
    assert product.mode == contract.MODE_MANUAL
    assert product.manual_pan == pytest.approx(pan) and abs(pan) > 0.5
    _wait(product, 1.5)
    assert product.head_pose()[0] == pytest.approx(pan, abs=0.03)

    product.set_mode(contract.MODE_GAZE)
    _wait(product, 1.0)
    tilt = product.head_pose()[1]
    product.rotate_head(0)
    assert (product.mode, product.manual_tilt) == (contract.MODE_MANUAL, pytest.approx(tilt))


def test_back_in_manual_mode_it_returns_to_the_manual_target(product, sim) -> None:
    for robot in (product, sim):
        robot.set_target(-0.6, 0.5)
        robot.set_mode(contract.MODE_GAZE)
        robot.set_gaze(0.0, -0.3, 0.1)
        _wait(robot, 1.5)
        assert robot.head_pose()[0] > 0
        robot.set_mode(contract.MODE_MANUAL)
        _wait(robot, 2.5)
        assert robot.head_pose()[0] == pytest.approx(-0.6, abs=0.03)


def test_a_head_that_turns_on_and_on_counts_its_angle_from_the_front(product) -> None:
    product.rotate_head(1000)
    frames = [product._tick(4) for _ in range(1000)]
    pans = [frame["pan"] for frame in frames]
    assert max(map(abs, pans)) < math.pi + 0.1
    wraps = [i for i, (a, b) in enumerate(zip(pans, pans[1:])) if abs(a - b) > 3]
    assert len(wraps) >= 2
    # Its speed does not change there.
    speeds = [frame["pan_vel"] for frame in frames]
    for i in wraps:
        assert speeds[i + 3] == pytest.approx(speeds[i - 3], rel=0.05)


def test_turning_ends_a_paused_recording_but_not_on_other_robots(product, sim) -> None:
    for robot, state in ((product, contract.REC_IDLE), (sim, contract.REC_PAUSED)):
        robot.rec_start()
        robot._tick(4)
        robot.rec_stop()
        robot.seek(0)
        robot.rotate_head(100)
        assert robot.rec_state == state
    assert _wait(sim, 0.5)["pan_vel"] == pytest.approx(0, abs=0.01)


def test_a_hand_can_hold_only_the_product_and_within_its_range(product, sim) -> None:
    with pytest.raises(ValueError, match="製品版"):
        sim.hold_head(0, 0)
    product.hold_head(-9, 9)
    limits = params.M5STACK_LIMITS
    assert product._tick(4)["hand"] == [limits.pan_min, limits.tilt_max]
    product.hold_head(9, -9)
    frame = product._tick(4)
    assert frame["hand"] == [limits.pan_max, limits.tilt_min]
    assert (frame["pan"], frame["tilt"]) == pytest.approx((limits.pan_max, limits.tilt_min), abs=1e-3)
    product.hold_head(None, None)  # at rest it stays there
    assert _wait(product, 1.0)["pan"] == pytest.approx(limits.pan_max, abs=0.03)


def test_holding_the_head_ends_a_paused_recording(product) -> None:
    _record(product)
    product.seek(0)
    product.hold_head(0.0, None)
    assert product.rec_state == contract.REC_IDLE


def test_a_long_frame_moves_the_head_like_short_ones(product) -> None:
    other = SimLoop(_noop, profile="m5stack")
    for robot, steps, count in ((product, 100, 1), (other, 4, 25)):
        robot.move_head(600, 400, SPRING)
        for _ in range(count):
            robot._tick(steps)
    assert product.head_pose() == pytest.approx(other.head_pose())


def test_an_axis_given_up_by_the_product_stays_so_in_other_modes(product) -> None:
    product._motion.pitch.limits = (30, 200)
    product.set_mode(contract.MODE_IDLE)
    assert product._motion.pitch.limits == (30, 200)
    product.reset()
    assert product._motion.pitch.limits == (30, 870)


def test_the_product_updates_its_head_slowly_while_it_is_busy(product) -> None:
    product.busy_status = True
    product._tick(4)
    assert product.busy and product._motion.period_s == BUSY_PERIOD_S
    product.agent_screen = False
    product._tick(4)
    assert not product.busy and product._motion.period_s < BUSY_PERIOD_S


def test_the_gaze_error_is_the_angle_between_the_look_and_the_target(sim) -> None:
    assert sim._tick(4)["gaze_err"] is None
    sim.set_mode(contract.MODE_GAZE)
    sim.set_gaze(-0.5, 0.0, 0.1)  # behind it, out of reach
    assert _wait(sim, 2.0)["gaze_err"] > 20
    sim.set_gaze(0.3, 0.1, 0.1)
    assert _wait(sim, 2.0)["gaze_err"] < 3
    sim.set_gaze(*sim._robot.head_pivot())
    pivot = sim._robot.head_pivot()
    assert sim._gaze_error(pivot) is None
    assert not np.isnan(sim._tick(4)["pan"])


# -- idle mode --------------------------------------------------------------- #
class _Looks:
    """An idle motion that keeps what it is asked."""

    gaze = (0.5, -0.5)

    def __init__(self) -> None:
        self.asked: list = []

    def target(self, t, home, fixed):
        self.asked.append((home, fixed))
        return home


def test_the_idle_head_looks_around_its_shifted_home(sim) -> None:
    sim.set_target(0.1, 0.8)
    sim.set_mode(contract.MODE_IDLE)
    sim._idle = looks = _Looks()
    sim.head_shift = (10, 5)
    assert sim._tick(4)["eyes"] == [0.5, -0.5]
    sim.head_fixed = True
    sim._tick(4)
    sim.head_fixed, sim.listening = False, True
    sim._tick(4)
    home = (pytest.approx(0.1 + math.radians(10)), pytest.approx(0.8 - math.radians(5)))
    assert looks.asked == [(home, False), (home, True), (home, True)]
    sim.set_mode(contract.MODE_MANUAL)
    assert sim._tick(4)["eyes"] is None


def test_the_eyes_of_the_idle_product_are_those_of_its_face(product) -> None:
    product.set_mode(contract.MODE_IDLE)
    assert product._tick(4)["eyes"] is None


@pytest.mark.parametrize(
    "firmware, timing",
    [
        (contract.FIRMWARE_AI2, idle.AI_STACKCHAN2),
        (contract.FIRMWARE_EX, idle.AI_STACKCHAN_EX),
        (contract.FIRMWARE_EX_LIVE, idle.AI_STACKCHAN_EX),
    ],
)
def test_each_firmware_has_its_own_idle_motion(firmware, timing) -> None:
    assert SimLoop(_noop, firmware=firmware)._idle._timing == timing


def test_idle_motion_begins_at_the_present_pose(sim) -> None:
    sim.set_target(0.9, 0.9)
    _wait(sim, 1.5)
    sim.set_mode(contract.MODE_IDLE)
    assert sim._idle._start == sim._idle._goal == pytest.approx((0.9, 0.9), abs=0.05)


class _Moves:
    """The product's idle head, which wants to move all the time."""

    pitch_limits = None

    def __init__(self) -> None:
        self.restarted: list[float] = []

    def restart(self, t: float) -> None:
        self.restarted.append(t)

    def next_move(self, t, angles, moving):
        return 300, 200, 500


def test_the_idle_product_waits_while_it_speaks_or_pauses(product) -> None:
    product.set_mode(contract.MODE_IDLE)
    product._idle_head = moves = _Moves()
    product.speak("あ" * 10)
    product._tick(4)
    product.show_face("neutral")
    product.idle_paused = True
    product._tick(4)
    assert len(moves.restarted) == 2 and product._motion.yaw.goal != 300
    product.idle_paused = False
    product._motion.pitch.limits = (30, 300)
    product.shake()
    product._tick(4)
    product._tick(4)
    assert product._motion.yaw.goal == 0  # dizzy
    product._reactions.stop()
    product._tick(4)
    assert (product._motion.yaw.goal, product._motion.pitch.goal) == (300, 200)
    assert moves.pitch_limits == (30, 300) and len(moves.restarted) == 2


def test_turning_the_idle_head_keeps_the_mode(product) -> None:
    product.set_mode(contract.MODE_IDLE)
    product.idle_paused = True
    product.rec_start()
    product._tick(4)
    product.rec_stop()
    product.seek(0)
    product.turn_head(400, None, SPRING)
    assert (product.mode, product.rec_state) == (contract.MODE_IDLE, contract.REC_IDLE)
    assert product.manual_pan == 0
    _wait(product, 2.0)
    assert _degrees(product)[0] == -40
    product.set_mode(contract.MODE_MANUAL)
    product.turn_head(None, 300, SPRING)
    assert product.manual_tilt == pytest.approx(math.radians(30))


# -- reactions, sleep and LEDs of the product -------------------------------- #
@pytest.mark.parametrize("mode", contract.MODES)
def test_a_shaken_product_faces_forward_in_every_mode(product, mode) -> None:
    product.set_target(-0.8, 0.5)
    product.set_gaze(0.0, 0.3, 0.1)
    product.set_mode(mode)
    product.idle_paused = True
    _wait(product, 2.0)
    before = product.head_pose()[0]
    assert abs(before) > 0.5 or mode == contract.MODE_IDLE
    product.rec_start()
    product._tick(4)
    product.rec_stop()
    product.seek(0)
    product.shake()
    product._tick(4)
    assert product.rec_state == contract.REC_IDLE and product.mode == mode
    _wait(product, 3.0)
    assert _degrees(product)[0] == 0
    _wait(product, 2.5)
    if mode == contract.MODE_GAZE:  # it looks at the target again
        assert product.head_pose()[0] == pytest.approx(before, abs=0.03)


def test_gaze_mode_goes_on_only_after_the_move_of_the_reaction(product) -> None:
    product.set_mode(contract.MODE_GAZE)
    product.set_gaze(0.0, 0.3, 0.1)
    _wait(product, 2.0)
    product.react_with_head(0, 300, 200)
    assert product._reacting
    product._tick(4)
    assert product._reacting and product.head_is_moving
    assert _lasts(product, lambda: product._reacting) > 0.5
    assert not product.head_is_moving


def test_while_it_is_stroked_it_does_not_look_at_the_target(product) -> None:
    product.set_mode(contract.MODE_GAZE)
    product.set_gaze(0.0, 0.3, 0.1)
    _wait(product, 2.0)
    for zones in ([3, 0, 0], [0, 0, 3]):
        product.touch(zones)
        _wait(product, 0.2)
    _wait(product, 4.0)
    assert product._reacting and not product.head_is_moving
    product.set_mode(contract.MODE_MANUAL)
    assert not product._reacting


def test_a_dizzy_product_faces_forward_when_gaze_mode_begins(product) -> None:
    product.shake()
    _wait(product, 0.5)
    product.set_gaze(0.0, 0.3, 0.1)
    product.set_mode(contract.MODE_GAZE)
    _wait(product, 2.0)
    assert _degrees(product)[0] == 0
    _wait(product, 4.0)
    assert abs(_degrees(product)[0]) > 40


def test_other_screens_and_robots_do_not_react(product, sim) -> None:
    product.agent_screen = False
    for robot in (product, sim):
        robot.shake()
        robot.touch([3, 0, 0])
        _wait(robot, 0.2)
        robot.touch([0, 0, 3])
        _wait(robot, 0.2)
        assert not robot._reactions.active and robot.expression == NEUTRAL
    product.agent_screen = True
    sim.set_profile("m5stack")
    for robot in (product, sim):
        robot.touch([0, 0, 0])
        _wait(robot, 0.2)
        assert not robot._reactions.dizzy


def test_speech_that_ends_during_a_stroke_leaves_it_neutral(product) -> None:
    product.speak("あ" * 8)
    for zones in ([3, 0, 0], [0, 0, 3]):
        product.touch(zones)
        _wait(product, 0.2)
    assert product._reactions.active
    _lasts(product, lambda: product.speaking)
    product.touch([0, 0, 0])
    _wait(product, 3.5)
    assert product.expression == NEUTRAL


def _doze(sim: SimLoop, seconds: float) -> bool:
    """Whether it sleeps after that time, in which nothing else happens."""
    sim._t += seconds
    sim._tick(4)
    return sim._asleep


def test_it_sleeps_after_five_idle_minutes_and_lowers_its_head(product) -> None:
    product.set_target(0.3, 0.8)
    _wait(product, 2.0)
    assert not _doze(product, 297.9)
    assert _doze(product, 0.2)
    assert (product.expression, product.speech_text) == (SLEEPY, "Zzz…")
    assert product.idle_paused and product.was_sleepy
    assert product._motion.pitch._spring.options == spring_for_speed(80)
    _wait(product, 6.0)
    assert _degrees(product) == (17, 3)
    product.set_expression(SAD)
    assert _doze(product, 400.0) and product.expression == SAD  # once only


@pytest.mark.parametrize(
    "keep_awake",
    [
        lambda sim: sim.set_battery(50, True),
        lambda sim: setattr(sim, "agent_screen", False),
        lambda sim: setattr(sim, "conversation", contract.CONVERSATION_LISTENING),
        lambda sim: setattr(sim, "upgrading", True),
        lambda sim: sim.speak("あ" * 9999),
        lambda sim: sim.set_profile("rt"),
    ],
)
def test_what_keeps_it_awake(product, keep_awake) -> None:
    keep_awake(product)
    assert not _doze(product, 301.0)


def test_the_time_until_it_sleeps_begins_again(product) -> None:
    product.create_reminder(290, "お茶", False)
    assert not _doze(product, 291.0)
    assert product._sounds == [(contract.SOUND_NOTIFICATION, None)]
    assert not _doze(product, 299.0)
    product.wake_up()
    assert not _doze(product, 299.0)
    assert _doze(product, 1.1)


def test_waking_up_does_not_end_the_pause(product) -> None:
    _doze(product, 301.0)
    product.wake_up()
    assert (product.expression, product.speech_text) == (NEUTRAL, "")
    assert product.idle_paused
    product.set_expression(SAD)
    product.wake_up()
    assert product.expression == SAD


def test_it_wakes_up_as_another_robot(product) -> None:
    _doze(product, 301.0)
    product.set_profile("rt")
    product._tick(4)
    assert (product.expression, product.speech_text) == (NEUTRAL, "")


@pytest.mark.parametrize("mode", [contract.MODE_IDLE, contract.MODE_MANUAL])
def test_falling_asleep_shows_the_present_head(product, mode) -> None:
    product.set_mode(mode)
    product.rec_start()
    product._tick(4)
    product.rec_stop()
    product.seek(0)
    product.show_sleepy()
    assert (product.rec_state, product.mode) == (contract.REC_IDLE, mode)
    assert product._motion.pitch.goal == 30


def test_a_status_hides_text_only_after_it_was_sleepy(product) -> None:
    product.speech_text = "文"
    product.show_status()
    assert (product.speech_text, product.busy_status, product.idle_paused) == ("文", True, True)
    product.show_sleepy()
    product.show_status(standby=True)
    assert (product.speech_text, product.busy_status, product.idle_paused) == ("", False, False)


def test_the_face_goes_on_with_the_time_and_only_there_it_is_alive(product) -> None:
    calls = []

    class Face:
        def set_emotion(self, _name):
            pass

        def frame(self, t, speaking, alive, still):
            calls.append((round(t, 3), speaking, alive, still))

    product.avatar = Face()
    product._frame_s = 0.5
    product._tick(4)
    product.idle_paused = True
    product.speak("あ")
    product._tick(4)
    product.agent_screen = product.idle_paused = False
    product._tick(4)
    product.face_alive = True
    product._tick(4)
    assert calls == [
        (0.5, False, True, False), (1.0, True, True, True),
        (1.5, True, False, True), (2.0, True, True, True),
    ]


def test_the_newest_reminder_is_on_top(product) -> None:
    for i in (1, 2):
        product.create_reminder(i, str(i), False)
    assert _wait(product, 1.1)["reminder"] == "1"
    assert _wait(product, 1.1)["reminder"] == "2"
    assert product.status().reminder == "2"


# -- reset ------------------------------------------------------------------- #
def test_a_reset_is_a_fresh_start(product) -> None:
    fresh = SimLoop(_noop, profile="m5stack")
    told = []
    product.on_reset.append(lambda: told.append(product.t))
    product.rec_start()
    product.rec_stop()
    product.move_head(500, 500, SPRING)
    product.set_leds((9, 9, 9), (9, 9, 9))
    product.set_expression(SAD)
    product.avatar.show_affection(100)
    product.create_reminder(1, "お茶", False)
    product.shake()
    _wait(product, 1.5)
    product.speak("やあ")
    product.monologue_at = 9.0
    product.head_fixed = product.laser = product.upgrading = True
    product.speech_stuck = product.wake_word_sleeps = product.busy_status = True
    product.vision_service = ("http://localhost", "token")
    product.caller, product.call_accepted_at = "友だち", 1.0
    product.toast = "失敗"
    product.video_shown, product.video_frame = True, b"x"
    product._preview_until = product._pause_ends = 99.0
    product.show_sleepy()
    product.idle_paused = product._asleep = True
    product._idle_since = 1.0
    number = product.main_task._run_number
    product.reset()

    assert told == [0.0] and product.main_task._run_number == number + 1
    changed = {
        name
        for name, value in vars(fresh).items()
        if isinstance(value, (int, float, str, bytes, tuple, type(None)))
        and vars(product)[name] != value
    }
    assert changed <= {"_avatar_t", "utterances", "_head_used"}
    assert product.head_pose() == fresh.head_pose()
    assert product.leds == fresh.leds and product.reminders.notices == []
    assert not product.head_is_moving and not product._reactions.active
    frames = [_wait(robot, 1.0) for robot in (product, fresh)]
    for name in ("pan", "tilt", "leds", "reminder", "expression", "speech_text"):
        assert frames[0][name] == frames[1][name]
    assert frames[0]["avatar"]["decorations"] == frames[1]["avatar"]["decorations"]


def test_a_reset_puts_the_head_back_at_once(sim) -> None:
    sim.set_target(1.0, 0.3)
    _wait(sim, 1.5)
    sim.reset()
    assert sim.head_pose() == (0.0, params.TILT_NEUTRAL)
    assert _wait(sim, 0.1)["pan"] == pytest.approx(0, abs=1e-3)


# -- recording --------------------------------------------------------------- #
def _record(sim: SimLoop, frames: int = 10) -> None:
    sim.rec_start()
    for _ in range(frames):
        sim._tick(4)
    sim.rec_stop()


def test_a_recording_counts_its_frames(sim) -> None:
    _record(sim, 3)
    sim.rec_start()  # begins anew
    counts = [(f["frame_idx"], f["rec_len"]) for f in (sim._tick(4), sim._tick(4))]
    assert counts == [(1, 1), (2, 2)]
    assert sim.state_message()["rec_len"] == 2


def test_nothing_recorded_cannot_be_played(sim) -> None:
    for act in (sim.play, lambda: sim.seek(0)):
        with pytest.raises(ValueError, match="no recording"):
            act()
    sim.rec_state = contract.REC_PLAYING  # as when a new recording was begun meanwhile
    assert sim._tick(4) == sim.state_message()
    assert sim.rec_state == contract.REC_IDLE


def test_pausing_and_seeking(sim) -> None:
    _record(sim)
    sim.pause()
    assert sim.rec_state == contract.REC_IDLE
    for index, shown in ((-5, 0), (4, 4), (99, 9)):
        sim.seek(index)
        assert sim._tick(4)["frame_idx"] == shown
    sim.seek(3)
    sim.play()
    sim.seek(5)
    assert sim.rec_state == contract.REC_PLAYING
    assert sim._tick(4)["frame_idx"] == 5
    sim.pause()
    assert (sim._tick(4)["frame_idx"], sim._tick(4)["rec_state"]) == (6, contract.REC_PAUSED)


def test_playing_again_forgets_that_the_head_was_used(sim) -> None:
    _record(sim)
    sim.play()
    sim.set_target(0.5, None)
    for state in (contract.REC_IDLE, contract.REC_PAUSED):
        while sim.rec_state == contract.REC_PLAYING:
            sim._tick(4)
        assert sim.rec_state == state
        if state == contract.REC_IDLE:
            sim.play()


def test_playing_ends_the_reactions_and_shows_no_speech_of_the_face(product) -> None:
    _record(product)
    product.shake()
    product._tick(4)
    product.play()
    assert not product._reactions.active
    product.speak("あ" * 9)
    calls = []

    class Face:
        def frame(self, _t, speaking, *_rest):
            calls.append(speaking)

    product.avatar = Face()
    product._tick(4)
    assert calls == [False]


def test_the_table_of_a_recording_has_gaps_where_there_is_no_value(sim) -> None:
    _record(sim, 2)
    head, first, _ = sim.recording_csv().splitlines()
    assert head.split(",") == list(contract.TELEMETRY_FIELDS)
    values = dict(zip(head.split(","), first.split(",")))
    assert values["gaze_err"] == ""
    assert float(values["t"]) == sim._frames[0][0]


# -- what the pages are told ------------------------------------------------- #
def test_only_the_product_tells_about_its_screen(product) -> None:
    product.screen_brightness = 40
    product.set_brightness(60)
    product.video_shown = True
    product._preview_until = 9.0
    product.toast, product.setup_id = "失敗", "ABC"
    product.conversation = contract.CONVERSATION_IDLE
    product.caller = "友だち"
    names = (
        "brightness", "video_shown", "preview_shown", "toast", "setup_id", "conversation", "call"
    )

    def told() -> list:
        state = product.state_message()
        return [state[name] for name in names]

    call = {"caller": "友だち", "accepted": False, "elapsed_s": 0.0}
    assert told() == [60, True, True, "失敗", "ABC", contract.CONVERSATION_IDLE, call]
    product.call_accepted_at = 2.0
    product._t = 5.0
    assert product.state_message()["call"] == {**call, "accepted": True, "elapsed_s": 3.0}
    product.set_profile("rt")
    assert told() == [40, False, False, "", None, None, None]
    product.firmware = contract.FIRMWARE_EX_LIVE
    assert told()[5] == contract.CONVERSATION_IDLE


# -- what only one of several cases does ------------------------------------------ #
def test_a_reaction_in_manual_mode_is_a_new_target(product) -> None:
    product.react_with_head(300, 200, 500)
    assert product.manual_pan == pytest.approx(math.radians(-30))
    assert product.manual_tilt == pytest.approx(math.radians(20))


def test_a_sleepy_face_lowers_the_head_and_leaves_it_there(product) -> None:
    product.show_sleepy()
    assert product.manual_tilt == product._robot.limits.tilt_min
    _wait(product, 5)
    product.set_mode(contract.MODE_MANUAL)
    _wait(product, 2)
    assert _degrees(product)[1] == round(math.degrees(product._robot.limits.tilt_min))


def test_each_setting_alone(sim) -> None:
    sim.set_setting(speaker=5)
    sim.set_setting(led=False)
    sim.set_setting(volume=9)
    assert (sim.volume, sim.speaker, sim.voice, sim.led) == (9, 5, 5, False)


def test_another_servo_does_not_change_the_way_of_moving(product) -> None:
    product.set_servo(product.servo)
    product.move_head(300, None, SPRING)
    assert product.head_is_moving


def test_a_recording_goes_on_where_it_was_paused(sim) -> None:
    sim.rec_start()
    for _ in range(10):
        sim._tick(4)
    sim.rec_stop()
    sim.play()
    assert [sim._tick(4)["frame_idx"] for _ in range(4)] == [0, 1, 2, 3]
    sim.pause()
    sim._tick(4)
    sim.play()
    assert sim._tick(4)["frame_idx"] == 4
    sim.seek(999)
    sim.play()
    assert sim._tick(4)["frame_idx"] == 9
    sim.seek(5)
    sim.rec_start()  # another one begins at its start
    for _ in range(10):
        sim._tick(4)
    sim.rec_stop()
    sim.play()
    assert sim._tick(4)["frame_idx"] == 0


def test_the_idle_head_starts_where_a_hand_has_left_it(product) -> None:
    product.hold_head(0.5, 0.8)
    _wait(product, 0.2)
    product.hold_head(None, None)
    product.set_mode(contract.MODE_IDLE)
    _wait(product, 0.8)  # it moves for the first time after a second
    assert product.head_pose() == pytest.approx((0.5, 0.8), abs=0.02)


def test_a_new_move_starts_without_momentum_unless_told_otherwise(product) -> None:
    for more, keeps in (({}, False), ({"sync": False}, True)):
        product.reset()
        product.move_head(900, None, SPRING)
        _wait(product, 0.1)
        product.move_head(100, None, SPRING, **more)
        assert (product._motion.yaw._spring._velocity != 0) == keeps
        product.reset()
        product.set_target(-1.5, None)
        _wait(product, 0.1)
        product.set_target(-0.1, None, **more)
        assert (product._motion.yaw._spring._velocity != 0) == keeps


def test_only_the_product_moves_like_a_spring_and_gets_dizzy(sim) -> None:
    sim.set_target(0.5, None)
    assert sim.head_is_moving is False
    sim.shake()
    sim._tick(4)
    assert not sim._reactions.dizzy


def test_another_profile_keeps_the_target_within_its_limits(product) -> None:
    for name in ("report", "m5stack"):
        limits = params.MASS_PROFILES[name].limits
        product.manual_pan, product.manual_tilt = 9.0, 9.0
        product.set_profile(name)
        assert (product.manual_pan, product.manual_tilt) == (limits.pan_max, limits.tilt_max)
        product.manual_pan, product.manual_tilt = -9.0, -9.0
        product.set_profile(name)
        assert (product.manual_pan, product.manual_tilt) == (limits.pan_min, limits.tilt_min)


def test_speech_without_sound_during_an_utterance_leaves_that(sim) -> None:
    sim.speak("あいうえお" * 5)
    sim.speech_fails = True
    sim.set_expression(SAD)
    sim.speak("x")
    assert (sim.speaking, sim.speech_text, sim.expression) == (True, "あいうえお" * 5, HAPPY)
    sim.show_face("neutral")
    sim.speak("x")
    assert (sim.speaking, sim.expression) == (False, HAPPY)


def test_the_pages_are_told_to_change_or_drop_the_sound() -> None:
    page = _Page()
    run(page.sim.change_gain(0.25))
    run(page.sim.stop_audio())
    assert page.messages == [
        {"type": contract.MSG_AUDIO_GAIN, "gain": 0.25},
        {"type": contract.MSG_STOP_AUDIO},
    ]


def test_an_alert_shows_its_text_and_plays_its_sound() -> None:
    page = _Page(profile="m5stack")
    page.sim.alert("だめ", "sound")
    page.during(0.1)
    assert page.sim.speech_text == "だめ"
    assert [message["name"] for message in page.got(contract.MSG_SOUND)] == ["sound"]


def test_what_is_not_a_text_is_said_as_one(sim) -> None:
    sim.speak(12)
    assert sim.speech_text == sim.spoken_text == "12"


def test_a_recording_plays_faster_too() -> None:
    page = _Page(speed=5)
    page.sim.rec_start()
    for _ in range(150):
        page.sim._tick(4)
    page.sim.rec_stop()
    page.during(0.6, page.sim.play)  # 30 frames would be over without the speed
    assert page.sim.rec_state != contract.REC_PLAYING
