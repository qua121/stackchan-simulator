"""AI_StackChan_Ex's HTTP API.

    GET  /, /config.html, /config.js, /personalize.html, /personalize.js   settings pages
    GET  /inline          -> "this works as well"
    GET  /speech          -> "OK" at the end of the speech   arg: say
    GET  /face            -> "OK"   arg: expression (0-5)
    GET  /chat            -> a page without the answer, at the end of the speech  arg: text
    POST /role_set        -> body = role; empty for the default one
    GET  /role_get, /memory_get, /memory_clear   -> text
    GET  /config          -> the settings as JSON
    POST /config          -> saves them; they count after a restart
    POST /config/restart  -> "Restarting", then restarts

Routes listed as GET accept any method, except for ``/config``. The ``voice`` argument of
AI_StackChan2 is ignored, as on the device.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import Response
from starlette.background import BackgroundTask

from .. import arduino_json
from ..device_http import (
    ANY_METHOD,
    HEAD,
    NoAnswer,
    create_device_app,
    get_arg,
    html_page,
    plain_text,
    request_args,
)
from ..traffic import CHANNEL_HTTP
from .config import InvalidConfig
from .robot import PoweredOff, Robot
from .tools import Crash

_PAGES = Path(__file__).parent / "pages"
_RESTART_DELAY_S = 0.2
_BREAKS_FILE = "送られた設定に、設定ファイルを壊す文字があります。実機はファイルを読むときに異常終了します"

_log = logging.getLogger(__name__)


def _json(value: object) -> Response:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return Response(text, headers={"content-type": "application/json"})


def _no_llm() -> Response:
    return plain_text("LLM is not ready", 503)


def create_ex_app(robot: Robot) -> FastAPI:
    sim = robot.sim
    app = create_device_app(sim, "AI_StackChan_Ex compatible API", lambda: robot.off)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        task = asyncio.create_task(robot.run())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    app.router.lifespan_context = lifespan

    def add_page(path: str, file: str, kind: str) -> None:
        content = (_PAGES / file).read_bytes()

        @app.api_route(path, methods=ANY_METHOD)
        async def page() -> Response:
            return Response(content, headers={"content-type": kind})

    add_page("/", "home.html", "text/html")
    for name in ("config", "personalize"):
        add_page(f"/{name}.html", f"{name}.html", "text/html")
        add_page(f"/{name}.js", f"{name}.js", "application/javascript")

    @app.api_route("/speech", methods=ANY_METHOD)
    async def speech(request: Request) -> Response:
        if not robot.can_speak:
            return plain_text("Speech API is disabled in the full-duplex experiment", 503)
        with sim.occupy():
            try:
                await robot.until_off(robot.speech(get_arg(request_args(request), "say")))
            except PoweredOff:
                return NoAnswer()
        return plain_text("OK")

    @app.api_route("/chat", methods=ANY_METHOD)
    async def chat(request: Request) -> Response:
        try:
            await robot.until_off(robot.chat(get_arg(request_args(request), "text")))
        except PoweredOff:
            return NoAnswer()
        except Crash:
            await robot.restart()
            return NoAnswer()
        return html_page(f"{HEAD}<body></body>")

    @app.post("/role_set")
    async def role_set(request: Request) -> Response:
        if not robot.llm_ready:
            return _no_llm()
        robot.set_role(get_arg(request_args(request), "plain"))
        return plain_text("Role set successful")

    @app.api_route("/role_get", methods=ANY_METHOD)
    async def role_get() -> Response:
        return plain_text(robot.role) if robot.llm_ready else _no_llm()

    @app.api_route("/memory_get", methods=ANY_METHOD)
    async def memory_get() -> Response:
        return plain_text(robot.user_info) if robot.llm_ready else _no_llm()

    @app.api_route("/memory_clear", methods=ANY_METHOD)
    async def memory_clear() -> Response:
        if not robot.llm_ready:
            return _no_llm()
        robot.set_user_info("")
        return plain_text("Memory clear successful")

    @app.get("/config")
    async def config_get() -> Response:
        return _json(robot.config.document())

    @app.post("/config")
    async def config_post(request: Request) -> Response:
        try:
            given = arduino_json.loads(get_arg(request_args(request), "plain"))
        except arduino_json.DeserializationError as exc:
            return plain_text(f"JSON parse error: {exc}", 400)
        try:
            robot.config.save(given)
        except InvalidConfig as exc:
            return plain_text(str(exc), 400)
        except Crash:
            _log.warning(_BREAKS_FILE)
            sim.traffic.add(CHANNEL_HTTP, "異常終了", response=_BREAKS_FILE, ok=False)
            await robot.restart()
            return NoAnswer()
        return _json({"status": "ok"})

    async def restart_soon() -> None:
        await asyncio.sleep(_RESTART_DELAY_S)
        await robot.restart()

    @app.post("/config/restart")
    async def config_restart() -> Response:
        answer = plain_text("Restarting")
        answer.background = BackgroundTask(restart_soon)
        return answer

    return app
