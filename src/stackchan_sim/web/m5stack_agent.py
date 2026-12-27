"""Voice conversation of the official M5Stack StackChan (K151): the device side.

The product's AI agent is xiaozhi: it connects to a conversation server by WebSocket,
sends what the microphone hears and gets back text, emotions, speech and calls of its
MCP tools. :class:`AgentClient` makes the simulator connect the same way, so that a
server can be tested without the robot. Written for this project from the behaviour of
``78/xiaozhi-esp32`` v2.5.2 (``main/application.cc``, ``main/protocols``) and of
``m5stack/StackChan`` (0ba4c6b, ``firmware/main/hal/board/stackchan_display.cc``).

Differences from the device:

* The address of the server is given directly, or a configuration server that the user
  names is asked for it (:mod:`.m5stack_activation`). The device uses MQTT if that server
  offers it; here that isn't possible, and WebSocket is used if it is offered as well.
* Audio stays Opus on its way: the dashboard's page records and plays it. While no page
  sends sound, the server hears silence.
* Nothing wakes it by voice, and characters missing from the font are not requested.
* Notifications ("notify") are ignored. The device plays them only while idle, when its
  WebSocket is closed, so that they can only reach it by MQTT.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import struct
import time
from collections import deque
from collections.abc import Callable
from urllib.parse import urlsplit

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

from . import cjson, contract, m5stack_activation, m5stack_firmware, m5stack_mcp
from .m5stack_main import current_task
from .proxy import proxy_for
from .simloop import SimLoop
from .traffic import CHANNEL_AGENT

_log = logging.getLogger("uvicorn.error")

_FRAME_S = 0.06  # length of one packet of the microphone
_SAMPLE_RATE = 16000
_DEFAULT_SERVER_AUDIO = (24000, 60)  # sample rate, ms per packet
_HELLO_TIMEOUT_S = 10.0
_PRESS_INTERVAL_S = 2.0  # presses sooner after an accepted one are ignored
_MAX_QUEUED_SPEECH = 22  # packets; the device drops more
_MAX_QUEUED_SOUND = 40  # packets of the microphone while the main task is busy
_SETTLE_S = 0.02  # a message waits this long for the one before to be handled
_MIC_GAP_S = 0.5  # without sound from a page for this long, silence is sent
# Three 20 ms frames of digital silence (RFC 6716, code 3 with two bytes each).
_SILENCE = b"\xfb\x03" + b"\xff\xfe" * 3

# The texts of the device's statuses; a server can use them in an alert, too.
_STANDBY, _CONNECTING = "Standby", "Connecting..."
_LISTENING, _SPEAKING = "Listening...", "Speaking..."
#: What these three show instead of their text. The mouth moves for the last.
_STATUS_LEDS = {_STANDBY: (0, 0, 0), _LISTENING: (0, 50, 0), _SPEAKING: (0, 0, 50)}

NOT_CONNECTED_TEXT = "Unable to connect to service, please try again later"
TIMEOUT_TEXT = "Waiting for response timeout"
NO_SERVER_TEXT = "Looking for available service"
CHECKING_TEXT = "Checking for new version..."
CHECK_FAILED_TEXT = "Check for new version failed, will retry in {} seconds: {}"
ACTIVATION_TEXT = "Activation"
LOADING_TEXT = "Logging in..."

_CHECKS = 10  # of the configuration server, if it can't be reached
_FIRST_RETRY_S = 10  # doubled each time
_ACTIVATION_TRIES = 10
_ACTIVATION_WAIT_S, _ACTIVATION_REFUSED_S = 3.0, 10.0
_MAX_CHALLENGE_ROUNDS = 3
_SECOND = 1.0  # shorter in tests
_LONGEST_NAME = 15  # of a setting that the device can keep

# Headers of a packet of sound in the versions 2 and 3 of the protocol: version, type,
# reserved, timestamp and size; type, reserved and size.
_SOUND_HEADERS = {2: struct.Struct("!HHIII"), 3: struct.Struct("!BBH")}

#: Emotions of the server -> the face; others look neutral.
_FACES = {
    "happy": "happy",
    "laughing": "happy",
    "angry": "angry",
    "sad": "sad",
    "crying": "sad",
    "sleepy": "sleepy",
    "doubtful": "doubt",
}


class AgentClient:
    """Lets ``sim`` talk with a conversation server when its face is pressed.

    Most messages are jobs of the device's main task (:mod:`.m5stack_main`). While that
    waits for a server or a tool, messages and presses wait too, and speech is dropped
    unless it is speaking already.
    """

    def __init__(self, sim: SimLoop, server_url: str = "", token: str = "", config_url: str = ""):
        """Talk with ``server_url``, or with the server that ``config_url`` names."""
        self._sim = sim
        #: What the configuration server said last; the device keeps it over a restart.
        self._settings: dict[str, str | int] = {"url": server_url, "token": token}
        self._version = 1  # of the protocol
        self._has_websocket = not config_url  # whether that server has named one
        self._config_url = config_url
        self._has_server = not config_url  # whether the device knows its server
        self._needs_binding = False
        self._activation: asyncio.Task | None = None
        self._restarted = asyncio.Event()
        self._ws: ClientConnection | None = None
        self._greeted = False  # whether _ws has answered the hello in time
        self._session_id = ""
        self._server_audio = _DEFAULT_SERVER_AUDIO
        self._hello = False  # a server's hello that nothing has waited for yet
        self._pressed = False
        self._failed = False  # the device shows no idle state again after an error
        self._mouth_moves = False
        self._last_press = float("-inf")
        self._playing_until = 0.0  # when the speech received so far has been played
        self._last_sound = float("-inf")  # when a page last sent sound
        self._tasks: set[asyncio.Task] = set()
        self._microphone: asyncio.Task | None = None
        self._recording = False  # whether the server has been told to listen
        self._changed = False  # whether _show_state() has yet to follow _enter()
        self._sounds: deque[bytes] = deque(maxlen=_MAX_QUEUED_SOUND)  # to be sent
        sim.main_task.first = self._look_around
        sim.on_reset.append(self._reboot)
        sim.on_hang_up = self._hang_up
        sim.conversation = self._first_state

    @property
    def _first_state(self) -> str:
        if self._config_url:
            return contract.CONVERSATION_ACTIVATING
        return contract.CONVERSATION_IDLE

    async def run(self) -> None:
        """Keep the client usable until cancelled, then hang up."""
        try:
            while True:
                self._restarted.clear()
                if self._config_url:
                    self._activation = self._start(self._activate())
                await self._restarted.wait()
        finally:
            self._sim.main_task.restart()
            ws, self._ws = self._ws, None
            for task in self._tasks:
                task.cancel()
            if ws is not None:
                await ws.close()

    # -- after a start ------------------------------------------------------- #
    async def _activate(self) -> None:
        """Ask the configuration server for the conversation server."""
        self._has_server = self._needs_binding = False
        config = await self._check()
        if self._activation is not asyncio.current_task():
            return  # restarted by an upgrade
        if config is not None and self._needs_binding:
            self._ask_for_binding(config.code)
        else:
            self._set_status(LOADING_TEXT)
            self._has_server = True
            if not self._has_websocket:
                _log.warning("設定サーバーから WebSocket の接続先を受け取れませんでした。"
                             "シミュレータは MQTT には対応していません")
            elif config is not None and config.has_mqtt:
                _log.warning("設定サーバーが MQTT も返しました。実機は MQTT を選びますが、"
                             "シミュレータは WebSocket につなぎます")
            self._sim.speech_text = ""
            self._sim.play_sound(contract.SOUND_SUCCESS)
        self._enter(contract.CONVERSATION_IDLE)
        await self._sim.broadcast_state()

    def _ask_for_binding(self, code: str) -> None:
        """The device restarts into its set-up app here; the simulator tells the user."""
        text = "設定サーバーが、この本体の登録を求めています。"
        if code:
            text += f"番号: {code} "
        text += "登録したら顔を押してください"
        _log.warning(text)
        self._failed = True  # keeps the text on the screen
        self._sim.speech_text = _sendable(text)

    async def _check(self) -> m5stack_activation.Config | None:
        """Ask until there is an answer and no challenge; None if there never is one."""
        sim, failures, rounds, delay = self._sim, 0, 0, _FIRST_RETRY_S
        while True:
            self._set_status(CHECKING_TEXT)
            await sim.broadcast_state()
            try:
                config = await m5stack_activation.fetch(sim, self._config_url)
            except m5stack_activation.ConfigError as exc:
                sim.traffic.add(CHANNEL_AGENT, "設定サーバー", response=str(exc), ok=False)
                failures += 1
                if failures >= _CHECKS:
                    return None
                await self._show_check_error(CHECK_FAILED_TEXT.format(delay, exc))
                await asyncio.sleep(delay * _SECOND)
                delay *= 2
                continue
            failures, delay = 0, _FIRST_RETRY_S
            self._accept(config)
            if config.firmware_url is not None:
                await m5stack_firmware.upgrade(sim, config.firmware_url, config.firmware_version)
                if self._activation is not asyncio.current_task():
                    return None
                sim.upgrading = False
            self._needs_binding = config.needs_binding
            if config.needs_binding or config.challenge is None:
                return config
            self._set_status(ACTIVATION_TEXT)
            rounds += 1
            if rounds > _MAX_CHALLENGE_ROUNDS:
                self._needs_binding = True
                return config
            await sim.broadcast_state()
            await self._answer_challenge()

    def _accept(self, config: m5stack_activation.Config) -> None:
        self._has_websocket = config.websocket is not None
        # Nobody else should see secrets on the dashboard, whatever their names are.
        shown = {
            name: value if name == "version" else _public(str(value)) if name == "url" else "***"
            for name, value in (config.websocket or {}).items()
        }
        for name in shown:
            if len(name.encode()) > _LONGEST_NAME:
                _log.warning("設定サーバーの websocket の %s は名前が長すぎます (15文字まで)。"
                             "実機は保存できずに再起動すると考えられます", _sendable(name))
        text = json.dumps({"websocket": shown}, ensure_ascii=False)
        self._sim.traffic.add(CHANNEL_AGENT, "設定サーバー", response=text)
        self._settings.update(config.websocket or {})

    async def _show_check_error(self, text: str) -> None:
        self._sim.show_status()
        self._show_face("neutral")
        self._sim.alert(_sendable(text), contract.SOUND_ERROR)
        await self._sim.broadcast_state()

    async def _answer_challenge(self) -> None:
        for _ in range(_ACTIVATION_TRIES):
            result = await m5stack_activation.activate(self._sim, self._config_url)
            if result == m5stack_activation.ACTIVATED:
                return
            waiting = result == m5stack_activation.WAITING
            await asyncio.sleep(_ACTIVATION_WAIT_S if waiting else _ACTIVATION_REFUSED_S)

    # -- what the user does -------------------------------------------------- #
    async def press(self) -> None:
        """Press the face: start a conversation, interrupt speech, or end it."""
        if self._sim.conversation == contract.CONVERSATION_ACTIVATING:
            return  # the screen takes presses only after its first "Standby"
        now = time.perf_counter()
        if self._sim.reminders.notices or now - self._last_press < _PRESS_INTERVAL_S:
            return  # a notice covers the face
        self._last_press = now
        self._pressed = True
        self._sim.main_task.wake()

    async def hear(self, opus: bytes) -> None:
        """Pass on one packet of sound from a page's microphone."""
        self._last_sound = time.perf_counter()
        self._record(opus)

    def _record(self, opus: bytes) -> None:
        if self._recording:  # a full queue loses its oldest packet
            self._sounds.append(opus)
            self._sim.main_task.wake()

    async def _look_around(self) -> None:
        """What the main task does between batches of jobs."""
        if self._changed:
            self._changed = False
            await self._show_state()
        if self._pressed:
            self._pressed = False
            await self._handle_press()
        while self._sounds:
            await self._send_raw(self._pack(self._sounds.popleft()))

    async def _handle_press(self) -> None:
        sim = self._sim
        if sim.conversation == contract.CONVERSATION_IDLE:
            if sim.upgrading:
                return
            if not self._has_server:
                if self._needs_binding and self._activation.done():
                    self._failed = False
                    self._enter(contract.CONVERSATION_ACTIVATING)
                    self._restarted.set()
                return
            if self._ws is not None and self._greeted:
                self._enter(contract.CONVERSATION_LISTENING)
                return
            self._enter(contract.CONVERSATION_CONNECTING)
            sim.main_task.schedule(self._connect)
        elif sim.conversation == contract.CONVERSATION_SPEAKING:
            await self._send({"type": "abort"})
        elif sim.conversation == contract.CONVERSATION_LISTENING:
            self._hang_up()

    # -- the connection ------------------------------------------------------ #
    def _start(self, coroutine) -> asyncio.Task:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _hang_up(self) -> None:
        """Close the connection; what follows from it is a job for later."""
        if self._ws is not None:
            self._start(self._ws.close())

    async def _connect(self) -> None:
        """Connect to the server and start to listen."""
        if self._sim.conversation != contract.CONVERSATION_CONNECTING:
            return
        self._hang_up()  # a server that was too slow may still be there
        self._ws, self._greeted = None, False
        url, token, version = (self._settings.get(name) for name in ("url", "token", "version"))
        url = url if isinstance(url, str) else ""
        if not self._has_websocket:
            await self._show_error(NO_SERVER_TEXT)
            return
        if isinstance(version, int) and version != 0:
            self._version = version
        headers = {
            "Protocol-Version": str(self._version),
            "Device-Id": m5stack_mcp.MAC,
            "Client-Id": self._sim.memory.uuid,
        }
        if isinstance(token, str) and token:
            headers["Authorization"] = token if " " in token else f"Bearer {token}"
        try:
            ws = await connect(
                url,
                additional_headers=headers,
                ping_interval=None,
                max_size=None,
                close_timeout=1,
                proxy=proxy_for(url),
            )
        except (OSError, ValueError, WebSocketException):  # ValueError: a bad address
            await self._show_error(NOT_CONNECTED_TEXT, url)
            return
        self._ws = ws
        hello = {
            "type": "hello",
            "version": self._version,
            "features": {"mcp": True, "glyph_push": False},
            "transport": "websocket",
            "audio_params": {
                "format": "opus",
                "sample_rate": _SAMPLE_RATE,
                "channels": 1,
                "frame_duration": int(_FRAME_S * 1000),
            },
        }
        await self._send_raw(json.dumps(hello, separators=(",", ":")))
        self._start(self._receive(ws))
        # Even if the server hangs up meanwhile.
        end = time.perf_counter() + _HELLO_TIMEOUT_S
        while not self._hello:
            if time.perf_counter() >= end:
                await self._show_error(TIMEOUT_TEXT)
                return
            await asyncio.sleep(0.005)
        self._hello, self._greeted = False, True
        self._enter(contract.CONVERSATION_LISTENING)

    async def _show_error(self, text: str, url: str = "") -> None:
        """End the attempt to connect. The connection stays if there is one."""
        self._failed = True
        public = f"{text} {_public(url)}".rstrip()
        _log.warning("会話サーバーに接続できませんでした: %s", public)
        self._sim.traffic.add(CHANNEL_AGENT, "エラー", response=public, ok=False)
        if url:
            text += f"\n{url}"
        self._enter(contract.CONVERSATION_IDLE)
        self._sim.show_status()
        self._show_face("neutral")
        self._sim.alert(text, contract.SOUND_ERROR)
        await self._sim.broadcast_state()

    async def _notice_the_end(self) -> None:
        """A job for when a connection has ended, even if there is a new one."""
        self._sim.speech_text = ""
        self._sim.upgrading = False  # an upgrade during a conversation has failed
        if self._sim.conversation != contract.CONVERSATION_IDLE:
            self._enter(contract.CONVERSATION_IDLE)

    def _enter(self, state: str) -> None:
        """Change the state. It shows once the main task has done its batch of jobs."""
        if self._sim.conversation != state:
            self._sim.conversation = state
            self._changed = True
            self._sim.main_task.wake()

    async def _show_state(self) -> None:
        """Follow the state with the screen, the LED and the sound, as the device does."""
        sim, state = self._sim, self._sim.conversation
        if state != contract.CONVERSATION_IDLE:
            sim.wake_up()
        elif not self._failed:
            self._set_status(_STANDBY)
            sim.speech_text = ""
            self._show_face("neutral")
        if state == contract.CONVERSATION_CONNECTING:
            self._set_status(_CONNECTING)
            self._show_face("neutral")
            sim.speech_text = ""
        elif state == contract.CONVERSATION_LISTENING:
            self._set_status(_LISTENING)
            self._show_face("neutral")
            if not self._recording:
                self._stop_microphone()
                if self._playing_until <= time.perf_counter():
                    await self._start_listening()
                self._microphone = self._start(self._listen())
        else:
            self._stop_microphone()
        if state == contract.CONVERSATION_SPEAKING:
            self._set_status(_SPEAKING)
            self._playing_until = 0.0
            await sim.stop_audio()  # what is left of the last speech
        await sim.broadcast_state()

    def _stop_microphone(self) -> None:
        self._recording = False
        if self._microphone is not None:
            self._microphone.cancel()
            self._microphone = None

    def _set_status(self, status: str) -> None:
        """Show a status, which some texts turn into more than a text."""
        if status in _STATUS_LEDS:
            self._move_mouth(status == _SPEAKING)
            self._sim.set_led(0, _STATUS_LEDS[status])
        else:
            self._sim.speech_text = _sendable(status)
        self._sim.show_status(standby=status == _STANDBY)

    def _move_mouth(self, moves: bool) -> None:
        self._sim.avatar.talkers += moves - self._mouth_moves
        self._mouth_moves = moves

    async def _start_listening(self) -> None:
        await self._send({"type": "listen", "state": "start", "mode": "auto"})
        self._recording = True

    async def _listen(self) -> None:
        """Tell the server to listen once the speech has been played; then send sound."""
        if not self._recording:
            await asyncio.sleep(max(self._playing_until - time.perf_counter(), 0.0))
            await self._start_listening()
        next_frame = time.perf_counter()
        while True:
            next_frame += _FRAME_S
            await asyncio.sleep(max(next_frame - time.perf_counter(), 0.0))
            if time.perf_counter() - self._last_sound > _MIC_GAP_S:
                self._record(_SILENCE)

    # -- messages ------------------------------------------------------------ #
    async def _send_raw(self, message: str | bytes) -> None:
        if self._ws is None:
            return
        with contextlib.suppress(WebSocketException):  # _receive() ends as well
            await self._ws.send(message)
            if isinstance(message, str):
                self._log_message("送信", message)

    async def _send(self, content: dict) -> None:
        message = {"session_id": self._session_id, **content}
        text = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
        await self._send_raw(text)

    async def _send_mcp(self, reply: dict) -> None:
        """Send an answer. Like the device, put the text of an error in as it is."""
        payload = json.dumps(reply, ensure_ascii=False, separators=(",", ":"))
        if error := reply.get("error"):
            text = json.dumps(error["message"], ensure_ascii=False)
            payload = payload.replace(text, f'"{error["message"]}"')
        await self._send_raw(
            f'{{"session_id":{json.dumps(self._session_id)},"type":"mcp","payload":{payload}}}'
        )

    def _log_message(self, direction: str, text: str, ok: bool = True) -> None:
        try:
            kind = str(json.loads(text)["type"])
        except (ValueError, LookupError, TypeError, RecursionError):
            kind = "?"
        body = {"request": text} if direction == "受信" else {"response": text}
        self._sim.traffic.add(CHANNEL_AGENT, f"{direction} {kind}", ok=ok, **body)

    async def _receive(self, ws: ClientConnection) -> None:
        """Handle messages until the connection ends."""
        with contextlib.suppress(WebSocketException):
            async for message in ws:
                if isinstance(message, bytes):
                    await self._play(self._unpack(message))
                    continue
                try:
                    content = cjson.parse(message)
                except (ValueError, RecursionError):
                    self._log_message("受信", message, ok=False)
                    continue
                self._log_message("受信", message)
                try:
                    await self._handle(content)
                except Exception:  # a bad message must not end the conversation
                    _log.exception("会話サーバーのメッセージを処理できませんでした")
                await self._sim.main_task.settle(_SETTLE_S)
        if self._ws is ws:
            self._ws = None
        self._sim.main_task.schedule(self._notice_the_end)

    def _pack(self, opus: bytes) -> bytes:
        """Put the header of this version of the protocol before a packet of sound."""
        if self._version == 2:
            return _SOUND_HEADERS[2].pack(2, 0, 0, 0, len(opus)) + opus
        if self._version == 3:
            return _SOUND_HEADERS[3].pack(0, 0, len(opus)) + opus
        return opus

    def _unpack(self, message: bytes) -> bytes:
        header = _SOUND_HEADERS.get(self._version)
        if header is None:
            return message
        if len(message) < header.size:
            return b""
        size = header.unpack_from(message)[-1]
        return message[header.size : header.size + size]

    async def _play(self, opus: bytes) -> None:
        if self._sim.conversation != contract.CONVERSATION_SPEAKING or not opus:
            return
        sample_rate, frame_ms = self._server_audio
        start = max(self._playing_until, time.perf_counter())
        if start - time.perf_counter() > _MAX_QUEUED_SPEECH * frame_ms / 1000:
            return
        self._playing_until = start + frame_ms / 1000
        await self._sim.play_audio(opus, sample_rate)

    async def _handle(self, content: object) -> None:
        kind = cjson.get(content, "type")
        # These need not wait for the main task.
        now: dict[str, Callable] = {
            "hello": self._on_hello,
            "mcp": self._on_mcp,
            "alert": self._on_alert,
        }
        # "stt", what the user said, is not shown on this device.
        later: dict[str, Callable] = {
            "tts": self._on_tts,
            "llm": self._on_llm,
            "system": self._on_system,
        }
        if not isinstance(kind, str):
            return
        if kind in now:
            await now[kind](content)
        elif kind in later:
            self._sim.main_task.schedule(functools.partial(later[kind], content))

    async def _on_hello(self, content: dict) -> None:
        if cjson.get(content, "transport") != "websocket":
            return
        session_id = cjson.get(content, "session_id")
        if isinstance(session_id, str):
            self._session_id = session_id
        audio = cjson.get(content, "audio_params")
        values = [cjson.get(audio, name) for name in ("sample_rate", "frame_duration")]
        self._server_audio = tuple(
            cjson.to_int(value) if cjson.is_number(value) and value >= 1 else old
            for value, old in zip(values, self._server_audio)
        )
        self._hello = True

    async def _on_tts(self, content: dict) -> None:
        state, text = cjson.get(content, "state"), cjson.get(content, "text")
        if state == "start":
            if self._sim.conversation in (
                contract.CONVERSATION_LISTENING,
                contract.CONVERSATION_IDLE,
            ):
                self._enter(contract.CONVERSATION_SPEAKING)
        elif state == "stop":
            if self._sim.conversation == contract.CONVERSATION_SPEAKING:
                self._enter(contract.CONVERSATION_LISTENING)
        elif state == "sentence_start" and isinstance(text, str):
            self._sim.speech_text = _sendable(text)

    async def _on_llm(self, content: dict) -> None:
        emotion = cjson.get(content, "emotion")
        if isinstance(emotion, str):
            self._show_emotion(emotion)

    async def _on_mcp(self, content: dict) -> None:
        payload = cjson.get(content, "payload")
        if m5stack_mcp.calls_a_tool(payload):
            self._sim.main_task.schedule(functools.partial(self._answer, payload))
        else:
            await self._answer(payload)

    async def _answer(self, payload: object) -> None:
        reply = await m5stack_mcp.answer(self._sim, payload)
        if reply is not None:
            self._sim.main_task.schedule(functools.partial(self._send_mcp, reply))
            await self._sim.broadcast_state()

    async def _on_system(self, content: dict) -> None:
        if cjson.get(content, "command") == "reboot":
            await m5stack_firmware.restart(self._sim)

    async def _on_alert(self, content: dict) -> None:
        values = [cjson.get(content, name) for name in ("status", "message", "emotion")]
        if all(isinstance(value, str) for value in values):
            status, message, emotion = values
            self._set_status(status)
            self._show_emotion(emotion)
            self._sim.alert(_sendable(message), contract.SOUND_ALERT)

    # -- the face -------------------------------------------------------------- #
    def _show_face(self, name: str) -> None:
        self._sim.set_expression(contract.EXPRESSION_BY_INDEX.index(name))

    def _show_emotion(self, emotion: str) -> None:
        self._show_face(_FACES.get(emotion, "neutral"))
        if emotion == "sleepy":
            self._sim.show_sleepy()

    def _reboot(self) -> None:
        """Start again as after switching on, without a conversation."""
        ws, self._ws = self._ws, None
        for task in self._tasks:
            if task is not current_task():  # an upgrade ordered by the configuration server
                task.cancel()
        if ws is not None:
            self._start(ws.close())
        self._activation = None
        self._version = 1
        self._restarted.set()
        self._microphone = None
        self._sounds.clear()
        self._recording = self._hello = self._pressed = self._greeted = False
        self._failed = self._mouth_moves = self._changed = False
        self._playing_until = 0.0
        self._session_id = ""  # the device keeps it from one conversation to the next
        self._sim.conversation = self._first_state


def _public(url: str) -> str:
    """``url`` without what may be a secret: the user, the password and the query."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "***"
    host = parts.netloc.rpartition("@")[2]
    return parts._replace(netloc=host, query="***" if parts.query else "", fragment="").geturl()


def _sendable(text: str) -> str:
    """JSON can hold half a surrogate pair, which could not be sent on."""
    return text.encode(errors="replace").decode()
