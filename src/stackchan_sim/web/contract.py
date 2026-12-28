"""Shared interface contract between the web backend and the three.js frontend.

This module is the single source of truth for:

1. ``model_metadata()`` -- the JSON payload served at ``GET /api/model``. The
   frontend uses it to build the kinematic tree and run forward kinematics, so
   that ``params`` stays the only place physical constants are defined.
2. :class:`Status` -- served at ``GET /api/status.json`` for tests of external apps.
3. The WebSocket message protocol (``/ws``), documented below and expressed as
   string ``type`` constants plus the :func:`telemetry_frame` builder.

Both the backend (Agent A) and the frontend (Agent B) depend ONLY on this file's
shapes, allowing them to be implemented in parallel.

--------------------------------------------------------------------------------
WebSocket protocol
--------------------------------------------------------------------------------
Client -> server messages (JSON objects), discriminated by ``type``:

    {"type": "set_mode",    "mode": "manual" | "gaze" | "idle"}
    {"type": "set_target",  "pan": <rad>, "tilt": <rad>, "speed"?: 0-1000}        # manual; idle centre;
                                  # null: that axis goes on as it is
    {"type": "set_gaze",    "x": <m>, "y": <m>, "z": <m>}       # gaze mode, world
    {"type": "set_servo",   "servo": <servo key>}               # rebuilds model
    {"type": "set_profile", "profile": <profile key>}           # rebuilds model
    {"type": "set_gains",   "kp": <float>, "kv": <float>}   # from 0 on
    {"type": "reset"}                                           # ends a recording
    {"type": "rec_start"}
    {"type": "rec_stop"}
    {"type": "play"}                                            # replay recording
    {"type": "pause"}
    {"type": "seek",        "index": <int>}                     # timeline scrub
    {"type": "press", "area": "listen" | "monologue" | "battery" | "head"}
                                  # areas of the touch screen of AI_StackChan2 or,
                                  # in EX_AREAS and EX_LIVE_AREAS, of the builds of
                                  # AI_StackChan_Ex, which ignore those that their
                                  # page does not have
    {"type": "press", "area": "accept" | "decline" | "end_call" | "face" | "toast"}
                                  # official product under remote control: the buttons
                                  # of a call, the face (stops a dance), or the error
                                  # on the screen (closes it); with a
                                  # conversation server: the face (talk or stop)
    {"type": "mic_audio", "opus": <base64>}                     # one packet, 16 kHz mono,
                                  # 60 ms; while "conversation" is "listening"
    {"type": "mic_pcm", "pcm": <base64>}                        # the same for
                                  # FIRMWARE_EX_LIVE: 20 ms of 16 bit PCM, 24 kHz mono
    {"type": "recorded"}                                        # AI_StackChan2: the mic
                                  # stopped; the STT result follows
    {"type": "user_utterance", "text": <str>}                   # mic->STT result; ""
                                  # after "listen" if nothing was understood
    {"type": "set_battery", "level": 0-100, "charging": <bool>} # what "battery" says
    {"type": "set_speech_fails", "on": <bool>}  # AI_StackChan2: the speech service gives
                                  # no sound from now on
    {"type": "dismiss_reminder"}                                # OK on the notice
    {"type": "touch", "intensity": [0-3, 0-3, 0-3]}             # official product: head
                                                    # touch zones, until the next message
    {"type": "shake"}                                           # official product: body
    {"type": "hold_head", "pan": <rad> | null, "tilt": <rad> | null}  # official product:
                                  # a hand holds the head there; null lets go
    {"type": "clear_traffic"}                                   # empty the log
    {"type": "snapshot", "id": <int>, "jpeg": <base64>}         # answer to "take_snapshot"

Server -> client messages:

    telemetry_frame(...)  ->  {"type": "telemetry", ...}        # ~60 Hz, see below
    {"type": "state", "mode": ..., "servo": ..., "profile": ...,
                      "firmware": <one of FIRMWARES>,
                      "page": <key of EX_AREAS; null unless AI_StackChan_Ex>,
                      "page_turn": 0 | 1 | -1,  # the face slides out: to the next page
                                  # (to the left) or the previous one
                      "panel": <text of the window over the face; "" if hidden>,
                      "kp": ..., "kv": ..., "rec_state": ...,
                      "rec_len": <int>, "listening": <bool>,
                      "recording": <bool>, # AI_StackChan2 and _Ex: false once the page
                                  # has to stop the mic, still "listening" for the text
                      "monologue": <bool>, "head_fixed": <bool>,
                      "brightness": 0-100 (screen), "video_shown": <bool>,
                      "preview_shown": <bool>,
                      "call": null | {"caller": <str>, "accepted": <bool>,
                                      "elapsed_s": <s since accepted, or 0>},
                                      # hides the face until accepted
                      "conversation": null (no server) | "idle" | "connecting"
                                      | "listening" | "speaking"
                                      | "activating" (asks where the server is),
                      "toast": <str> (error on the screen, "" = none),
                      "setup_id": null | <str> (what the Wi-Fi setup app shows),
                      "laser": <bool> (official product),
                      "battery_level": <int>, "battery_charging": <bool>,
                      "speech_fails": <bool>}
                                                                # on change / on connect
    {"type": "video_frame", "jpeg": <base64>}  # "" = none; official product: the
                      # latest picture from the remote control app, over the face while
                      # "video_shown" (also on connect, if there is one)
    {"type": "preview_image", "image": <data URL>}  # official product: a picture for the
                      # width of the screen, on top of the face while "preview_shown"
                      # (also on connect, if there was one)
    {"type": "take_snapshot", "id": <int>, "quality": 1-100}  # official product: send a
                      # "snapshot" of the screen as JPEG
    {"type": "audio", "opus": <base64>, "sample_rate": <Hz>, "volume": 0-100}
                      # official product: a packet of speech to play now, in order
    {"type": "audio_pcm", "pcm": <base64>, "sample_rate": <Hz>, "gain": 0-1}
                      # FIRMWARE_EX_LIVE: the same in 16 bit PCM, mono
    {"type": "audio_gain", "gain": 0-1}  # changes it for what is still playing
    {"type": "stop_audio"}  # both: drop the speech not played yet
    {"type": "sound", "name": <one of SOUNDS>, "volume": 0-100}
                      # official product: a short sound effect to play now
    {"type": "error", "message": <str>}
    {"type": "traffic", "all": <bool>, "entries": [...]}        # messages of external
                      # apps, oldest first; "all": the whole log (on connect and when
                      # cleared), else new entries. Also at GET /api/traffic.json as
                      # {"entries": [...]}. One entry (see web/traffic.py):
        {"id": <int, increasing>, "time": <s since 1970>,
         "channel": "http" (AI_StackChan2 API) | "mcp" | "remote" | "agent"
                      | "radio" | "llm" (only failed requests to the LLM server),
         "title": <str>, "result": <str>, "ok": <bool>,
         "request": <str>, "response": <str>}

``rec_state`` is one of ``REC_IDLE``, ``REC_RECORDING``, ``REC_PLAYING``,
``REC_PAUSED``.
"""

