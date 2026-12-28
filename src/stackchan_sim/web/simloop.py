"""Real-time simulation loop for the web dashboard.

A :class:`SimLoop` owns one :class:`StackchanRobot` plus its
:class:`ServoController` and drives them in real time on the asyncio event loop,
broadcasting telemetry frames at :data:`contract.TELEMETRY_HZ`. It also handles
recording and timeline playback of telemetry.

All state mutations happen on the event loop (control messages and the loop body
run in the same loop), so no locking is required.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import itertools
import math
import time
from collections.abc import Awaitable, Callable, Iterator, Sequence

import numpy as np

from .. import ik, params
from ..controller import ServoController, set_pd_gains
from ..idle import AI_STACKCHAN2, AI_STACKCHAN_EX, IdleMotion
from ..m5stack_avatar import Avatar
from ..m5stack_idle import IdleHead
from ..m5stack_animation import NeonLights
from ..m5stack_motion import (
    BUSY_PERIOD_S,
    DEFAULT_SPRING,
    UPDATE_PERIOD_S,
    HeadMotion,
    from_device,
    read_head,
    rotation_share,
    spring_for_speed,
    to_device,
)
from ..m5stack_reactions import Reactions
from ..robot import StackchanRobot
from . import contract
from .device_memory import DeviceMemory
from .m5stack_camera import Camera
from .m5stack_main import MainTask
from .reminders import Reminders
from .traffic import TrafficLog

Broadcast = Callable[[dict], Awaitable[None]]

#: Most simulated time (s) to catch up on at once; after a longer delay it lags behind.
_MAX_CATCH_UP_S = 0.25
_SLEEP_AFTER_S = 300.0
_SLEEPY_SPEED = 80
_PREVIEW_S = 6.0
# No sound is made; a guess, as the real length depends on the speech service.
_SPEECH_S_PER_CHARACTER = 0.12
_SHORTEST_SPEECH_S = 0.6
_AFTER_SPEECH_S = 0.2  # AI_StackChan2 changes from the speaker to the microphone
_SNAPSHOT_TIMEOUT_S = 3.0


def _finite(value: float | str) -> float:
    """``value`` as a number; a text such as "nan" is one for ``float`` but not here."""
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("numbers must be finite")
    return number


class SimLoop:
    """Encapsulates the MuJoCo simulation and its telemetry broadcast."""

    def __init__(
        self,
        broadcast: Broadcast,
        *,
        profile: str = params.DEFAULT_PROFILE,
        servo: str = params.DEFAULT_SERVO,
        kp: float = contract.DEFAULT_KP,
        kv: float = contract.DEFAULT_KV,
        speed: int = 1,
        memory: DeviceMemory | None = None,
        firmware: str = contract.FIRMWARE_AI2,
    ):
        """``speed`` is how many times faster than real time to simulate.

        ``memory`` holds the settings kept from the last run; none by default.
        ``firmware`` is one of ``contract.FIRMWARES`` and matters unless the profile is
        that of the official product.
        """
        if speed < 1 or speed != int(speed):
            raise ValueError(f"speed must be a whole number from 1: {speed}")
        self._speed = int(speed)
        self._broadcast = broadcast
        self.profile = profile
        self.servo = servo
        self.firmware = firmware
        self.kp = kp
        self.kv = kv

        self.mode = contract.MODE_MANUAL
        # Manual targets (rad) and gaze target (world m).
        self.manual_pan = 0.0
        self.manual_tilt = params.TILT_NEUTRAL
        self.gaze_target = np.array([0.3, 0.0, 0.1], dtype=float)

        # Avatar / speech state, driven by the AI_StackChan2-compatible HTTP
        # layer (see web/compat.py). ``expression`` indexes
        # contract.EXPRESSION_BY_INDEX; ``speech_text`` is the bubble text and
        # ``speaking`` is True until ``_speech_until`` (sim time).
        self.expression = contract.EXPRESSION_NEUTRAL
        self.speech_text = ""
        self.speaking = False
        self._speech_until = 0.0
        self._pause_ends = 0.0  # after an utterance
        self._spoken_text = ""
        self._keeps_bubble = False  # says it without showing it there
        self.last_speech = ""
        self.utterances = 0  # begun so far
        # Device-compatible settings (mirror AI_StackChan2 NVS-stored values).
        self.memory = memory or DeviceMemory()
        self.volume = self.memory["volume"]
        self.speaker = self.voice = self.memory["speaker"]
        self.led = self.memory["led"]
        # Official M5Stack product: face, touch, body LEDs and reminders.
        self.avatar = Avatar()
        self._reactions = self._new_reactions()
        # Its AI agent screen, which blinks, breathes and reacts to touch; the remote
        # control screen does not.
        self.agent_screen = True
        self.face_alive = False  # blinks and breathes on another screen too
        self.laser = False  # of the remote control app
        self.setup_id: str | None = None  # shown by the setup app instead of the face
        self.wifi_ssid = ""
        self._avatar_t = 0.0  # keeps running during playback, unlike _t
        self._frame_s = 1.0 / contract.TELEMETRY_HZ  # time since the last frame
        self._clear_leds()
        self.reminders = Reminders()
        self._load_product_settings()
        # The picture from the remote control app, drawn over the face while shown.
        self.video_shown = False
        self.video_frame = b""  # JPEG
        # A picture on top of the face until this time (sim time), or None.
        self._preview_until: float | None = None
        self._sounds: list[tuple[str, int | None]] = []  # not sent to the pages yet
        self.preview_message: dict | None = None  # with the latest such picture
        self._snapshots: dict[int, asyncio.Future[bytes]] = {}  # asked of the pages
        self._snapshot_ids = itertools.count(1)
        # Where to send photos: address and token. See web/m5stack_pictures.py.
        self.vision_service = ("", "")
        # Its call, and the error shown on top of everything.
        self.caller: str | None = None
        self.call_accepted_at: float | None = None  # sim time, None while ringing
        self.toast = ""
        # Its conversation server; see web/m5stack_agent.py. None without one.
        self.conversation: str | None = None
        self.idle_paused = False  # stops the small idle changes of face and head
        self.main_task = MainTask()
        # Whether its AI screen shows something else than standby.
        self.busy_status = False
        self.was_sleepy = False  # until a reset; each change of state then hides text
        self.upgrading = False  # its firmware; after a failure too, until a reset
        self._idle_since = 0.0  # sim time; it falls asleep some time later
        self._asleep = False
        self.on_reset: list[Callable[[], None]] = []
        self.on_hang_up: Callable[[], None] | None = None
        self.role = self.memory["role"]
        self.role_saved = bool(self.role or self.memory["role_saved"])
        # Conversation so far, and the messages of the latest request (reported
        # by /role_get; None if it had none). See web/conversation.py.
        self.chat_history: list[dict[str, str]] = []
        self.chat_messages: list[dict[str, str | None]] | None = []
        self.api_keys: dict[str, str] = {}
        # Follow the AI_StackChan2 firmware also where that is a nuisance: no bubble with
        # what it says, no answers before a role was set, the LLM key of /apikey_set, and a
        # recording of fixed length, which AI_StackChan_Ex has too.
        self.like_device = False

        # AI_StackChan2's touch screen; see web/ai_stackchan_screen.py.
        self.listening = False
        self.recording = False  # the first part of listening
        self.monologue_at: float | None = None  # sim time to talk to itself, or off
        self.head_fixed = False
        self.battery_level = 100
        self.battery_charging = False
        # Whether the speech service of AI_StackChan2 gives no sound. What it wanted to say
        # then keeps it from talking with anybody until it has said something else.
        self.speech_fails = False
        self.speech_stuck = False
        self.wake_word_sleeps = False  # since the main loop's last speech gave no sound
        # AI_StackChan_Ex can put the idle head beside the home pose (deg; to the robot's
        # right, down), change the brightness (percent) and put a small window over the
        # face; see web/ai_stackchan_ex/robot.py.
        self.head_shift = (0, 0)
        self.screen_brightness = 100
        self.page: str | None = None
        self.page_turn = 0  # while the face slides out: 1 to the next page, or -1
        self.panel = ""
        # How far speech from its server opens the mouth (0..1); None without such speech.
        # See web/ai_stackchan_ex/live.py, which then sets ``speaking`` too.
        self.voice_level: float | None = None
        self._occupied = 0  # number of activities that keep it from noticing others

        self.camera = Camera()  # of the official product
        # Messages of external apps; kept over reset().
        self.traffic = TrafficLog()
        self.watchers: list[Callable[[], None]] = []  # called after each frame, in fast motion too

        # Recording / playback state.
        self.rec_state = contract.REC_IDLE
        self._frames: list[tuple[float, ...]] = []
        self._play_idx = 0
        self._head_used = False  # since the recording began to play

        self._robot, self._controller = self._build(kp, kv)
        self._t = 0.0
        self._motion: HeadMotion | None = None
        self._hand: tuple[float | None, float | None] = (None, None)  # pan, tilt
        self._restart_motion()
        self._running = False

    # -- construction ------------------------------------------------------ #
    def _build(self, kp: float, kv: float) -> tuple[StackchanRobot, ServoController]:
        robot = StackchanRobot(self.profile, self.servo, kp=kp, kv=kv)
        robot.reset(self.manual_pan, self.manual_tilt)
        controller = ServoController(robot)
        return robot, controller

    # -- main loop --------------------------------------------------------- #
    async def run(self) -> None:
        """Step physics in real time and broadcast telemetry until cancelled.

        Each frame simulates the time that has really passed, so that neither the
        work per frame nor an imprecise sleep slows the simulation down.
        """
        self._running = True
        period = 1.0 / contract.TELEMETRY_HZ
        last = time.perf_counter()
        next_frame = last + period
        longest = max(period, _MAX_CATCH_UP_S / self._speed)
        owed = 0.0  # real time not simulated yet, less than one physics step
        try:
            while self._running:
                await asyncio.sleep(max(0.0, next_frame - time.perf_counter()))
                now = time.perf_counter()
                next_frame = max(next_frame + period, now)
                self._frame_s = min(now - last, longest)
                last = now
                owed += self._frame_s
                substeps = int(owed / self._robot.dt)
                if substeps == 0:
                    continue
                owed -= substeps * self._robot.dt
                try:
                    for _ in range(self._speed):
                        playing = self.rec_state == contract.REC_PLAYING
                        frame = self._tick(substeps)
                        for watch in tuple(self.watchers):
                            watch()
                        if playing and self.rec_state != contract.REC_PLAYING:
                            break  # show the last frame of the recording
                    await self._broadcast(frame)
                    sounds, self._sounds = self._sounds, []
                    for name, volume in sounds:
                        if volume is None:
                            volume = self.output_volume
                        await self._broadcast(contract.sound_message(name, volume))
                    if self._preview_until is not None and self._t >= self._preview_until:
                        self._preview_until = None
                        await self.broadcast_state()
                    if new := self.traffic.take_new():
                        await self._broadcast(
                            contract.traffic_message(new, everything=False)
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # keep the loop alive on errors
                    await self._safe_broadcast(
                        {"type": contract.MSG_ERROR, "message": str(exc)}
                    )
        except asyncio.CancelledError:
            pass
        finally:
            self._running = False

    def stop(self) -> None:
        self._running = False

    def _tick(self, substeps: int) -> dict:
        """Advance one telemetry frame and return the message to broadcast."""
        gaze_err = self._advance(substeps)
        self._t += substeps * self._robot.dt
        if self.reminders.update(self._t):
            self.play_sound(contract.SOUND_NOTIFICATION)
            self._idle_since = self._t  # not idle while the sound plays
        self._lights.update(self._t, self._update_period())
        self._update_reactions()
        self._update_sleep()
        mouth_open = self._mouth_open()
        if self.rec_state == contract.REC_PLAYING:
            return self._tick_playback()  # only what is shown comes from the recording
        present = dict(
            expression=self.expression,
            mouth_open=mouth_open,
            speech_text=self.speech_text,
            speaking=self.speaking,
            spoken_text=self.spoken_text,
            leds=self.leds,
            avatar=self._avatar_frame(self.speaking),
            reminder=self._reminder_notice(),
            **self._targets(),
        )
        if self.rec_state == contract.REC_PAUSED:
            return self._recorded_frame(self._play_idx, **present)

        looks_around = self.mode == contract.MODE_IDLE and not self.is_product
        pan_vel, tilt_vel = self._robot.qvel
        pan_torque, tilt_torque = self._robot.joint_torque
        frame = contract.telemetry_frame(
            t=self._t,
            pan=self._robot.pan,
            tilt=self._robot.tilt,
            pan_vel=pan_vel,
            tilt_vel=tilt_vel,
            pan_torque=pan_torque,
            tilt_torque=tilt_torque,
            stall=self._robot.servo_spec.stall_torque_Nm,
            gaze_err=gaze_err,
            rec_state=self.rec_state,
            frame_idx=len(self._frames),
            rec_len=len(self._frames),
            eyes=self._idle.gaze if looks_around else None,
            **present,
        )
        if self.rec_state == contract.REC_RECORDING:
            self._frames.append(tuple(frame[f] for f in contract.TELEMETRY_FIELDS))
            frame["frame_idx"] = len(self._frames)
            frame["rec_len"] = len(self._frames)
        return frame

    def _advance(self, substeps: int) -> float | None:
        """Drive the head for one frame; return gaze error (deg) or None.

        The servo speed limit is applied per physics step: the controller moves
        its command by one timestep's worth of travel on each call.
        """
        mode = contract.MODE_MANUAL if self._reacting else self.mode
        if self._motion is not None:
            self._motion.period_s = self._update_period()
        if mode == contract.MODE_GAZE:
            pivot = self._robot.head_pivot()
            pan, tilt, _clamped = ik.gaze_ik(
                self.gaze_target, pivot, self._robot.limits
            )
            gaze_err = self._gaze_error(pivot)
        elif mode == contract.MODE_IDLE and self._motion is not None:
            self._move_idle_head()
            gaze_err = None
        elif mode == contract.MODE_IDLE:
            right, down = self.head_shift
            home = (
                self.manual_pan + math.radians(right),
                self.manual_tilt - math.radians(down),
            )
            fixed = self.head_fixed or self.listening
            pan, tilt = self._idle.target(self._t, home, fixed)
            gaze_err = None
        else:
            pan, tilt = self.manual_pan, self.manual_tilt
            gaze_err = None
        if self._motion is not None and abs(self._robot.pan) > math.pi:
            turned = self._robot.unwind_pan()
            self._controller.shift_pan(turned)
            self._motion.yaw.shift(-math.degrees(turned) * 10)
        if self._motion is not None:
            self._motion.hold(*self._hand)
        for i in range(substeps):
            if mode != contract.MODE_GAZE and self._motion is not None:
                pan, tilt = self._motion.target(self._t + i * self._robot.dt)
            self._controller.command(pan, tilt)
            self._robot.step()
            self._robot.place(*self._hand)
        return gaze_err

    def _mouth_open(self) -> float:
        """Lip-sync mouth aperture (0..1); oscillates while speaking, else 0.

        Ends the utterance once it has elapsed: like the device, the bubble is
        cleared and the face returns to neutral.
        """
        if not self.speaking:
            return 0.0
        if self.voice_level is not None:
            return self.voice_level
        if self._t >= self._speech_until:
            self.show_face("neutral", self.speech_text if self._keeps_bubble else "")
            if self.firmware == contract.FIRMWARE_AI2 and not self.is_product:
                self._pause_ends = self._t + _AFTER_SPEECH_S
            self.speech_stuck = self.wake_word_sleeps = False
            self._reactions.forget_expression(contract.EXPRESSION_NEUTRAL)
            return 0.0
        return 0.5 + 0.5 * math.sin(2.0 * math.pi * 8.0 * self._t)

    @property
    def is_product(self) -> bool:
        return params.MASS_PROFILES[self.profile].m5stack_motion

    @property
    def t(self) -> float:
        """Simulated time (s); starts again at 0 after a reset."""
        return self._t

    def _reminder_notice(self) -> str | None:
        return self.reminders.notices[-1] if self.reminders.notices else None

    def _avatar_frame(self, speaking: bool) -> dict | None:
        """The product's face, or None for the other configurations."""
        if not self.is_product:
            return None
        self._avatar_t += self._frame_s
        return self.avatar.frame(
            self._avatar_t,
            speaking,
            self.agent_screen or self.face_alive,
            self.idle_paused or not self.agent_screen,
        )

    def _gaze_error(self, pivot: np.ndarray) -> float | None:
        desired = self.gaze_target - pivot
        norm = np.linalg.norm(desired)
        if norm < 1e-9:
            return None
        desired = desired / norm
        actual = self._robot.gaze_direction()
        cos = float(np.clip(np.dot(actual, desired), -1.0, 1.0))
        return math.degrees(math.acos(cos))

    def _tick_playback(self) -> dict:
        if not self._frames:
            self.rec_state = contract.REC_IDLE
            return self.state_message()
        frame = self._recorded_frame(
            self._play_idx,
            avatar=self._avatar_frame(speaking=False),
            reminder=self._reminder_notice(),
            **self._targets(),
        )
        self._play_idx = frame["frame_idx"] + 1
        if self._play_idx >= len(self._frames):
            # play() starts again from the top
            self.rec_state = (
                contract.REC_IDLE if self._head_used else contract.REC_PAUSED
            )
        return frame

    def _targets(self) -> dict[str, Sequence[float] | None]:
        manual = (self.manual_pan, self.manual_tilt)
        hand = None
        if self._hand != (None, None):
            hand = [m if h is None else h for h, m in zip(self._hand, manual)]
        return dict(manual=manual, gaze=self.gaze_target.tolist(), hand=hand)

    def _recorded_frame(self, index: int, **present) -> dict:
        """The recorded head, the last one if ``index`` is behind it, with the present rest."""
        index = min(index, len(self._frames) - 1)
        return contract.telemetry_frame(
            stall=self._robot.servo_spec.stall_torque_Nm,
            rec_state=self.rec_state,
            frame_idx=index,
            rec_len=len(self._frames),
            **dict(zip(contract.TELEMETRY_FIELDS, self._frames[index])),
            **present,
        )

    def _leave_recording(self) -> None:
        """Show the present head again, after the end of a recording that plays."""
        self._head_used = True
        if self.rec_state == contract.REC_PAUSED:
            self.rec_state = contract.REC_IDLE

    async def _safe_broadcast(self, msg: dict) -> None:
        try:
            await self._broadcast(msg)
        except Exception:
            pass

    async def broadcast_state(self) -> None:
        """Tell the dashboards about a change made outside their WebSocket."""
        await self._safe_broadcast(self.state_message())

    # -- control message handlers ----------------------------------------- #
    def set_mode(self, mode: str) -> None:
        if mode not in contract.MODES:
            raise ValueError(f"unknown mode: {mode!r}")
        self._leave_recording()
        self.mode = mode
        if mode == contract.MODE_GAZE:
            self._controller.reset_command()
            self._restart_motion()
        elif mode == contract.MODE_IDLE:
            self._restart_motion()
        else:
            self._restart_motion()
            self.set_target(self.manual_pan, self.manual_tilt)

    def _restart_motion(self) -> None:
        """Restart the motion generators from the current head pose."""
        self._reacting = False  # whether a reaction moves the head in another mode
        pose = (self._t, self._robot.pan, self._robot.tilt)
        limits = self._robot.limits
        timing = AI_STACKCHAN_EX if self.firmware in contract.EX_FIRMWARES else AI_STACKCHAN2
        self._idle = IdleMotion(*pose, limits=limits, timing=timing)
        profile = params.MASS_PROFILES[self.profile]
        before = self._motion
        self._motion = HeadMotion(*pose, limits) if profile.m5stack_motion else None
        if self._motion is not None and before is not None:
            self._motion.pitch.limits = before.pitch.limits  # it may have given up
        if self._motion is not None:
            self._idle_head = IdleHead(
                self._t, self._motion.yaw.limits, self._motion.pitch.limits
            )

    def set_target(
        self,
        pan: float | None,
        tilt: float | None,
        spring: tuple[float, float] = DEFAULT_SPRING,
        sync: bool = True,
    ) -> None:
        """Set the manual target (rad), clamped to the joint limits.

        An axis given as None keeps its current movement.
        ``spring`` and ``sync`` (start from the measured pose at standstill, else
        keep the present momentum) only apply to the M5Stack product configuration.
        """
        limits = self._robot.limits
        # Both first: a wrong value must change nothing.
        new_pan = self.manual_pan if pan is None else _finite(pan)
        new_tilt = self.manual_tilt if tilt is None else _finite(tilt)
        self._leave_recording()
        self.manual_pan = min(max(new_pan, limits.pan_min), limits.pan_max)
        self.manual_tilt = min(max(new_tilt, limits.tilt_min), limits.tilt_max)
        if self._motion is not None:
            yaw, pitch = to_device(self.manual_pan, self.manual_tilt)
            now_yaw, now_pitch = to_device(self._robot.pan, self._robot.tilt)
            if pan is not None:
                self._motion.yaw.move(yaw, now_yaw if sync else None, spring, self._t)
            if tilt is not None:
                self._motion.pitch.move(pitch, now_pitch if sync else None, spring, self._t)

    # -- official M5Stack product ------------------------------------------ #
    def head_pose(self) -> tuple[float, float]:
        """Measured (pan, tilt) in rad."""
        return self._robot.pan, self._robot.tilt

    @property
    def head_is_moving(self) -> bool:
        return self._motion is not None and not self._motion.done

    def move_head(
        self,
        yaw: int | None,
        pitch: int | None,
        spring: tuple[float, float],
        sync: bool = True,
    ) -> None:
        """Move in the product's units: 0.1 deg, +yaw left; None = leave alone.

        Switches to manual mode, so that no other motion overrides the move.
        """
        if self.mode != contract.MODE_MANUAL:
            self.manual_pan, self.manual_tilt = self.head_pose()
            self.set_mode(contract.MODE_MANUAL)
        pan, tilt = from_device(yaw or 0, pitch or 0)
        self.set_target(
            None if yaw is None else pan, None if pitch is None else tilt, spring, sync
        )

    def rotate_head(self, velocity: int) -> None:
        """Turn the product's head on and on; ``velocity`` is -1000..1000, +left."""
        if self.mode != contract.MODE_MANUAL:
            self.manual_pan, self.manual_tilt = self.head_pose()
            self.set_mode(contract.MODE_MANUAL)
        if self._motion is None:
            return
        self._leave_recording()
        self._robot.free_pan()
        full_speed = math.degrees(self._robot.servo_spec.no_load_speed_rad_s) * 10
        self._motion.yaw.rotate(rotation_share(velocity) * full_speed)

    def hold_head(self, pan: float | None, tilt: float | None) -> None:
        """Hold the product's head with a hand at these angles (rad); None lets go.

        At rest the head stays where the hand leaves it. During a move the hand is
        stronger than the servos, and the head goes on when it is let go.
        """
        if not self.is_product:
            raise ValueError("首を手で持つ操作は M5Stack 製品版の構成でだけ使えます")
        limits = self._robot.limits
        if pan is not None:
            pan = min(max(_finite(pan), limits.pan_min), limits.pan_max)
        if tilt is not None:
            tilt = min(max(_finite(tilt), limits.tilt_min), limits.tilt_max)
        self._leave_recording()
        self._hand = pan, tilt

    @property
    def busy(self) -> bool:
        """Whether the product updates its head and LEDs only slowly."""
        return self.agent_screen and self.busy_status

    def turn_head(
        self, yaw: int | None, pitch: int | None, spring: tuple[float, float]
    ) -> None:
        """Like :meth:`move_head`, but idle mode stays on and later moves the head again."""
        if self.mode != contract.MODE_IDLE:
            self.move_head(yaw, pitch, spring)
            return
        self._leave_recording()
        self._spring_to(yaw, pitch, spring)

    def _new_reactions(self) -> Reactions:
        return Reactions(self, contract.EXPRESSION_BY_INDEX.index("happy"))

    def _update_reactions(self) -> None:
        if not (self.agent_screen and self.is_product):
            return
        self._reactions.update(self._t)
        if (
            self._reactions.dizzy
            and not self._reacting
            and self.mode == contract.MODE_GAZE
        ):
            self._reactions.face_forward()  # the mode was changed meanwhile
        if self._reacting and not (self._reactions.active or self.head_is_moving):
            self._restart_motion()  # back to the mode's own motion

    def touch(self, intensity: Sequence[int]) -> None:
        """Touch the zones on the head (0-3 each) until the next call."""
        self._reactions.touch(intensity)

    def shake(self) -> None:
        """Shake the body."""
        if self.agent_screen and self.is_product:
            self._reactions.shake()

    def head_angles(self) -> tuple[int, int]:
        """(yaw, pitch) in 0.1 deg, as the product's servos report them."""
        return read_head(*self.head_pose())

    def react_with_head(self, yaw: int, pitch: int, speed: int) -> None:
        """Move for a reaction; gaze mode goes on after it."""
        self._leave_recording()
        spring = spring_for_speed(speed)
        if self.mode == contract.MODE_MANUAL:
            self.move_head(yaw, pitch, spring)
            return
        if self.mode == contract.MODE_IDLE:  # which goes on meanwhile
            self._spring_to(yaw, pitch, spring)
            return
        if not self._reacting:
            self._restart_motion()
            self._reacting = True
        self._spring_to(yaw, pitch, spring)

    def _spring_to(
        self, yaw: int | None, pitch: int | None, spring: tuple[float, float]
    ) -> None:
        """Start a move without changing the manual target; None = leave alone."""
        now_yaw, now_pitch = to_device(*self.head_pose())
        if yaw is not None:
            self._motion.yaw.move(yaw, now_yaw, spring, self._t)
        if pitch is not None:
            self._motion.pitch.move(pitch, now_pitch, spring, self._t)

    def _move_idle_head(self) -> None:
        """Let the idle product's head look around, except while it speaks."""
        if self.speaking or self.idle_paused:
            self._idle_head.restart(self._t)
            return
        self._idle_head.pitch_limits = self._motion.pitch.limits
        move = self._idle_head.next_move(
            self._t, self.head_angles(), self.head_is_moving
        )
        if move is not None and not self._reactions.dizzy:
            yaw, pitch, speed = move
            self._spring_to(yaw, pitch, spring_for_speed(speed))

    def set_leds(
        self, left: tuple[int, int, int], right: tuple[int, int, int]
    ) -> None:
        """Fade to these colours from the present ones."""
        self._lights.move(left, right, self._t)

    def fade_leds(self, side: int, color: tuple[int, int, int]) -> None:
        """Fade one side, 0 for the left one, to this colour."""
        self._lights.move_side(side, color, self._t)

    def set_led_fade(self, side: int, seconds: float) -> None:
        """How long the colour of one side takes to change from now on."""
        self._lights.set_duration(side, seconds, self._t)

    def set_led(self, index: int, color: tuple[int, int, int]) -> None:
        """Change one LED at once."""
        self._lights.set(index, color)

    def _clear_leds(self) -> None:
        self._lights = NeonLights(contract.LED_COUNT)

    @property
    def leds(self) -> list[tuple[int, int, int]]:
        return self._lights.colors

    def _update_period(self) -> float:
        """Time between the updates of the product's head and LEDs."""
        return BUSY_PERIOD_S if self.busy else UPDATE_PERIOD_S

    def _load_product_settings(self) -> None:
        # The device starts with 10 instead of a stored 0.
        self.output_volume = self.memory["output_volume"] or 10
        self.brightness = self.memory["brightness"] or 10

    def set_output_volume(self, volume: int) -> None:
        """Set the product's speaker volume (0-100)."""
        self.output_volume = volume
        self.memory.store(output_volume=volume)

    def set_brightness(self, brightness: int) -> None:
        """Set the brightness (0-100) of the product's screen."""
        self.brightness = brightness
        self.memory.store(brightness=brightness)

    def _update_sleep(self) -> None:
        """Let the product fall asleep on battery after a while without conversation."""
        can_sleep = (
            self.is_product
            and self.agent_screen
            and not self.battery_charging
            and self.conversation in (None, contract.CONVERSATION_IDLE)
            and not self.speaking
            and not self.upgrading
        )
        if not can_sleep:
            self._idle_since = self._t
        if self._asleep and (self.battery_charging or not self.is_product):
            self.wake_up()
        elif not self._asleep and self._t - self._idle_since >= _SLEEP_AFTER_S:
            self._asleep = self.idle_paused = True
            self.show_sleepy()

    def hang_up(self) -> None:
        """Close the connection of the conversation, if there is one."""
        if self.on_hang_up is not None:
            self.on_hang_up()

    def show_status(self, standby: bool = False) -> None:
        """What the product does whenever its AI screen shows a status."""
        self.idle_paused = self.busy_status = not standby
        if self.was_sleepy:
            self.speech_text = ""

    def alert(self, message: str, sound: str) -> None:
        """Show an alert of the product; the caller sets the status and the face."""
        self.speech_text = message
        self.play_sound(sound)

    def wake_up(self) -> None:
        """End the sleep; it moves by itself again only after a conversation."""
        self._idle_since = self._t
        if self._asleep:
            self._asleep = False
            self.show_face("neutral")

    def show_sleepy(self) -> None:
        self.was_sleepy = True
        self.show_face("sleepy")
        self.speech_text = "Zzz…"
        self._lower_head(_SLEEPY_SPEED)

    def _lower_head(self, speed: int) -> None:
        """Tilt the product's head to 0 deg, also in idle mode."""
        self._leave_recording()
        spring = spring_for_speed(speed)
        if self.mode == contract.MODE_IDLE and self._motion is not None:
            _yaw, pitch = to_device(*self.head_pose())
            self._motion.pitch.move(0, pitch, spring, self._t)
        else:
            self.move_head(None, 0, spring)

    async def play_audio(self, opus: bytes, sample_rate: int) -> None:
        """Let the pages play a packet of speech."""
        await self._broadcast(
            contract.audio_message(opus, sample_rate, self.output_volume)
        )

    async def play_pcm(self, pcm: bytes, sample_rate: int, gain: float) -> None:
        """Let the pages play a piece of speech, made quieter by ``gain`` (0..1)."""
        await self._broadcast(contract.pcm_message(pcm, sample_rate, gain))

    async def change_gain(self, gain: float) -> None:
        """Change the gain of the speech that the pages have got by :meth:`play_pcm`."""
        await self._broadcast({"type": contract.MSG_AUDIO_GAIN, "gain": gain})

    async def stop_audio(self) -> None:
        """Let the pages drop the speech that they have not played yet."""
        await self._broadcast({"type": contract.MSG_STOP_AUDIO})

    def play_sound(self, name: str, volume: int | None = None) -> None:
        """Let the pages play a sound effect with the next frame.

        Without a ``volume`` (0-100), that of the official product counts.
        """
        self._sounds.append((name, volume))

    async def show_video(self, shown: bool) -> None:
        """Show or hide the pictures from the remote control app."""
        self.video_shown = shown
        if shown:  # a page may still have a picture from before a reset
            await self._broadcast(contract.video_frame(self.video_frame))
        await self.broadcast_state()

    async def set_video_frame(self, jpeg: bytes) -> None:
        """Replace the picture; it is kept even while hidden."""
        self.video_frame = jpeg
        await self._broadcast(contract.video_frame(jpeg))

    async def show_preview(self, image: bytes, media_type: str) -> None:
        """Show a picture on top of the face for a while."""
        self._preview_until = self._t + _PREVIEW_S
        self.preview_message = contract.preview_image(image, media_type)
        await self._broadcast(self.preview_message)
        await self.broadcast_state()

    async def take_snapshot(self, quality: int) -> bytes:
        """The screen as JPEG, drawn by a page; empty if no page answers."""
        snapshot_id = next(self._snapshot_ids)
        future = asyncio.get_running_loop().create_future()
        self._snapshots[snapshot_id] = future
        try:
            await self._broadcast(contract.take_snapshot(snapshot_id, quality))
            return await asyncio.wait_for(future, _SNAPSHOT_TIMEOUT_S)
        except TimeoutError:
            return b""
        finally:
            del self._snapshots[snapshot_id]

    def snapshot_taken(self, snapshot_id: int, jpeg: bytes) -> None:
        """A page's answer; the first one counts."""
        future = self._snapshots.get(snapshot_id)
        if future is not None and not future.done():
            future.set_result(jpeg)

    def create_reminder(self, seconds: int, message: str, repeat: bool) -> int:
        return self.reminders.create(self._t, seconds, message, repeat)

    def fix_head(self, fixed: bool) -> None:
        """Keep the idle head at the home pose, or let it look around again."""
        self._leave_recording()
        self.head_fixed = fixed

    def set_gaze(self, x: float, y: float, z: float) -> None:
        self.gaze_target = np.array([_finite(x), _finite(y), _finite(z)], dtype=float)
        self._leave_recording()

    def set_gains(self, kp: float, kv: float) -> None:
        new_kp, new_kv = _finite(kp), _finite(kv)
        if min(new_kp, new_kv) < 0:  # that would drive the head away from its target
            raise ValueError(f"gains must not be negative: {kp!r}, {kv!r}")
        self.kp, self.kv = new_kp, new_kv
        set_pd_gains(self._robot, self.kp, self.kv)

    def set_servo(self, servo: str) -> None:
        if servo not in params.SERVOS:
            raise ValueError(f"unknown servo: {servo!r}")
        self.servo = servo
        self._rebuild()

    def set_profile(self, profile: str) -> None:
        if profile not in params.MASS_PROFILES:
            raise ValueError(f"unknown profile: {profile!r}")
        self._reactions.stop()
        self.profile = profile
        limits = params.MASS_PROFILES[profile].limits
        self.manual_pan = min(max(self.manual_pan, limits.pan_min), limits.pan_max)
        self.manual_tilt = min(max(self.manual_tilt, limits.tilt_min), limits.tilt_max)
        self.monologue_at = None
        self.speech_stuck = self.wake_word_sleeps = False
        self.head_fixed = False
        self._rebuild()

    # -- avatar / speech / device settings (HTTP-compat layer) ------------- #
    def speak(
        self,
        text: str,
        voice: int | str | None = None,
        *,
        bubble: bool | None = None,
        waits: bool = False,
    ) -> float:
        """Begin a (silent) utterance: happy face, text + lip-sync until its end.

        If ``bubble`` is false the bubble stays as it is, by default if ``like_device``
        (which the official product ignores).

        ``waits`` tells that the main loop of AI_StackChan2 says it, not ``/speech``: it
        waits for the end, which never comes if ``speech_fails``.

        Returns the chosen utterance duration in seconds. Audio is not produced;
        this emulates the interface so external apps behave as with a real device.
        """
        text = str(text)
        if bubble is None:
            bubble = self.is_product or not self.like_device
        if voice is not None:
            self.set_voice(voice)
        if self.speech_fails and self.firmware == contract.FIRMWARE_AI2 and not self.is_product:
            if self.speaking:  # that goes on
                self.set_expression(contract.EXPRESSION_BY_INDEX.index("happy"))
            else:
                self.show_face("happy", self.speech_text)
            if waits:
                self.speech_stuck = self.wake_word_sleeps = True
                self.utterances += 1
            return 0.0
        self.show_face("happy", text if bubble else self.speech_text)
        self.speaking = True
        self.utterances += 1
        self._keeps_bubble = not bubble
        self.last_speech = self._spoken_text = text
        # The device speaks until the end of the sound, however long that is.
        duration = max(_SHORTEST_SPEECH_S, _SPEECH_S_PER_CHARACTER * len(text))
        self._speech_until = self._t + duration
        return duration

    def set_voice(self, voice: int | str) -> None:
        """Select the TTS voice; values that are not numbers are ignored."""
        try:
            self.voice = int(voice)
        except (TypeError, ValueError):
            pass

    def show_face(self, expression: str, bubble: str = "") -> None:
        """Set the expression by name and the bubble text, ending any utterance."""
        self.speaking = False
        self._spoken_text = ""
        self.set_expression(contract.EXPRESSION_BY_INDEX.index(expression))
        self.speech_text = bubble

    @property
    def spoken_text(self) -> str:
        """What it is saying aloud, for the pages to read out."""
        if self.voice_level is not None:
            return ""  # unknown
        return (self._spoken_text or self.speech_text) if self.speaking else ""

    @property
    def occupied(self) -> bool:
        """Whether it listens, thinks or is about to speak."""
        return self._occupied > 0

    @contextlib.contextmanager
    def occupy(self) -> Iterator[None]:
        self._occupied += 1
        try:
            yield
        finally:
            self._occupied -= 1

    def set_battery(self, level: int, charging: bool) -> None:
        if type(level) is not int or not 0 <= level <= 100:
            raise ValueError(f"battery level out of range: {level!r}")
        self.battery_level = level
        self.battery_charging = bool(charging)

    async def wait_until_silent(self) -> None:
        """Wait for the end of the utterance (or until the loop is stopped)."""
        while self.speaking and self._running:
            await asyncio.sleep(1.0 / contract.TELEMETRY_HZ)

    @property
    def is_free(self) -> bool:
        """Whether the device's main loop goes on to the next request."""
        if self.occupied or (self.speaking and self.voice_level is None):
            return False
        return self._t >= self._pause_ends

    async def wait_until_free(self) -> None:
        """Wait until it is silent and not occupied (or the loop is stopped).

        Speech from the server of a conversation does not keep it from anything.
        """
        while self._running and not self.is_free:
            await asyncio.sleep(1.0 / contract.TELEMETRY_HZ)

    def set_expression(self, index: int) -> None:
        idx = int(index)
        if not 0 <= idx < len(contract.EXPRESSION_BY_INDEX):
            raise ValueError(f"expression index out of range: {idx}")
        self.expression = idx
        self.avatar.set_emotion(contract.EXPRESSION_BY_INDEX[idx])

    def set_setting(
        self,
        *,
        volume: int | None = None,
        speaker: int | None = None,
        led: bool | None = None,
    ) -> None:
        if volume is not None:
            self.volume = max(0, min(255, int(volume)))
        if speaker is not None:
            # The device keeps one voice: this also changes the next utterance.
            self.speaker = self.voice = max(0, min(60, int(speaker)))
        if led is not None:
            self.led = bool(led)
        self.memory.store(volume=self.volume, speaker=self.speaker, led=self.led)

    def set_role(self, role: str) -> None:
        """Set the role and, like the device, forget the conversation."""
        self.role = str(role)
        self.role_saved = True
        self.memory.store(role=self.role, role_saved=True)
        self.chat_history = []
        self.chat_messages = []

    def set_api_keys(self, **keys: str) -> None:
        """Replace all keys; like the device, omitted ones become empty.

        Unlike on the device, they are forgotten when the simulator ends.
        """
        self.api_keys = dict(keys)

    def _rebuild(self) -> None:
        """Swap in a fresh robot/controller, preserving targets and gains."""
        self._leave_recording()
        self._robot, self._controller = self._build(self.kp, self.kv)
        self._forget_motion()
        self._restart_motion()

    def _forget_motion(self) -> None:
        self._motion = None
        self._hand = (None, None)

    def reset(self) -> None:
        if self.rec_state == contract.REC_RECORDING:
            self.rec_stop()  # its time would go back to 0
        self._leave_recording()
        self.manual_pan = 0.0
        self.manual_tilt = params.TILT_NEUTRAL
        self._robot.reset(self.manual_pan, self.manual_tilt)
        self._controller.reset_command()
        self._t = 0.0
        self._forget_motion()
        self._restart_motion()
        self.expression = contract.EXPRESSION_NEUTRAL
        self.speech_text = ""
        self.speaking = self.speech_stuck = self.wake_word_sleeps = False
        self._speech_until = self._pause_ends = 0.0
        self.last_speech = self._spoken_text = ""
        self.monologue_at = None
        self.head_fixed = False
        self.avatar = Avatar()
        self._reactions = self._new_reactions()
        self._clear_leds()
        self.reminders = Reminders()
        self._load_product_settings()
        self.video_shown = False
        self.video_frame = b""
        self._preview_until = None
        self.vision_service = ("", "")
        self.caller = self.call_accepted_at = None
        self.toast = ""
        self.laser = False
        self.idle_paused = self._asleep = self.upgrading = False
        self.busy_status = self.was_sleepy = False
        self.main_task.restart()
        self._idle_since = 0.0
        for notify in self.on_reset:
            notify()

    # -- recording / playback --------------------------------------------- #
    def rec_start(self) -> None:
        self._frames = []
        self._play_idx = 0
        self.rec_state = contract.REC_RECORDING

    def rec_stop(self) -> None:
        self.rec_state = contract.REC_IDLE

    def play(self) -> None:
        if not self._frames:
            raise ValueError("no recording to play")
        self._reactions.stop()
        if self._play_idx >= len(self._frames):
            self._play_idx = 0
        self._head_used = False
        self.rec_state = contract.REC_PLAYING

    def pause(self) -> None:
        if self.rec_state == contract.REC_PLAYING:
            self.rec_state = contract.REC_PAUSED

    def seek(self, index: int) -> None:
        if not self._frames:
            raise ValueError("no recording to seek")
        self._play_idx = max(0, min(int(index), len(self._frames) - 1))
        if self.rec_state == contract.REC_IDLE:
            self.rec_state = contract.REC_PAUSED

    def recording_csv(self) -> str:
        buf = io.StringIO()
        buf.write(",".join(contract.TELEMETRY_FIELDS) + "\n")
        for row in self._frames:
            buf.write(
                ",".join("" if v is None else repr(v) for v in row) + "\n"
            )
        return buf.getvalue()

    # -- state ------------------------------------------------------------- #
    def status(self) -> contract.Status:
        pan, tilt = self.head_pose()
        return contract.Status(
            t=self._t,
            profile=self.profile,
            mode=self.mode,
            pan_deg=math.degrees(pan),
            tilt_deg=math.degrees(tilt),
            expression=contract.EXPRESSION_BY_INDEX[self.expression],
            speech_text=self.speech_text,
            speaking=self.speaking,
            last_speech=self.last_speech,
            leds=[list(rgb) for rgb in self.leds],
            reminder=self._reminder_notice(),
            wifi_ssid=self.wifi_ssid,
        )

    def _call(self) -> dict | None:
        if self.caller is None:
            return None
        start = self.call_accepted_at
        return {
            "caller": self.caller,
            "accepted": start is not None,
            "elapsed_s": 0.0 if start is None else self._t - start,
        }

    def state_message(self) -> dict:
        return contract.state_frame(
            mode=self.mode,
            servo=self.servo,
            profile=self.profile,
            firmware=self.firmware,
            page=self.page,
            page_turn=self.page_turn,
            panel=self.panel,
            kp=self.kp,
            kv=self.kv,
            rec_state=self.rec_state,
            rec_len=len(self._frames),
            listening=self.listening,
            recording=self.recording,
            monologue=self.monologue_at is not None,
            head_fixed=self.head_fixed,
            brightness=self.brightness if self.is_product else self.screen_brightness,
            video_shown=self.video_shown and self.is_product,
            preview_shown=self._preview_until is not None and self.is_product,
            call=self._call() if self.is_product else None,
            toast=self.toast if self.is_product else "",
            setup_id=self.setup_id if self.is_product else None,
            laser=self.laser,
            conversation=(
                self.conversation
                if self.is_product or self.firmware == contract.FIRMWARE_EX_LIVE
                else None
            ),
            battery_level=self.battery_level,
            battery_charging=self.battery_charging,
            speech_fails=self.speech_fails,
        )
