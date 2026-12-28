"""FastAPI app serving the Stack-chan web dashboard.

Endpoints
---------
* ``GET  /api/model``       -- :func:`contract.model_metadata`.
* ``GET  /meshes/{name}``   -- STL meshes (path-traversal safe).
* ``GET  /api/recording.csv`` -- current telemetry recording as CSV.
* ``GET  /api/traffic.json`` -- log of the messages of external apps.
* ``GET  /api/status.json``  -- what the robot is doing now.
* ``GET  /healthz``         -- liveness probe.
* ``POST /mcp``             -- MCP tools of the M5Stack product (:mod:`web.m5stack_mcp`).
* ``WS   /ws``              -- bidirectional control + telemetry stream.
* ``GET  /``                -- static frontend (mounted, ``index.html``).

The :class:`~stackchan_sim.web.simloop.SimLoop` runs as a background task for the
app's lifetime and broadcasts telemetry to every connected WebSocket.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import json
import logging
import math
import os
from collections.abc import Coroutine
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from ..m5stack_motion import DEFAULT_SPRING, spring_for_speed
from . import ai, contract, m5stack_mcp
from .ai_stackchan_screen import Screen
from .m5stack_agent import AgentClient
from .m5stack_radio import CHANNELS, BleApp, EspNowApp, RadioApp
from .m5stack_remote import RemoteClient
from .simloop import SimLoop
from .traffic import CHANNEL_MCP, LogHttp

_log = logging.getLogger("uvicorn.error")

_HERE = Path(__file__).resolve().parent
_PROJECT_ROOT = _HERE.parents[2]
_MESH_DIR = _PROJECT_ROOT / "models" / "stackchan" / "meshes"
_STATIC_DIR = _HERE / "static"

_MAX_WAITING = 600  # messages for one page, about 10 s of telemetry
_TRY_AGAIN_LATER = 1013  # a WebSocket close code


class ConnectionManager:
    """Tracks live WebSocket connections and sends JSON to one or all of them.

    Each has a queue of its own, so that a page that does not take its messages, such as
    one on a computer that sleeps, holds up neither the robot nor the other pages.
    """

    def __init__(self) -> None:
        self._queues: dict[WebSocket, asyncio.Queue[str | None]] = {}
        self._senders: set[asyncio.Task] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._queues[ws] = queue = asyncio.Queue()
        sender = asyncio.create_task(self._send(ws, queue))
        self._senders.add(sender)
        sender.add_done_callback(self._senders.discard)

    def disconnect(self, ws: WebSocket) -> None:
        if queue := self._queues.pop(ws, None):
            queue.put_nowait(None)

    def send(self, ws: WebSocket, message: dict) -> None:
        self._put(ws, _to_text(message))

    async def broadcast(self, message: dict) -> None:
        if self._queues:
            text = _to_text(message)
            for ws in list(self._queues):
                self._put(ws, text)

    def _put(self, ws: WebSocket, text: str) -> None:
        queue = self._queues.get(ws)
        if queue is None:
            return
        if queue.qsize() >= _MAX_WAITING:
            while not queue.empty():
                queue.get_nowait()
            self.disconnect(ws)  # the page connects again when it can
            return
        queue.put_nowait(text)

    async def _send(self, ws: WebSocket, queue: asyncio.Queue[str | None]) -> None:
        with contextlib.suppress(Exception):  # the page is gone
            while (text := await queue.get()) is not None:
                await ws.send_text(text)
            await ws.close(code=_TRY_AGAIN_LATER)
        self._queues.pop(ws, None)


def _to_text(message: dict) -> str:
    """JSON. Half a surrogate pair, which could not be sent, becomes a "?"."""
    text = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
    return text.encode(errors="replace").decode()


async def _receive(ws: WebSocket) -> dict | None:
    """The next message of a page, or None if it is no JSON object."""
    event = await ws.receive()
    if event["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(event["code"])
    try:
        message = json.loads(event.get("text") or "")
    except (ValueError, RecursionError):
        return None
    return message if isinstance(message, dict) else None


def _dispatch(loop: SimLoop, msg: dict) -> bool:
    """Apply a client message to the sim loop.

    Returns True if the message changed session state (so the caller should
    broadcast a fresh ``state`` frame). Raises on malformed messages.
    """
    if any(isinstance(v, float) and not math.isfinite(v) for v in msg.values()):
        raise ValueError("numbers must be finite")
    mtype = msg.get("type")
    if mtype == contract.MSG_SET_MODE:
        loop.set_mode(msg["mode"])
    elif mtype == contract.MSG_SET_TARGET:
        speed = msg.get("speed")
        spring = DEFAULT_SPRING if speed is None else spring_for_speed(speed)
        loop.set_target(msg["pan"], msg["tilt"], spring)
        return False
    elif mtype == contract.MSG_SET_GAZE:
        loop.set_gaze(msg["x"], msg["y"], msg["z"])
        return False
    elif mtype == contract.MSG_SET_SERVO:
        loop.set_servo(msg["servo"])
    elif mtype == contract.MSG_SET_PROFILE:
        loop.set_profile(msg["profile"])
    elif mtype == contract.MSG_SET_GAINS:
        loop.set_gains(msg["kp"], msg["kv"])
    elif mtype == contract.MSG_RESET:
        loop.reset()
    elif mtype == contract.MSG_REC_START:
        loop.rec_start()
    elif mtype == contract.MSG_REC_STOP:
        loop.rec_stop()
    elif mtype == contract.MSG_PLAY:
        loop.play()
    elif mtype == contract.MSG_DISMISS_REMINDER:
        loop.reminders.dismiss()
        return False
    elif mtype == contract.MSG_TOUCH:
        loop.touch(msg["intensity"])
        return False
    elif mtype == contract.MSG_SHAKE:
        loop.shake()
        return False
    elif mtype == contract.MSG_HOLD_HEAD:
        loop.hold_head(msg["pan"], msg["tilt"])
        return False
    elif mtype == contract.MSG_SET_BATTERY:
        loop.set_battery(msg["level"], msg["charging"])
    elif mtype == contract.MSG_SET_SPEECH_FAILS:
        loop.speech_fails = bool(msg["on"])
    elif mtype == contract.MSG_PAUSE:
        loop.pause()
    elif mtype == contract.MSG_SEEK:
        loop.seek(msg["index"])
    else:
        raise ValueError(f"unknown message type: {mtype!r}")
    return True


class _Pages(StaticFiles):
    """Static files; what Windows does not take as a file name is simply not there."""

    def lookup_path(self, path: str) -> tuple[str, os.stat_result | None]:
        try:
            return super().lookup_path(path)
        except OSError:
            return "", None


def _is_foreign(ws: WebSocket) -> bool:
    """Whether another web site connects, which must not read the log or drive the robot."""
    origin = ws.headers.get("origin")
    return (
        origin is not None
        and not m5stack_mcp.is_local_origin(origin)
        and origin.partition("://")[2] != ws.headers.get("host")
    )


def create_app(
    sim: SimLoop | None = None,
    manager: ConnectionManager | None = None,
    remote: RemoteClient | None = None,
    chat: ai.ChatBackend | None = None,
    agent: AgentClient | None = None,
    screen: Screen | None = None,
    radio: RadioApp | None = None,
) -> FastAPI:
    """Build the dashboard app.

    ``sim``/``manager`` may be injected so another server (e.g. the
    AI_StackChan2-compatible HTTP layer in :mod:`web.compat`) can share the same
    simulation instance. When omitted, a fresh pair is created. This app owns the
    sim's run loop (started in its lifespan), and that of ``remote``, the product's
    connection to a remote control server, if given. ``agent`` is the product's connection
    to a conversation server and ``radio`` an app that it controls by radio; the device
    uses one of the three at a time. ``chat`` answers what is said to
    the microphone; when omitted it is built from the environment.
    """
    app = FastAPI(title="Stack-chan dashboard")
    if manager is None:
        manager = ConnectionManager()
    if sim is None:
        sim = SimLoop(manager.broadcast)
    if screen is None:
        # swappable LLM; None -> echo
        screen = Screen(sim, ai.from_env().chat if chat is None else chat)
    screen_tasks: set[asyncio.Task] = set()
    # The page whose finger is on the head, and the one whose hand holds it.
    grips: dict[str, WebSocket] = {}

    def note_grip(ws: WebSocket, msg: dict) -> None:
        """Remember which page the robot is held by, from a message that it obeyed."""
        kind = msg.get("type")
        if kind == contract.MSG_TOUCH:
            holds = any(msg["intensity"])
        elif kind == contract.MSG_HOLD_HEAD:
            holds = (msg["pan"], msg["tilt"]) != (None, None)
        else:
            return
        if holds:
            grips[kind] = ws
        else:
            grips.pop(kind, None)

    def let_go(ws: WebSocket) -> None:
        """The finger and the hand on a page are gone with it."""
        for kind in [kind for kind, page in grips.items() if page is ws]:
            del grips[kind]
            if kind == contract.MSG_TOUCH:
                sim.touch((0, 0, 0))
            elif sim.is_product:
                sim.hold_head(None, None)

    async def use_screen(ws: WebSocket, action: Coroutine) -> None:
        """Carry out a press or an utterance, reporting errors to the page."""
        try:
            await action
        except Exception as exc:
            manager.send(ws, {"type": contract.MSG_ERROR, "message": str(exc)})

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        tasks = [asyncio.create_task(sim.run())]
        if remote is not None:
            tasks.append(asyncio.create_task(remote.run()))
        if agent is not None:
            tasks.append(asyncio.create_task(agent.run()))
        if radio is not None:
            tasks.append(asyncio.create_task(radio.run()))
        tasks.append(asyncio.create_task(screen.run()))
        try:
            yield
        finally:
            sim.stop()
            tasks += screen_tasks
            for task in tasks:
                task.cancel()
            for result in await asyncio.gather(*tasks, return_exceptions=True):
                if isinstance(result, Exception):
                    _log.error("途中で止まっていた処理があります", exc_info=result)

    app.router.lifespan_context = lifespan
    app.state.sim = sim
    app.state.manager = manager

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True}

    @app.get("/api/model")
    async def api_model() -> JSONResponse:
        return JSONResponse(contract.model_metadata())

    @app.get("/meshes/{name}")
    async def meshes(name: str) -> Response:
        # Only names from the directory itself: no other path, however it is written.
        for path in _MESH_DIR.glob("*.stl"):
            if path.name == name:
                return Response(content=path.read_bytes(), media_type="model/stl")
        return PlainTextResponse("not found", status_code=404)

    @app.get("/api/recording.csv")
    async def recording_csv() -> Response:
        return Response(
            content=sim.recording_csv(),
            media_type="text/csv",
            headers={
                "Content-Disposition": 'attachment; filename="recording.csv"'
            },
        )

    @app.get("/api/status.json")
    async def status_json() -> dict:
        return dataclasses.asdict(sim.status())

    @app.get("/api/traffic.json")
    async def traffic_json() -> JSONResponse:
        return JSONResponse(
            {"entries": sim.traffic.entries},
            headers={"Content-Disposition": 'attachment; filename="traffic.json"'},
        )

    app.include_router(m5stack_mcp.create_router(sim))
    app.add_middleware(
        LogHttp, log=sim.traffic, channel=CHANNEL_MCP, path=m5stack_mcp.PATH
    )

    if isinstance(radio, EspNowApp):

        @app.websocket(contract.ESPNOW_PATH)
        async def espnow_endpoint(ws: WebSocket, channel: int = 1) -> None:
            if _is_foreign(ws) or channel not in CHANNELS:
                await ws.close(code=1008)
                return
            await radio.serve(ws, channel)

    if isinstance(radio, BleApp):

        @app.websocket(contract.BLE_PATH)
        async def ble_endpoint(ws: WebSocket) -> None:
            if _is_foreign(ws):
                await ws.close(code=1008)
                return
            await radio.serve(ws)

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        if _is_foreign(ws):
            await ws.close(code=1008)
            return
        await manager.connect(ws)
        try:
            manager.send(ws, sim.state_message())
            traffic = contract.traffic_message(sim.traffic.entries, everything=True)
            manager.send(ws, traffic)
            if sim.preview_message:
                manager.send(ws, sim.preview_message)
            if sim.video_frame:
                manager.send(ws, contract.video_frame(sim.video_frame))
            while True:
                msg = await _receive(ws)
                if msg is None:
                    text = "JSON のオブジェクトではないメッセージです"
                    manager.send(ws, {"type": contract.MSG_ERROR, "message": text})
                    continue
                if msg.get("type") == contract.MSG_CLEAR_TRAFFIC:
                    sim.traffic.clear()
                    await manager.broadcast(
                        contract.traffic_message([], everything=True)
                    )
                    continue
                if msg.get("type") == contract.MSG_MIC_AUDIO:
                    if agent is not None:
                        with contextlib.suppress(KeyError, TypeError, ValueError):
                            await agent.hear(base64.b64decode(msg["opus"]))
                    continue
                if msg.get("type") == contract.MSG_MIC_PCM:
                    with contextlib.suppress(KeyError, TypeError, ValueError):
                        screen.hear_pcm(base64.b64decode(msg["pcm"]))
                    continue
                if msg.get("type") == contract.MSG_SNAPSHOT:
                    with contextlib.suppress(KeyError, TypeError, ValueError):
                        sim.snapshot_taken(msg["id"], base64.b64decode(msg["jpeg"]))
                    continue
                if msg.get("type") == contract.MSG_RECORDED:
                    screen.recorded()
                    continue
                # These take a while; other messages go on meanwhile.
                action = None
                if msg.get("type") == contract.MSG_USER_UTTERANCE:
                    action = screen.hear(str(msg.get("text") or ""))
                elif msg.get("type") == contract.MSG_PRESS:
                    area = msg.get("area")
                    if remote is not None and area in contract.REMOTE_AREAS:
                        action = remote.press(area)
                    elif agent is not None and area == contract.AREA_FACE:
                        action = agent.press()
                    else:
                        action = screen.press(area)
                if action is not None:
                    task = asyncio.create_task(use_screen(ws, action))
                    screen_tasks.add(task)
                    task.add_done_callback(screen_tasks.discard)
                    continue
                try:
                    changed = _dispatch(sim, msg)
                    note_grip(ws, msg)
                except Exception as exc:
                    manager.send(ws, {"type": contract.MSG_ERROR, "message": str(exc)})
                    continue
                if changed:
                    await manager.broadcast(sim.state_message())
        except WebSocketDisconnect:
            pass
        except Exception:
            _log.exception("画面からのメッセージを処理できませんでした")
        finally:
            manager.disconnect(ws)
            let_go(ws)

    # Mount static frontend last so API routes take precedence. The directory is
    # built by another agent; create a placeholder if missing so startup works.
    _STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/", _Pages(directory=str(_STATIC_DIR), html=True), name="static")

    return app


app = create_app()