from __future__ import annotations

import base64
from collections.abc import Sequence
from dataclasses import dataclass

from .. import params


# --- client -> server message types ---------------------------------------- #
MSG_SET_MODE = "set_mode"
MSG_SET_TARGET = "set_target"
MSG_SET_GAZE = "set_gaze"
MSG_SET_SERVO = "set_servo"
MSG_SET_PROFILE = "set_profile"
MSG_SET_GAINS = "set_gains"
MSG_RESET = "reset"
MSG_REC_START = "rec_start"
MSG_REC_STOP = "rec_stop"
MSG_PLAY = "play"
MSG_PAUSE = "pause"
MSG_SEEK = "seek"
MSG_RECORDED = "recorded"
MSG_USER_UTTERANCE = "user_utterance"
MSG_PRESS = "press"
MSG_SET_BATTERY = "set_battery"
MSG_SET_SPEECH_FAILS = "set_speech_fails"
MSG_DISMISS_REMINDER = "dismiss_reminder"
MSG_TOUCH = "touch"
MSG_SHAKE = "shake"
MSG_HOLD_HEAD = "hold_head"
MSG_CLEAR_TRAFFIC = "clear_traffic"
MSG_MIC_AUDIO = "mic_audio"
MSG_MIC_PCM = "mic_pcm"
MSG_SNAPSHOT = "snapshot"

