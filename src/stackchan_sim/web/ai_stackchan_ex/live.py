"""The build of AI_StackChan_Ex that talks in real time (``m5stack-cores3-realtime``).

It keeps a WebSocket to a server of the Live API, starts and ends conversations there by
touch, sends what the microphone hears and plays the speech that comes back, both at the
same time. The server's own LLM thinks; it calls the device's tools over the same
connection.

The address of the server has to be given: unlike the device, the simulator never
connects to OpenAI, which costs money, on its own. Without an address it goes on showing
that it connects.

The dashboard's page records and plays the sound. While no page sends any, the server hears
silence. Not modelled: that the robot hears itself. The build for Gemini differs, and with that or another
service chosen this one does not connect.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import math
import time
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from enum import Enum
from typing import Any

import numpy as np
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

from .. import arduino_json, contract
from ..proxy import proxy_for
from ..simloop import SimLoop
from ..traffic import CHANNEL_AGENT, public_text
from . import tools
from .config import LLM_CHATGPT, LLM_GEMINI
from .robot import ALARM_S, POLL_S, USER_INFO, WITH_MEMORY, WITHOUT_MEMORY, Robot
from .screen import ExScreen

_log = logging.getLogger("uvicorn.error")

SERVICE_LABEL = "OpenAI GPT-Live"
_PATH = "/v1/live/sessions"
_MODEL = "gpt-live-1"
_BACKEND_MODEL = "gpt-5.6-luna"
_VOICE = "marin"
_EXPRESSIONS_TEXT = (
    "Show your feelings with the set_avatar_expression tool: call it without being asked "
    "when your mood changes or when the user's mood calls for a reaction."
)
_LIVE_TEXT = (
    "Generate <|SpawnThinking|> when a request needs the web or other current information, "
    "one of the robot's functions (date, time, volume, brightness, expression, timer), a "
    "change of the memory or another configured tool. Say that something is done only "
    "when its result has come."
)
_BACKEND_TEXT = (
    "Use the tools for the robot's functions and for current information. Answer with "
    "what they returned or with a short error, and do not repeat an action on your own."
)

_SAMPLE_RATE = 24000  # 16 bit, mono, in both directions
_FRAME_S = 0.02
_FRAME_BYTES = int(_SAMPLE_RATE * _FRAME_S) * 2
_SILENCE = bytes(_FRAME_BYTES)
_MIC_GAP_S = 0.5  # without sound from a page for this long, silence is sent
_MAX_WAITING_FRAMES = 8  # of the microphone
_MAX_QUEUED_BYTES = 512 * 1024  # of speech
_MAX_DELTA_BYTES = 100 * 1024
_AUDIBLE = 100  # of a 16 bit sample
_LOUDEST = 15000  # opens the mouth all the way

_RECONNECT_S = 5.0
_SEND_TIMEOUT_S = 5.0  # real time; the time that the device waits is unknown
_START_TIMEOUT_S = 15.0
_CLOSE_TIMEOUT_S = 15.0
_IDLE_TIMEOUT_S = 60.0

_MAX_CALLS = 128
_MAX_WAITING_CALLS = 2  # besides the one that runs
_MAX_ID, _MAX_ARGUMENTS, _MAX_OUTPUT = 127, 4095, 8191  # bytes
_MAX_DEFINITIONS = 24 * 1024  # bytes
_MAX_START = 60 * 1024  # bytes
_MAX_SECONDS = (2**31 - 1) // 1000
_FAILURES = ("response.failed", "response.incomplete", "response.cancelled")
_BACKEND_EVENTS = (
    "response.created", "response.output_item.done", "response.completed", *_FAILURES,
)


class _State(Enum):
    """The state of the connection; the value is what the bubble shows."""

    DISCONNECTED = "Connecting..."
    IDLE = "Please touch"
    STARTING = "Starting..."
    ACTIVE = "Listening..."
    CLOSING = "Stopping..."


#: What the pages are told about it; the others are "connecting".
_CONVERSATIONS = {
    _State.IDLE: contract.CONVERSATION_IDLE,
    _State.ACTIVE: contract.CONVERSATION_LISTENING,
}


@dataclass
class _Call:
    delegation: str
    response: str
    returned: bool = False


@dataclass
class _Response:
    completed: bool = False
    continued: bool = False


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _error(text: str) -> str:
    return _compact({"error": text})


def _get(value: Any, *names: str) -> Any:
    for name in names:
        value = value.get(name) if isinstance(value, dict) else None
    return value


def _text(value: Any, *names: str) -> str:
    found = _get(value, *names)
    return found if isinstance(found, str) else ""


def _as_text(value: Any) -> str:
    """How the device turns a value into text: JSON, "null" too, unless it is one."""
    return value if isinstance(value, str) else _compact(value)


def _size(text: str) -> int:
    return len(text.encode(errors="replace"))


class LiveRobot(Robot):
    """The state of this build; ``session`` is its connection to the server."""

    functions = tools.LIVE_FUNCTIONS
    can_speak = False
    llm_types = (LLM_CHATGPT, LLM_GEMINI)  # the second has a role, but does not talk here
    mcp_timeout_s = 30.0

    def __init__(self, sim: SimLoop, server_url: str | None = None):
        self.window = ""  # over the face; empty if hidden
        self._window_kind = ""
        self._countdown = False
        self.session: LiveSession | None = None
        super().__init__(sim, None)
        self.config.service_label = SERVICE_LABEL
        self.session = LiveSession(self, server_url)

    def _start(self, restarted: bool = False) -> None:
        super()._start(restarted)
        self.api_key = self.config.ai_service_key
        self.sim.speech_text = _State.DISCONNECTED.value
        self.hide_window()
        self._countdown = False
        if self.session is not None:
            self.session.reset()

    @property
    def _waits_for_mcp(self) -> bool:
        return bool(self.llm["mcpServers"]) or self.llm["type"] == LLM_GEMINI

    async def run(self) -> None:
        session = asyncio.create_task(self.session.run())
        try:
            await super().run()
        finally:
            session.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await session

    async def speech(self, text: str) -> None:
        """This build has no speech synthesis."""

    async def chat(self, text: str) -> None:
        """Questions in writing do nothing."""

    def show_window(self, kind: str, text: str) -> None:
        """Put ``text`` into the window, unless something of another kind is there."""
        if self._window_kind in ("", kind):
            self._window_kind, self.window = kind, text

    def hide_window(self) -> None:
        self._window_kind = self.window = ""

    def _can_notify(self) -> bool:
        return self.sim.page == contract.PAGE_TALK and not self.sim.occupied

    async def _watch_timer(self) -> None:
        if self._can_notify():
            if self.timer is not None:
                left = max(self.timer.end - self.sim.t, 0.0)
                self.show_window("countdown", f"Alarm countdown: {math.floor(left)}")
                self._countdown = True
            elif self._countdown:  # rings or was cancelled
                self.hide_window()
                self._countdown = False
                self.sim.panel = ""  # the screen does not notice while it rings
                await self.sim.broadcast_state()
        await super()._watch_timer()

    def _show_countdown(self, left: float) -> None:
        """The window shows it, not the bubble."""

    async def _ring(self) -> None:
        if not self.session.plays:  # else the speaker is not free
            self.play_tone(contract.SOUND_ALARM)
            with self.session.other_sound():
                await asyncio.sleep(ALARM_S)

    # -- for the server ---------------------------------------------------- #
    def instructions(self, task: str) -> str:
        memory = WITH_MEMORY if self.memory_enabled else WITHOUT_MEMORY
        info = self.user_info if self.memory_enabled else USER_INFO
        return f"{self.role} {memory} {_EXPRESSIONS_TEXT} {info}\n{task}"

    def tool_definitions(self) -> list[dict] | None:
        """All tools, or None if the device does not get along with them."""
        given = [f for server in self._servers for f in server.tools]
        definitions: dict[str, dict] = {}
        for function in [*self.functions, *given]:
            name = _text(function, "name")
            if name in tools.NOT_LIVE:
                continue
            if not name or _size(name) > _MAX_ID or name in definitions:
                return None
            parameters = function.get("parameters")
            if not isinstance(parameters, dict):
                return None
            definitions[name] = {
                "type": "function",
                "name": name,
                "description": _as_text(function.get("description")),
                "parameters": parameters,
                "strict": False,
            }
        result = list(definitions.values())
        return result if _size(_compact(result)) <= _MAX_DEFINITIONS else None

    async def use_tool(self, name: str, text: str) -> str:
        """The answer to a call with the JSON ``text``."""
        found = [d for d in self.tool_definitions() or [] if d["name"] == name]
        if not found:
            return _error("Unknown function")
        try:
            args = arduino_json.loads(text)
        except arduino_json.DeserializationError:
            args = None
        if not isinstance(args, dict):
            return _error("Invalid function arguments")
        if reason := _refusal(found[0]["parameters"], args):
            return _error(reason)
        if name in ("timer", "timer_change"):
            seconds = args.get("time")
            seconds = seconds if _is_a(seconds, "integer") else -1
            if not (name == "timer") <= seconds <= _MAX_SECONDS:
                return _error("Invalid timer duration")
            if name == "timer_change" and self.timer is None:
                return _error("No active timer")
        for server in self._servers:
            if server.has(name):
                result = await server.call(name, args)
                break
        else:
            result = tools.call(self, name, args)
            await self.sim.broadcast_state()
        if not result:
            return _error("Function returned no result")
        if _size(result) > _MAX_OUTPUT:
            return _error(f"Tool result exceeds {_MAX_OUTPUT} bytes")
        return result


def _is_a(value: Any, kind: str) -> bool:
    """Whether the value has this type of JSON schema; true for types unknown here."""
    if kind == "integer":
        return type(value) is int and -(2**31) <= value < 2**31
    if kind == "number":
        return type(value) in (int, float)
    kinds = {"string": str, "boolean": bool, "object": dict, "array": list}
    return isinstance(value, kinds.get(kind, object))


def _refusal(schema: dict, args: dict) -> str:
    """Why the arguments do not fit; empty if they do."""
    required = schema.get("required")
    if isinstance(required, list) and any(
        not isinstance(name, str) or name not in args for name in required
    ):
        return "Missing required argument"
    properties = schema.get("properties")
    for name, rule in properties.items() if isinstance(properties, dict) else ():
        if name not in args:
            continue
        if not _is_a(args[name], _text(rule, "type")):
            return "Incorrect argument type"
        choices = _get(rule, "enum")
        if isinstance(choices, list) and args[name] not in choices:
            return "Invalid argument value"
    return ""


class LiveSession:
    """The connection to the server and the conversation over it."""

    def __init__(self, robot: LiveRobot, server_url: str | None):
        self._robot = robot
        self._sim = robot.sim
        self._url = server_url.rstrip("/") + _PATH if server_url else None
        self._ws: ClientConnection | None = None
        self._closing: set[asyncio.Task] = set()
        self._reader: asyncio.Task | None = None
        self._worker: asyncio.Task | None = None
        self._warned = False  # that the server cannot be reached
        self._other_sounds = 0
        self._generation = 0  # calls of earlier ones get no answer
        self._jobs: asyncio.Queue[tuple[str, str, str]] = asyncio.Queue(_MAX_WAITING_CALLS)
        self.reset()

    def reset(self) -> None:
        """Start again as after switching on."""
        self._drop()
        if self._worker is not None:
            self._worker.cancel()
        self._worker = None
        self._working = False
        self._inbox: deque[str | None] = deque()  # None at the end of the connection
        self._state = _State.DISCONNECTED
        self._state_since = 0.0
        self._wanted = False  # a conversation
        self._failed = False
        self._paused = False
        self._retry_at = 0.0
        self._last_word_at = 0.0
        self._forget_calls()
        self._stop_audio()

    # -- what the rest of the robot does ------------------------------------- #
    @property
    def plays(self) -> bool:
        """Whether the conversation has the microphone and the speaker."""
        return self._audio_since is not None

    @contextlib.contextmanager
    def other_sound(self) -> Iterator[None]:
        """Take the speaker, without which a conversation cannot begin."""
        self._other_sounds += 1
        try:
            yield
        finally:
            self._other_sounds -= 1

    def toggle(self) -> None:
        """Begin a conversation, or end it; without effect in between."""
        if self._wanted:
            if self._state is _State.ACTIVE:
                self._wanted = False
        elif self._state is _State.IDLE:
            self._wanted = True

    async def pause(self) -> None:
        """End the conversation and the connection, and wait for that."""
        self._paused = True
        while not self._robot.off and not (
            self._state is _State.DISCONNECTED and self._worker_is_free()
        ):
            await asyncio.sleep(POLL_S)

    def resume(self) -> None:
        self._paused = False

    def hear(self, sound: bytes) -> None:
        """Take one frame of sound from a page's microphone; others are ignored."""
        if self._audio_since is None or len(sound) != _FRAME_BYTES:
            return
        self._last_sound = time.perf_counter()
        if len(self._heard) < _MAX_WAITING_FRAMES:
            self._heard.append(sound)

    # -- the connection ------------------------------------------------------ #
    async def run(self) -> None:
        """Keep up the connection and the conversation until cancelled."""
        try:
            while True:
                await asyncio.sleep(POLL_S)
                try:
                    await self._step()
                except Exception:  # must not end all conversations until a restart
                    _log.exception("会話サーバーとの会話を続けられませんでした")
                    self._disconnect()
        finally:
            self.reset()
            await asyncio.gather(*self._closing, return_exceptions=True)

    async def _step(self) -> None:
        if self._robot.off:
            if self._state is not _State.DISCONNECTED:
                self._disconnect()
        elif self._robot.started and not (
            self._paused and self._state is _State.DISCONNECTED
        ):
            await self._connect()
            while self._inbox:
                await self._receive(self._inbox.popleft())
                await self._go_on()
                await asyncio.sleep(0.001)  # like the device, for the tools
            await self._go_on()
        await self._tell_the_pages()

    async def _connect(self) -> None:
        sim = self._sim
        if self._ws is not None or not self._url or self._robot.llm["type"] != LLM_CHATGPT:
            return
        if sim.t < self._retry_at:
            return
        try:
            ws = await connect(
                self._url,
                additional_headers={"Authorization": f"Bearer {self._robot.api_key}"},
                proxy=proxy_for(self._url),
                ping_interval=None,
                max_size=None,
                close_timeout=1,
            )
        except (OSError, ValueError, WebSocketException) as exc:  # ValueError: address
            if not self._warned:
                self._warned = True
                reason = public_text(str(exc), self._url)
                _log.warning("会話サーバーに接続できませんでした: %s", reason)
                sim.traffic.add(CHANNEL_AGENT, "エラー", response=reason, ok=False)
            self._retry_at = sim.t + _RECONNECT_S
            return
        self._warned = False
        self._ws = ws
        self._inbox = deque()
        self._reader = asyncio.create_task(self._read(ws, self._inbox))
        self._wanted = self._failed = False
        self._enter(_State.IDLE)

    @staticmethod
    async def _read(ws: ClientConnection, inbox: deque[str | None]) -> None:
        with contextlib.suppress(WebSocketException):
            async for message in ws:
                if isinstance(message, str):
                    inbox.append(message)
        inbox.append(None)

    def _drop(self) -> None:
        """Close the connection without waiting for that."""
        ws, self._ws = self._ws, None
        if ws is not None:
            self._reader.cancel()
            task = asyncio.get_running_loop().create_task(ws.close())
            self._closing.add(task)
            task.add_done_callback(self._closing.discard)

    def _disconnect(self) -> None:
        if self._ws is not None:
            self._retry_at = self._sim.t + _RECONNECT_S
        self._drop()
        self._inbox.clear()
        self._forget_calls()
        self._wanted = self._failed = False
        self._stop_audio()
        self._enter(_State.DISCONNECTED)

    async def _send(self, message: dict) -> None:
        text = _compact(message)
        try:
            await asyncio.wait_for(self._ws.send(text), _SEND_TIMEOUT_S)
        except (AttributeError, TimeoutError, WebSocketException):
            # AttributeError: closed meanwhile; TimeoutError: the server does not read
            self._failed = True
            return
        if message["type"] != "session.input_audio.append":
            self._sim.traffic.add(CHANNEL_AGENT, f"送信 {message['type']}", response=text)

    # -- the conversation ---------------------------------------------------- #
    def _enter(self, state: _State) -> None:
        self._state = state
        self._state_since = self._sim.t

    async def _go_on(self) -> None:
        """What the device does over and over, between two messages."""
        sim, state = self._sim, self._state
        stop = self._paused or self._failed
        if stop:
            self._wanted = False
        if state is _State.ACTIVE and sim.t - self._last_word_at >= _IDLE_TIMEOUT_S:
            self._wanted = False
        if state is _State.IDLE and self._wanted and self._worker_is_free():
            await self._begin()
            stop, state = stop or self._failed, self._state
        waited = sim.t - self._state_since
        if (state is _State.ACTIVE and not self._wanted) or (
            state is _State.STARTING and (stop or waited >= _START_TIMEOUT_S)
        ):
            await self._end()
        elif state is _State.CLOSING and waited >= _CLOSE_TIMEOUT_S:
            self._disconnect()
        elif state is _State.IDLE and stop:
            self._disconnect()
        await self._ask_to_continue()
        if self._state is _State.ACTIVE and self._wanted:
            await self._exchange_audio()
        sim.speech_text = self._state.value

    async def _tell_the_pages(self) -> None:
        sim = self._sim
        if self._cut_off:
            self._cut_off = False
            await sim.stop_audio()
        conversation = _CONVERSATIONS.get(self._state, contract.CONVERSATION_CONNECTING)
        if conversation != sim.conversation:
            sim.conversation = conversation
            await sim.broadcast_state()

    def _worker_is_free(self) -> bool:
        return self._jobs.empty() and not self._working

    async def _begin(self) -> None:
        robot = self._robot
        self._forget_calls()
        self._enter(_State.STARTING)
        definitions = robot.tool_definitions()
        if definitions is None:
            self._failed = True
            return
        message = {
            "type": "session.start",
            "event_id": "event_start",
            "session": {
                "model": _MODEL,
                "instructions": robot.instructions(_LIVE_TEXT),
                "audio": {
                    "format": {"type": "audio/pcm", "rate": _SAMPLE_RATE},
                    "output": {"voice": _VOICE},
                },
                "delegation": {
                    "type": "responses",
                    "responses": {
                        "model": _BACKEND_MODEL,
                        "tools": [{"type": "web_search"}, *definitions],
                        "tool_choice": "auto",
                        "instructions": robot.instructions(_BACKEND_TEXT),
                        "parallel_tool_calls": False,
                    },
                },
                "store": False,
            },
        }
        if _size(_compact(message)) > _MAX_START:
            self._failed = True
            return
        await self._send(message)

    async def _end(self) -> None:
        self._forget_calls()
        self._wanted = False
        self._enter(_State.CLOSING)
        self._stop_audio()
        self._failed = False
        await self._send({"type": "session.close"})
        if self._failed:
            self._disconnect()

    # -- messages ------------------------------------------------------------ #
    async def _receive(self, text: str | None) -> None:
        if text is None:
            self._disconnect()
            return
        try:
            message = arduino_json.loads(text)
        except arduino_json.DeserializationError:
            self._sim.traffic.add(CHANNEL_AGENT, "受信 ?", request=text, ok=False)
            self._fail()
            return
        kind = _text(message, "type")
        if kind == "session.output_audio.delta":
            await self._play(_as_text(_get(message, "delta")))
            return
        self._sim.traffic.add(CHANNEL_AGENT, f"受信 {kind or '?'}", request=text)
        if kind == "session.started":
            if self._state is _State.STARTING:
                self._last_word_at = self._sim.t
                self._enter(_State.ACTIVE)
        elif kind == "session.closed":
            if self._state in (_State.STARTING, _State.ACTIVE, _State.CLOSING):
                self._disconnect()
        elif kind == "error":
            self._fail()
        elif kind in ("session.input_transcript.delta", "session.output_transcript.delta"):
            if self._talking and _text(message, "delta").strip(" \t\n\v\f\r"):
                self._last_word_at = self._sim.t
        elif kind == "response.event":
            await self._handle_backend(_text(message, "delegation_id"), _get(message, "event"))

    @property
    def _talking(self) -> bool:
        return self._state is _State.ACTIVE and self._wanted and not self._failed

    def _fail(self) -> None:
        """Give up the conversation; what is left is done in :meth:`_go_on`."""
        self._forget_calls()
        self._failed = True

    # -- tools --------------------------------------------------------------- #
    def _forget_calls(self) -> None:
        self._calls: dict[str, _Call] = {}
        self._responses: dict[tuple[str, str], _Response] = {}  # by delegation and id
        self._generation += 1
        while not self._jobs.empty():
            self._jobs.get_nowait()

    async def _handle_backend(self, delegation: str, event: Any) -> None:
        """Take note of what the LLM behind the conversation does."""
        if not self._talking:
            return
        kind = _text(event, "type")
        if kind == "error":
            self._fail()
        if kind not in _BACKEND_EVENTS:
            return
        response = _text(event, "response_id") or _text(event, "response", "id")
        item = _get(event, "item")
        call_id = _text(item, "call_id")
        if kind == "response.output_item.done" and call_id in self._calls:
            known = self._calls[call_id]
            if known.delegation != delegation or response not in ("", known.response):
                self._failed = True
            return
        if not response and kind != "response.created":
            same = [r for d, r in self._responses if d == delegation]
            response = same[-1] if same else ""
        if not all(0 < _size(text) <= _MAX_ID for text in (response, delegation)):
            self._failed = True
            return
        key = delegation, response
        if key not in self._responses:
            if len(self._responses) >= _MAX_CALLS:
                self._failed = True
                return
            self._responses[key] = _Response()
        if kind == "response.completed":
            self._responses[key].completed = True
        elif kind in _FAILURES:
            self._fail()
        elif kind == "response.output_item.done" and _text(item, "type") == "function_call":
            await self._take_call(call_id, key, _text(item, "name"), _text(item, "arguments"))

    async def _take_call(
        self, call_id: str, key: tuple[str, str], name: str, arguments: str
    ) -> None:
        if not 0 < _size(call_id) <= _MAX_ID or len(self._calls) >= _MAX_CALLS:
            self._failed = True
            return
        self._calls[call_id] = _Call(*key)
        if _size(name) > _MAX_ID or _size(arguments) > _MAX_ARGUMENTS:
            await self._return(call_id, _error("Function request exceeds size limit"))
            return
        if self._worker is None:
            self._worker = asyncio.create_task(self._work())
        try:
            self._jobs.put_nowait((call_id, name, arguments))
        except asyncio.QueueFull:
            await self._return(call_id, _error("Function queue is full"))

    async def _work(self) -> None:
        """Carry out one call after the other. A call in progress is always finished."""
        while True:
            call_id, name, arguments = await self._jobs.get()
            generation, self._working = self._generation, True
            try:
                output = await self._robot.use_tool(name, arguments)
            except Exception:  # a bad server must not stop the other tools
                _log.exception("ツール %s を実行できませんでした", name)
                output = _error("Function returned no result")
            finally:
                self._working = False
            if generation == self._generation and self._talking:
                await self._return(call_id, output)

    async def _return(self, call_id: str, output: str) -> None:
        item = {"type": "function_call_output", "call_id": call_id, "output": output}
        call = self._calls[call_id]
        await self._send({"type": "response.item.create", "item": item})
        call.returned = True

    async def _ask_to_continue(self) -> None:
        """Once all results are returned, let the LLM go on with them."""
        if not self._talking:
            return
        waiting = []
        for call in self._calls.values():
            if not call.returned:
                return
            response = self._responses.get((call.delegation, call.response))
            if response is not None and not response.continued:
                if not response.completed:
                    return
                waiting.append(response)
        if waiting:
            for response in self._responses.values():
                response.continued = response.continued or response.completed
            await self._send({"type": "response.create"})

    # -- sound --------------------------------------------------------------- #
    def _stop_audio(self) -> None:
        self._audio_since: float | None = None
        self._heard: deque[bytes] = deque()
        self._last_sound = float("-inf")
        self._frames = 0  # since then, heard and played
        self._speech = bytearray()
        self._volume = 0  # with which the pages play it
        self._cut_off = True  # what the pages have not played yet
        self._show_loudness(0)

    def _show_loudness(self, peak: int) -> None:
        self._sim.speaking = peak >= _AUDIBLE
        self._sim.voice_level = min(peak, _LOUDEST) / _LOUDEST if self._sim.speaking else 0.0

    async def _play(self, delta: str) -> None:
        """Queue a piece of speech."""
        if not self._talking or self._audio_since is None or not delta:
            return
        try:
            sound = base64.b64decode(delta, validate=True)
        except (binascii.Error, ValueError):
            sound = b""
        room = _MAX_QUEUED_BYTES - len(self._speech)
        if not sound or len(sound) % 2 or len(delta) // 4 * 3 > _MAX_DELTA_BYTES or len(sound) > room:
            self._failed = True
            return
        self._speech += sound
        self._volume = self._robot.volume
        await self._sim.play_pcm(sound, _SAMPLE_RATE, self._robot.loudness)

    async def _exchange_audio(self) -> None:
        """Send what was heard and play what was said since the last time."""
        sim = self._sim
        if self._audio_since is None:
            if self._other_sounds:
                self._failed = True
                return
            self._audio_since = sim.t
        frames = int((sim.t - self._audio_since) / _FRAME_S) - self._frames
        self._frames += frames
        if time.perf_counter() - self._last_sound > _MIC_GAP_S:
            self._heard.extend([_SILENCE] * min(frames, _MAX_WAITING_FRAMES - len(self._heard)))
        while self._heard and not self._failed:
            audio = base64.b64encode(self._heard.popleft()).decode()
            await self._send({"type": "session.input_audio.append", "audio": audio})
        if frames > 0:
            size = frames * _FRAME_BYTES
            played = bytes(self._speech[:size][-_FRAME_BYTES:])
            del self._speech[:size]
            samples = np.abs(np.frombuffer(played, "<i2").astype(int))
            volume = self._robot.volume
            if self._speech and volume != self._volume:
                self._volume = volume
                await sim.change_gain(self._robot.loudness)
            self._show_loudness(int(samples.max(initial=0)) * volume**2 // 255**2)


class LiveScreen(ExScreen):
    """Touch screen of this build. Its presses count during a conversation too."""

    _areas = contract.EX_LIVE_AREAS

    def _is_busy(self) -> bool:
        return self._sim.occupied

    async def _do(self, area: str) -> None:
        sim, robot = self._sim, self._robot
        if area not in (contract.AREA_LISTEN, contract.AREA_HEAD, contract.AREA_QR):
            await super()._do(area)
            return
        with sim.occupy():
            if area == contract.AREA_QR:
                self._qr_on = not self._qr_on
                if self._qr_on:
                    robot.show_window("code", robot.url)
                else:
                    robot.hide_window()
                return
            if not robot.session.plays:  # else there is no beep
                with robot.session.other_sound():
                    await self._beep()
            if area == contract.AREA_HEAD:
                sim.fix_head(not sim.head_fixed)
                await sim.broadcast_state()
            else:
                robot.session.toggle()

    def hear_pcm(self, sound: bytes) -> None:
        self._robot.session.hear(sound)

    async def _turn_page(self, step: int) -> None:
        robot = self._robot
        start = robot.start_count
        if self._sim.page == contract.PAGE_TALK:
            await robot.session.pause()
            if start != robot.start_count:
                return  # restarted meanwhile
            robot.hide_window()
        text = self._sim.speech_text
        await super()._turn_page(step)
        if start != robot.start_count:
            return
        if self._sim.page == contract.PAGE_TALK:
            self._sim.speech_text = text
            robot.session.resume()

    def _panel(self) -> str:
        on_talk_page = self._sim.page == contract.PAGE_TALK
        return self._robot.window if on_talk_page else super()._panel()

    def _service_name(self) -> str:
        kind = self._robot.llm["type"]
        return SERVICE_LABEL if kind == LLM_CHATGPT else super()._service_name()
