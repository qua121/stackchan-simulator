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
import json
import logging
import time
from collections.abc import Callable

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

from . import contract, m5stack_mcp
from .simloop import SimLoop
from .traffic import CHANNEL_AGENT

_log = logging.getLogger("uvicorn.error")

_FRAME_S = 0.06  # length of one packet of the microphone
_SAMPLE_RATE = 16000
_DEFAULT_SERVER_AUDIO = (24000, 60)  # sample rate, ms per packet
_HELLO_TIMEOUT_S = 10.0
_PRESS_INTERVAL_S = 2.0  # presses sooner after an accepted one are ignored
_MIC_GAP_S = 0.5  # without sound from a page for this long, silence is sent
# Three 20 ms frames of digital silence (RFC 6716, code 3 with two bytes each).
_SILENCE = b"\xfb\x03" + b"\xff\xfe" * 3

_LISTENING_LED = (0, 50, 0)
_SPEAKING_LED = (0, 0, 50)
_OFF = (0, 0, 0)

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
    """Lets ``sim`` talk with a conversation server when its face is pressed."""

    def __init__(self, sim: SimLoop, server_url: str, token: str = ""):
        self._sim = sim
        self._server_url = server_url
        # Like the device, a bare token is sent as a bearer token.
        self._token = token if not token or " " in token else f"Bearer {token}"
        self._ws: ClientConnection | None = None  # while a conversation goes on
        self._session_id = ""
        self._server_audio = _DEFAULT_SERVER_AUDIO
        self._hello: asyncio.Event | None = None
        self._pressed_early = False  # pressed again while connecting
        self._failed = False  # the device shows no idle state again after an error
        self._was_sleepy = False
        self._last_press = float("-inf")
        self._playing_until = 0.0  # when the speech received so far has been played
        self._last_sound = float("-inf")  # when a page last sent sound
        self._tasks: set[asyncio.Task] = set()
        self._microphone: asyncio.Task | None = None
        self._recording = False  # whether the server has been told to listen
        self._mcp_turn = asyncio.Lock()  # one tool at a time, in the order received
        sim.on_reset.append(self._reboot)
        sim.on_hang_up = self._hang_up
        sim.conversation = contract.CONVERSATION_IDLE

    async def run(self) -> None:
        """Keep the client usable until cancelled, then hang up."""
        try:
            await asyncio.Event().wait()
        finally:
            for task in self._tasks:
                task.cancel()

    # -- what the user does -------------------------------------------------- #
    async def press(self) -> None:
        """Press the face: start a conversation, interrupt speech, or end it."""
        now = time.monotonic()
        if self._sim.upgrading or now - self._last_press < _PRESS_INTERVAL_S:
            return
        self._last_press = now
        state = self._sim.conversation
        if state == contract.CONVERSATION_IDLE:
            self._start(self._converse())
        elif state == contract.CONVERSATION_SPEAKING:
            await self._send({"type": "abort"})
        elif state == contract.CONVERSATION_LISTENING and self._ws is not None:
            await self._ws.close()
        elif state == contract.CONVERSATION_CONNECTING:
            self._pressed_early = True  # handled once it is connected or has failed

    async def _hang_up(self) -> None:
        """End the conversation and wait until it has ended."""
        ws = self._ws
        if ws is not None:
            await ws.close()
            while self._ws is ws or self._sim.conversation != contract.CONVERSATION_IDLE:
                await asyncio.sleep(0.01)

    async def hear(self, opus: bytes) -> None:
        """Pass on one packet of sound from a page's microphone."""
        self._last_sound = time.monotonic()
        if self._recording:
            await self._send_raw(opus)

    # -- the conversation ---------------------------------------------------- #
    def _start(self, coroutine) -> asyncio.Task:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _converse(self) -> None:
        """One connection to the server, from the press to the end."""
        await self._enter(contract.CONVERSATION_CONNECTING)
        headers = {
            "Protocol-Version": "1",
            "Device-Id": m5stack_mcp.MAC,
            "Client-Id": m5stack_mcp.UUID,
        }
        if self._token:
            headers["Authorization"] = self._token
        error = connection = None
        hung_up = self._pressed_early = False
        try:
            async with connect(
                self._server_url,
                additional_headers=headers,
                ping_interval=None,
                max_size=None,
                close_timeout=1,
            ) as ws:
                self._ws = connection = ws
                self._hello = asyncio.Event()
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
                receiver = self._start(self._receive(ws))
                try:
                    # Even if the server hangs up meanwhile.
                    async with asyncio.timeout(_HELLO_TIMEOUT_S):
                        await self._hello.wait()
                    if not receiver.done():
                        await self._enter(contract.CONVERSATION_LISTENING)
                        if self._pressed_early:
                            while not self._recording:  # first asks to listen
                                await asyncio.sleep(0.01)
                            await ws.close()
                    await receiver
                except TimeoutError:
                    error = TIMEOUT_TEXT
                    hung_up = receiver.done()
                finally:
                    receiver.cancel()
        except (OSError, ValueError, WebSocketException):  # ValueError: a bad address
            if connection is None:
                error = f"{NOT_CONNECTED_TEXT}\n{self._server_url}"
        finally:
            if self._ws is connection:  # not that of the next conversation
                self._ws = None
        if error is not None:
            self._failed = True
            _log.warning("会話サーバーに接続できませんでした: %s", error)
            self._sim.traffic.add(CHANNEL_AGENT, "エラー", response=error, ok=False)
        self._sim.speech_text = ""
        await self._enter(contract.CONVERSATION_IDLE)
        if error is not None:
            self._show_face("neutral")
            # The device then also handles that the server has hung up: no message stays.
            self._sim.speech_text = "" if hung_up else error
            if self._pressed_early:
                self._start(self._converse())

    async def _enter(self, state: str) -> None:
        """Change the state, and show it as the device's screen and LED do."""
        sim = self._sim
        previous, sim.conversation = sim.conversation, state
        self._recording = False
        if self._microphone is not None:
            self._microphone.cancel()
            self._microphone = None
        if previous == contract.CONVERSATION_SPEAKING != state:
            sim.avatar.talkers -= 1
        if state == contract.CONVERSATION_IDLE:
            if self._failed:
                sim.idle_paused = True
            else:
                sim.idle_paused = False
                sim.set_led(0, _OFF)
                sim.speech_text = ""
                self._show_face("neutral")
        else:
            sim.wake_up()
            sim.idle_paused = True
            if self._was_sleepy:
                sim.speech_text = ""
        if state == contract.CONVERSATION_CONNECTING:
            self._show_face("neutral")
            sim.speech_text = ""
        elif state == contract.CONVERSATION_LISTENING:
            sim.set_led(0, _LISTENING_LED)
            self._show_face("neutral")
            self._microphone = self._start(self._listen())
        elif state == contract.CONVERSATION_SPEAKING:
            sim.set_led(0, _SPEAKING_LED)
            if previous != state:
                sim.avatar.talkers += 1
                self._playing_until = 0.0
        await sim.broadcast_state()

    async def _listen(self) -> None:
        """Tell the server to listen once the speech has been played; then send sound."""
        await asyncio.sleep(max(self._playing_until - time.monotonic(), 0.0))
        await self._send({"type": "listen", "state": "start", "mode": "auto"})
        self._recording = True
        next_frame = time.monotonic()
        while True:
            next_frame += _FRAME_S
            await asyncio.sleep(max(next_frame - time.monotonic(), 0.0))
            if time.monotonic() - self._last_sound > _MIC_GAP_S:
                await self._send_raw(_SILENCE)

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

    def _log_message(self, direction: str, text: str, ok: bool = True) -> None:
        try:
            kind = str(json.loads(text)["type"])
        except (ValueError, LookupError, TypeError):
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
                ok = True
                try:
                    content = json.loads(message)
                    if isinstance(content, dict):
                        await self._handle(content)
                except (ValueError, RecursionError):
                    ok = False
                except Exception:  # a bad message must not end the conversation
                    _log.exception("会話サーバーのメッセージを処理できませんでした")
                    ok = False
                self._log_message("受信", message, ok)

    async def _play(self, opus: bytes) -> None:
        if self._sim.conversation != contract.CONVERSATION_SPEAKING or not opus:
            return
        sample_rate, frame_ms = self._server_audio
        start = max(self._playing_until, time.monotonic())
        self._playing_until = start + frame_ms / 1000
        await self._sim.play_audio(opus, sample_rate)

    async def _handle(self, content: dict) -> None:
        handler: Callable | None = {
            "hello": self._on_hello,
            "tts": self._on_tts,
            "llm": self._on_llm,
            "mcp": self._on_mcp,
            "system": self._on_system,
            "alert": self._on_alert,
            # "stt", what the user said, is not shown on this device.
        }.get(str(content.get("type")))
        if handler is not None:
            await handler(content)

    async def _on_hello(self, content: dict) -> None:
        if content.get("transport") != "websocket":
            return
        if isinstance(content.get("session_id"), str):
            self._session_id = content["session_id"]
        audio = content.get("audio_params")
        if isinstance(audio, dict):
            self._server_audio = tuple(
                audio[name] if type(audio.get(name)) is int and audio[name] > 0 else old
                for name, old in zip(
                    ("sample_rate", "frame_duration"), self._server_audio
                )
            )
        self._hello.set()

    async def _on_tts(self, content: dict) -> None:
        state, text = content.get("state"), content.get("text")
        if state == "start":
            if self._sim.conversation == contract.CONVERSATION_LISTENING:
                await self._enter(contract.CONVERSATION_SPEAKING)
        elif state == "stop":
            if self._sim.conversation == contract.CONVERSATION_SPEAKING:
                await self._enter(contract.CONVERSATION_LISTENING)
        elif state == "sentence_start" and isinstance(text, str):
            self._sim.speech_text = _sendable(text)

    async def _on_llm(self, content: dict) -> None:
        if isinstance(content.get("emotion"), str):
            self._show_emotion(content["emotion"])

    async def _on_mcp(self, content: dict) -> None:
        # A photo takes a while; the conversation goes on meanwhile.
        self._start(self._answer_mcp(content.get("payload")))

    async def _answer_mcp(self, payload: object) -> None:
        connection = self._ws
        async with self._mcp_turn:
            reply = await m5stack_mcp.answer(self._sim, payload)
        if reply is not None and self._ws is connection:
            await self._send({"type": "mcp", "payload": reply})
            await self._sim.broadcast_state()

    async def _on_system(self, content: dict) -> None:
        if content.get("command") == "reboot":
            m5stack_mcp.reboot(self._sim)

    async def _on_alert(self, content: dict) -> None:
        values = [content.get(name) for name in ("status", "message", "emotion")]
        if all(isinstance(value, str) for value in values):
            _status, message, emotion = values
            self._show_emotion(emotion)
            self._sim.speech_text = _sendable(message)

    # -- the face -------------------------------------------------------------- #
    def _show_face(self, name: str) -> None:
        self._sim.set_expression(contract.EXPRESSION_BY_INDEX.index(name))

    def _show_emotion(self, emotion: str) -> None:
        self._show_face(_FACES.get(emotion, "neutral"))
        if emotion == "sleepy":
            self._was_sleepy = True
            self._sim.show_sleepy()

    def _reboot(self) -> None:
        """Start again as after switching on, without a conversation."""
        for task in self._tasks:
            task.cancel()
        self._microphone = None
        self._recording = False
        self._ws = None
        self._failed = self._was_sleepy = False
        self._session_id = ""  # the device keeps it from one conversation to the next
        self._sim.conversation = contract.CONVERSATION_IDLE


def _sendable(text: str) -> str:
    """JSON can hold half a surrogate pair, which could not be sent on."""
    return text.encode(errors="replace").decode()