# --- server -> client message types ---------------------------------------- #
MSG_TELEMETRY = "telemetry"
MSG_STATE = "state"
MSG_ERROR = "error"
MSG_TRAFFIC = "traffic"
MSG_VIDEO_FRAME = "video_frame"
MSG_PREVIEW_IMAGE = "preview_image"
MSG_TAKE_SNAPSHOT = "take_snapshot"
MSG_AUDIO = "audio"
MSG_AUDIO_PCM = "audio_pcm"
MSG_AUDIO_GAIN = "audio_gain"
MSG_STOP_AUDIO = "stop_audio"
MSG_SOUND = "sound"

# --- sound effects ---------------------------------------------------------- #
SOUND_NOTIFICATION = "notification"  # a reminder is due
SOUND_SHUTTER = "shutter"
SOUND_ALERT = "alert"  # the conversation server sent an alert
SOUND_ERROR = "error"
SOUND_UPGRADE = "upgrade"
SOUND_SUCCESS = "success"  # the product knows its conversation server
# The firmwares of AI_StackChan have only beeps.
SOUND_BEEP = "beep"  # a press was noticed
SOUND_LOW_BEEP = "low_beep"
SOUND_ALARM = "alarm"  # 6 s of beeps
SOUNDS = (
    SOUND_NOTIFICATION, SOUND_SHUTTER, SOUND_ALERT, SOUND_ERROR, SOUND_UPGRADE,
    SOUND_SUCCESS,
    SOUND_BEEP, SOUND_LOW_BEEP, SOUND_ALARM,
)

# --- modes & recording states ---------------------------------------------- #
MODE_MANUAL = "manual"
MODE_GAZE = "gaze"
MODE_IDLE = "idle"  # small random head motion, as on an idle device
MODES = (MODE_MANUAL, MODE_GAZE, MODE_IDLE)

REC_IDLE = "idle"
REC_RECORDING = "recording"
REC_PLAYING = "playing"
REC_PAUSED = "paused"

# --- firmware of the robot, unless it is the official product ----------------- #
FIRMWARE_AI2 = "ai-stackchan2"
FIRMWARE_EX = "ai-stackchan-ex"
FIRMWARE_EX_LIVE = "ai-stackchan-ex-realtime"  # its default build
FIRMWARES = (FIRMWARE_AI2, FIRMWARE_EX, FIRMWARE_EX_LIVE)
EX_FIRMWARES = (FIRMWARE_EX, FIRMWARE_EX_LIVE)

# --- touch screen of AI_StackChan2 ------------------------------------------ #
AREA_LISTEN = "listen"  # top: start a voice conversation
AREA_MONOLOGUE = "monologue"  # left: talk to itself every 40-69 s, or stop
AREA_BATTERY = "battery"  # right: say the battery level
AREA_HEAD = "head"  # middle: keep the idle head facing forward, or stop
AREA_WAKEWORD = "wakeword"  # button A: use the wake word, or stop
AREA_WAKEWORD_NEW = "wakeword_new"  # button B, held: register a wake word
AREA_WAKEWORD_VOICE = "wakeword_voice"  # no button: the user says the wake word
SCREEN_AREAS = (
    AREA_LISTEN, AREA_MONOLOGUE, AREA_BATTERY, AREA_HEAD,
    AREA_WAKEWORD, AREA_WAKEWORD_NEW, AREA_WAKEWORD_VOICE,
)

