"""Voice conversation of the official M5Stack StackChan (K151): the device side.

The product's AI agent is xiaozhi: it connects to a conversation server by WebSocket,
sends what the microphone hears and gets back text, emotions, speech and calls of its
MCP tools. :class:`AgentClient` makes the simulator connect the same way, so that a
server can be tested without the robot. Written for this project from the behaviour of
``78/xiaozhi-esp32`` v2.5.2 (``main/application.cc``, ``main/protocols``) and of
``m5stack/StackChan`` (0ba4c6b, ``firmware/main/hal/board/stackchan_display.cc``).

Differences from the device:

* The address of the server is given directly. The device asks a configuration server
  for it, which may also choose MQTT; activating the device there is not simulated.
* Audio stays Opus on its way: the dashboard's page records and plays it. While no page
  sends sound, the server hears silence.
* Nothing wakes it by voice, characters missing from the font are not requested, and
  notifications ("notify") are ignored.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import time
from collections import deque
from collections.abc import Callable

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

from . import cjson, contract, m5stack_firmware, m5stack_mcp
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

    def __init__(self, sim: SimLoop, server_url: str, token: str = ""):
        self._sim = sim
        self._server_url = server_url
        # Like the device, a bare token is sent as a bearer token.
        self._token = token if not token or " " in token else f"Bearer {token}"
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
        sim.conversation = contract.CONVERSATION_IDLE

    async def run(self) -> None:
        """Keep the client usable until cancelled, then hang up."""
        try:
            await asyncio.Event().wait()
        finally:
            self._sim.main_task.restart()
            ws, self._ws = self._ws, None
            for task in self._tasks:
                task.cancel()
            if ws is not None:
                await ws.close()

    # -- what the user does -------------------------------------------------- #
    async def press(self) -> None:
        """Press the face: start a conversation, interrupt speech, or end it."""
        now = time.monotonic()
        if self._sim.reminders.notices or now - self._last_press < _PRESS_INTERVAL_S:
            return  # a notice covers the face
        self._last_press = now
        self._pressed = True
        self._sim.main_task.wake()

    async def hear(self, opus: bytes) -> None:
        """Pass on one packet of sound from a page's microphone."""
        self._last_sound = time.monotonic()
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
            await self._send_raw(self._sounds.popleft())

    async def _handle_press(self) -> None:
        sim = self._sim
        if sim.conversation == contract.CONVERSATION_IDLE:
            if sim.upgrading:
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
        headers = {
            "Protocol-Version": "1",
            "Device-Id": m5stack_mcp.MAC,
            "Client-Id": self._sim.memory.uuid,
        }
        if self._token:
            headers["Authorization"] = self._token
        try:
            ws = await connect(
                self._server_url,
                additional_headers=headers,
                ping_interval=None,
                max_size=None,
                close_timeout=1,
                proxy=proxy_for(self._server_url),
            )
        except (OSError, ValueError, WebSocketException):  # ValueError: a bad address
            await self._show_error(f"{NOT_CONNECTED_TEXT}\n{self._server_url}")
            return
        self._ws = ws
        hello = {
            "type": "hello",
            "version": 1,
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
        end = time.monotonic() + _HELLO_TIMEOUT_S
        while not self._hello:
            if time.monotonic() >= end:
                await self._show_error(TIMEOUT_TEXT)
                return
            await asyncio.sleep(0.005)
        self._hello, self._greeted = False, True
        self._enter(contract.CONVERSATION_LISTENING)

    async def _show_error(self, text: str) -> None:
        """End the attempt to connect. The connection stays if there is one."""
        self._failed = True
        _log.warning("会話サーバーに接続できませんでした: %s", text)
        self._sim.traffic.add(CHANNEL_AGENT, "エラー", response=text, ok=False)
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
                if self._playing_until <= time.monotonic():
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
            await asyncio.sleep(max(self._playing_until - time.monotonic(), 0.0))
            await self._start_listening()
        next_frame = time.monotonic()
        while True:
            next_frame += _FRAME_S
            await asyncio.sleep(max(next_frame - time.monotonic(), 0.0))
            if time.monotonic() - self._last_sound > _MIC_GAP_S:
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
                    await self._play(message)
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

    async def _play(self, opus: bytes) -> None:
        if self._sim.conversation != contract.CONVERSATION_SPEAKING or not opus:
            return
        sample_rate, frame_ms = self._server_audio
        start = max(self._playing_until, time.monotonic())
        if start - time.monotonic() > _MAX_QUEUED_SPEECH * frame_ms / 1000:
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
            int(value) if cjson.is_number(value) and value >= 1 else old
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
            task.cancel()
        if ws is not None:
            self._start(ws.close())
        self._microphone = None
        self._sounds.clear()
        self._recording = self._hello = self._pressed = self._greeted = False
        self._failed = self._mouth_moves = self._changed = False
        self._playing_until = 0.0
        self._session_id = ""  # the device keeps it from one conversation to the next
        self._sim.conversation = contract.CONVERSATION_IDLE


def _sendable(text: str) -> str:
    """JSON can hold half a surrogate pair, which could not be sent on."""
    return text.encode(errors="replace").decode()