# --- touch screen and buttons of AI_StackChan_Ex, by page --------------------- #
AREA_QR = "qr"  # right: show or hide the QR code of its address
AREA_TAB_SYSTEM = "tab_system"
AREA_TAB_AI = "tab_ai"
AREA_VOLUME_DOWN = "volume_down"
AREA_VOLUME_TEST = "volume_test"
AREA_VOLUME_UP = "volume_up"
AREA_NEXT_PAGE = "next_page"  # flick to the left, on every page
AREA_PREVIOUS_PAGE = "previous_page"  # flick to the right
PAGE_TALK = "talk"
PAGE_STATUS = "status"
PAGE_VOLUME = "volume"
EX_AREAS = {  # the pages in the order of AREA_NEXT_PAGE
    PAGE_TALK: (
        AREA_LISTEN, AREA_QR, AREA_WAKEWORD, AREA_WAKEWORD_NEW, AREA_WAKEWORD_VOICE,
    ),
    PAGE_STATUS: (AREA_TAB_SYSTEM, AREA_TAB_AI),
    PAGE_VOLUME: (AREA_VOLUME_DOWN, AREA_VOLUME_TEST, AREA_VOLUME_UP),
}
# With FIRMWARE_EX_LIVE, AREA_LISTEN begins and ends a conversation, and AREA_HEAD lets the
# head move, or stops it.
EX_LIVE_AREAS = {**EX_AREAS, PAGE_TALK: (AREA_LISTEN, AREA_HEAD, AREA_QR)}

# --- touch screen of the official product under remote control --------------- #
AREA_ACCEPT = "accept"  # answer the call
AREA_DECLINE = "decline"
AREA_END_CALL = "end_call"
AREA_FACE = "face"  # stops a dance
AREA_TOAST = "toast"  # closes the error on the screen
REMOTE_AREAS = (AREA_ACCEPT, AREA_DECLINE, AREA_END_CALL, AREA_FACE, AREA_TOAST)

# --- wireless apps of the official product ------------------------------------ #
# WebSockets that stand in for its radio while one of these apps is open.
#
# ESPNOW_PATH + "?channel=1": binary messages are ESP-NOW packets. Everybody on the
# same channel hears them, except their sender.
#
# BLE_PATH: being connected is a Bluetooth connection; the robot takes one at a time.
# It starts with ``ble_advertisement``. Then each request
#     {"op": "read", "characteristic": <uuid>}
#     {"op": "write", "characteristic": <uuid>, "value": <base64>}
# gets a ``ble_answer`` whose "status" is 0 or an error of the attribute protocol.
# "subscribe" and "unsubscribe" ask for the notifications of a characteristic, or end
# them; a ``ble_notification`` can come at any time, also before an answer.
APP_ESPNOW = "espnow"
APP_DANCE = "dance"
APP_SETUP = "setup"
PRODUCT_APPS = (APP_ESPNOW, APP_DANCE, APP_SETUP)
ESPNOW_RECEIVER = "receiver"
ESPNOW_SENDER = "sender"
ESPNOW_ROLES = (ESPNOW_RECEIVER, ESPNOW_SENDER)
ESPNOW_PATH = "/radio/espnow"
BLE_PATH = "/radio/ble"
BLE_READ = "read"
BLE_WRITE = "write"
BLE_SUBSCRIBE = "subscribe"
BLE_UNSUBSCRIBE = "unsubscribe"
BLE_OPS = (BLE_READ, BLE_WRITE, BLE_SUBSCRIBE, BLE_UNSUBSCRIBE)
BLE_NOTIFY = "notify"

# --- conversation of the official product ------------------------------------ #
CONVERSATION_ACTIVATING = "activating"  # asks where the conversation server is
CONVERSATION_IDLE = "idle"
CONVERSATION_CONNECTING = "connecting"
CONVERSATION_LISTENING = "listening"
CONVERSATION_SPEAKING = "speaking"

# --- avatar expressions ---------------------------------------------------- #
# Index -> expression name mapping matching the AI_StackChan2 ``GET /face``
# behaviour: the integer query arg ``expression`` (0-5) maps as below. NOTE this
# ordering differs from the m5stack-avatar `enum class Expression` declaration
# order; we follow the /face behaviour for interoperability.
EXPRESSION_BY_INDEX = ("neutral", "happy", "sleepy", "doubt", "sad", "angry")
EXPRESSION_NEUTRAL = 0

# Default actuator gains for the web session (match model.build_mjcf defaults).
DEFAULT_KP = 3.0
DEFAULT_KV = 0.05

# RGB LEDs on the body of the official M5Stack product (left 6, then right 6).
LED_COUNT = 12

# Telemetry broadcast rate (Hz).
TELEMETRY_HZ = 60

# Ordered telemetry field names (used for CSV export column order).
TELEMETRY_FIELDS = (
    "t",
    "pan",
    "tilt",
    "pan_vel",
    "tilt_vel",
    "pan_torque",
    "tilt_torque",
    "gaze_err",
)


@dataclass(frozen=True)
class Status:
    """What the robot is doing, for programs that check the effect of their requests."""

    t: float  # simulated time, s
    profile: str
    mode: str  # one of MODES
    pan_deg: float  # measured head angles in the simulator's convention
    tilt_deg: float
    expression: str  # one of EXPRESSION_BY_INDEX
    speech_text: str  # the bubble, also while thinking; empty when hidden
    speaking: bool
    last_speech: str  # the latest utterance, kept after it ends; empty before any
    leds: list[list[int]]  # [r, g, b] (0-255) of each body LED
    reminder: str | None  # the notice on screen
    wifi_ssid: str = ""  # the network that the product's setup app joined


def telemetry_frame(
    *,
    t: float,
    pan: float,
    tilt: float,
    pan_vel: float,
    tilt_vel: float,
    pan_torque: float,
    tilt_torque: float,
    stall: float,
    gaze_err: float | None = None,
    rec_state: str = REC_IDLE,
    frame_idx: int = 0,
    rec_len: int = 0,
    expression: int = EXPRESSION_NEUTRAL,
    mouth_open: float = 0.0,
    speech_text: str = "",
    speaking: bool = False,
    spoken_text: str = "",
    leds: Sequence[Sequence[int]] = (),
    reminder: str | None = None,
    avatar: dict | None = None,
    manual: Sequence[float] = (),
    gaze: Sequence[float] = (),
    hand: Sequence[float] | None = None,
    eyes: Sequence[float] | None = None,
) -> dict:
    """Build a server->client telemetry message.

    Angles/velocities are radians and rad/s; torques are N*m; ``stall`` is the
    current servo's stall torque (N*m) so the frontend can show a torque/limit
    ratio. ``gaze_err`` is the gaze tracking error in degrees (gaze mode) or None.

    ``expression`` is the avatar expression index (see :data:`EXPRESSION_BY_INDEX`),
    ``mouth_open`` is the lip-sync mouth aperture (0..1), and ``speech_text`` is
    the speech-bubble text (empty when hidden). ``speaking`` is True only while
    something is being spoken aloud, as opposed to a "thinking" bubble, and
    ``spoken_text`` is what is said then, also without a bubble. These drive the
    M5Avatar-style face rendering and are set via the AI_StackChan2-compatible
    HTTP layer (``/face``, ``/speech``).

    ``leds`` is the [r, g, b] (0-255) of each of the :data:`LED_COUNT` body LEDs
    (empty while replaying a recording: keep the last colours), and ``reminder``
    the text of the reminder notice on screen, or None.

    ``manual`` is the target of manual mode, [pan, tilt] in rad, and ``gaze`` that of gaze
    mode, [x, y, z] in m, whoever set them. ``hand`` is where a hand holds the official
    product, [pan, tilt] in rad, or None.

    ``eyes`` is where the idle AI_StackChan2 or _Ex looks on its screen, [right, down] in
    -1..1, or None: the eyes then follow the head.

    While ``rec_state`` is "paused", what concerns the head is that of the recording, and
    the rest that of the present.

    ``avatar`` is the face of the official product, or None to draw the
    m5stack-avatar style face from ``expression`` and ``mouth_open``:
    ``{"left_eye" | "right_eye" | "mouth": {"x", "y": -100..100, "rotation": 0.1 deg,
    "weight": 0..100, "size": -100..100}}``, left as seen by the viewer. The mouth also has "pivot": it
    turns about the centre of a mouth with this weight and the same upper left corner. Plus
    ``"decorations": {"heart": rotation or None, "blush": bool, "dizzy": rotation or
    None}``, where "dizzy" (spirals) replaces the eyes.
    """
    return {
        "type": MSG_TELEMETRY,
        "t": t,
        "pan": pan,
        "tilt": tilt,
        "pan_vel": pan_vel,
        "tilt_vel": tilt_vel,
        "pan_torque": pan_torque,
        "tilt_torque": tilt_torque,
        "stall": stall,
        "gaze_err": gaze_err,
        "rec_state": rec_state,
        "frame_idx": frame_idx,
        "rec_len": rec_len,
        "expression": expression,
        "mouth_open": mouth_open,
        "speech_text": speech_text,
        "speaking": speaking,
        "spoken_text": spoken_text,
        "leds": [list(rgb) for rgb in leds],
        "reminder": reminder,
        "avatar": avatar,
        "manual": list(manual),
        "gaze": list(gaze),
        "hand": None if hand is None else list(hand),
        "eyes": None if eyes is None else list(eyes),
    }


def state_frame(
    *, mode: str, servo: str, profile: str, firmware: str,
    page: str | None, page_turn: int, panel: str, kp: float, kv: float,
    rec_state: str, rec_len: int, listening: bool, recording: bool, monologue: bool,
    head_fixed: bool, brightness: int, video_shown: bool, preview_shown: bool,
    call: dict | None, toast: str, setup_id: str | None, laser: bool, conversation: str | None,
    battery_level: int, battery_charging: bool, speech_fails: bool,
) -> dict:
    """Build a server->client state message (sent on connect and on change).

    ``setup_id`` is what the product's setup app shows while it waits for a phone.
    """
    return {
        "type": MSG_STATE,
        "mode": mode,
        "servo": servo,
        "profile": profile,
        "firmware": firmware,
        "page": page,
        "page_turn": page_turn,
        "panel": panel,
        "kp": kp,
        "kv": kv,
        "rec_state": rec_state,
        "rec_len": rec_len,
        "listening": listening,
        "recording": recording,
        "monologue": monologue,
        "head_fixed": head_fixed,
        "brightness": brightness,
        "video_shown": video_shown,
        "preview_shown": preview_shown,
        "call": call,
        "toast": toast,
        "setup_id": setup_id,
        "laser": laser,
        "conversation": conversation,
        "battery_level": battery_level,
        "battery_charging": battery_charging,
        "speech_fails": speech_fails,
    }


def ble_advertisement(name: str, services: list[str], maker_data: bytes) -> dict:
    """Build the first message of ``BLE_PATH``: what the robot advertises."""
    return {
        "name": name,
        "services": services,
        "manufacturer_data": base64.b64encode(maker_data).decode(),
    }


def ble_answer(op: str, characteristic: str, status: int, value: bytes | None) -> dict:
    """Build the answer to a read (with ``value`` if successful) or write."""
    answer = {"op": op, "characteristic": characteristic, "status": status}
    if value is not None:
        answer["value"] = base64.b64encode(value).decode()
    return answer


def ble_notification(characteristic: str, value: bytes) -> dict:
    """Build the message with the new value of a characteristic."""
    return {
        "op": BLE_NOTIFY,
        "characteristic": characteristic,
        "value": base64.b64encode(value).decode(),
    }


def ble_error(message: str) -> dict:
    """Build the answer to a request that is none of ``BLE_OPS``."""
    return {"op": "error", "message": message}


def traffic_message(entries: list[dict], *, everything: bool) -> dict:
    """Build a server->client message with log entries."""
    return {"type": MSG_TRAFFIC, "all": everything, "entries": entries}


def video_frame(jpeg: bytes) -> dict:
    """Build a server->client message with a received picture."""
    return {"type": MSG_VIDEO_FRAME, "jpeg": base64.b64encode(jpeg).decode()}


def preview_image(image: bytes, media_type: str) -> dict:
    """Build a server->client message with a picture to show for a while."""
    data = base64.b64encode(image).decode()
    return {"type": MSG_PREVIEW_IMAGE, "image": f"data:{media_type};base64,{data}"}


def take_snapshot(snapshot_id: int, quality: int) -> dict:
    """Build a server->client message that asks for a picture of the screen."""
    return {"type": MSG_TAKE_SNAPSHOT, "id": snapshot_id, "quality": quality}


def audio_message(opus: bytes, sample_rate: int, volume: int) -> dict:
    """Build a server->client message with a packet of speech."""
    return {
        "type": MSG_AUDIO,
        "opus": base64.b64encode(opus).decode(),
        "sample_rate": sample_rate,
        "volume": volume,
    }


def pcm_message(pcm: bytes, sample_rate: int, gain: float) -> dict:
    """Build a server->client message with a piece of speech in 16 bit PCM."""
    return {
        "type": MSG_AUDIO_PCM,
        "pcm": base64.b64encode(pcm).decode(),
        "sample_rate": sample_rate,
        "gain": gain,
    }


def sound_message(name: str, volume: int) -> dict:
    """Build a server->client message with a sound effect."""
    return {"type": MSG_SOUND, "name": name, "volume": volume}


def model_metadata() -> dict:
    """Return the JSON-serialisable model description served at /api/model.

    Everything here is derived from :mod:`stackchan_sim.params`, keeping it the
    single source of truth for the frontend's kinematics.
    """
    def link(k: params.LinkKinematics) -> dict:
        return {
            "body_pos": list(k.body_pos),
            "body_quat": list(k.body_quat),  # (w, x, y, z)
            "joint_axis": list(k.joint_axis),
            "parts": parts(k.parts),
        }

    def parts(items: tuple[params.Part, ...]) -> list[dict]:
        return [
            {"mesh": p.mesh, "pos": list(p.pos), "quat": list(p.quat)} for p in items
        ]

    def shape(s: params.RobotShape) -> dict:
        return {
            "base": parts(s.base),
            "links": {"pan": link(s.pan), "tilt": link(s.tilt)},
            # In the head's frame; null = put the face on the front of its mesh.
            "screen": None
            if s.screen is None
            else {
                "pos": list(s.screen.pos),
                "size": list(s.screen.size),
                "glass": s.screen.glass,
            },
            # The rows of body LEDs (left, right) along the head's z axis; the
            # "leds" of the telemetry are divided evenly among them, front first.
            "light_bars": [
                {"pos": list(b.pos), "length": b.length} for b in s.light_bars
            ],
        }

    def limits(lim: params.JointLimits) -> dict:
        return {
            "pan_min": lim.pan_min,
            "pan_max": lim.pan_max,
            "tilt_min": lim.tilt_min,
            "tilt_max": lim.tilt_max,
        }

    return {
        "mesh_scale": params.MESH_SCALE,
        # Gaze convention verified against the model: head local +z is forward,
        # azimuth = -pan, elevation = tilt.
        "gaze_axis_local": [0.0, 0.0, 1.0],
        "limits": {**limits(params.LIMITS), "tilt_neutral": params.TILT_NEUTRAL},
        "servos": {
            key: {
                "name": s.name,
                "stall_torque_Nm": s.stall_torque_Nm,
                "no_load_speed_rad_s": s.no_load_speed_rad_s,
                "mass_kg": s.mass_kg,
                "note": s.note,
            }
            for key, s in params.SERVOS.items()
        },
        "default_servo": params.DEFAULT_SERVO,
        "profiles": {
            key: {
                "name": mp.name,
                "base": mp.base,
                "pan": mp.pan,
                "head": mp.head,
                "total": mp.total,
                "head_fraction": mp.head_fraction,
                "limits": limits(mp.limits),
                # True for the official product: set_target's "speed" has an
                # effect, the body has LEDs, and telemetry has an "avatar".
                "m5stack": mp.m5stack_motion,
                "shape": shape(mp.shape),
            }
            for key, mp in params.MASS_PROFILES.items()
        },
        "default_profile": params.DEFAULT_PROFILE,
    }
