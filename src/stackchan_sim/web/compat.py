"""AI_StackChan2-compatible HTTP layer.

Independent implementation of the same HTTP routes that the AI_StackChan2 device
firmware (robo8080/AI_StackChan2) exposes on port 80, written by referring to its
publicly observable API behaviour so external apps that drive a real
"AIスタックチャン" over Wi-Fi can talk to this simulator unchanged. No firmware
source code is copied; this is a clean-room compatibility layer.

Routes and the device behaviour they emulate:

    GET  /            -> 200 text/html   "hello" page
    GET  /inline      -> 200 text/plain  "this works as well"
    GET  /speech      -> 200 text/plain  "OK"   args: say, voice
    GET  /face        -> 200 text/plain  "OK"   arg: expression (0-5)
    GET  /chat        -> 200 text/html   ChatGPT reply  args: text, voice
    GET  /apikey      -> 200 text/html   API-key form
    POST /apikey_set  -> stores keys
    GET  /role        -> 200 text/html   role form
    POST /role_set    -> stores role
    GET  /role_get    -> 200 text/html   current role (JSON in <pre>)
    GET  /setting     -> 200 text/plain  "OK"   args: volume, speaker, led
    (404)             -> plain-text not-found

`/face` index mapping (0=neutral,1=happy,2=sleepy,3=doubt,4=sad,5=angry) matches
the AI_StackChan2 `/face` behaviour and lives in
:data:`contract.EXPRESSION_BY_INDEX`.

The handlers mutate a shared :class:`~stackchan_sim.web.simloop.SimLoop`; the
avatar/speech state then propagates to the browser via the dashboard's telemetry
stream. No audio or ChatGPT call is made -- the interface is emulated so clients
behave as they would against real hardware. `/chat` echoes the input as its
"reply" (no LLM); this is a documented stub, not device-identical text.
"""

from __future__ import annotations

import html
import json
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from . import contract, llm
from .llm import ChatBackend
from .simloop import SimLoop


def _int_or(value: str | None, default: int) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


async def _form(request: Request) -> dict[str, str]:
    """Parse an application/x-www-form-urlencoded POST body.

    Done manually (last value wins) to avoid a python-multipart dependency for
    these simple device-compatible forms.
    """
    body = (await request.body()).decode("utf-8")
    return {k: v[-1] for k, v in parse_qs(body, keep_blank_values=True).items()}


def create_compat_app(
    sim: SimLoop,
    chat_backend: ChatBackend | None = None,
) -> FastAPI:
    """Build the AI_StackChan2-compatible FastAPI app around a shared ``sim``.

    ``chat_backend`` is an optional async ``(text, role) -> str | None`` used by
    ``/chat``. When omitted it is built from the environment via
    :func:`llm.from_env`; if that is also unconfigured, ``/chat`` echoes its
    input (the device-compatible interface still works without any LLM).
    """
    app = FastAPI(title="AI_StackChan2 compatible API")
    app.state.sim = sim
    if chat_backend is None:
        chat_backend = llm.from_env()

    @app.get("/", response_class=HTMLResponse)
    async def root() -> str:
        return (
            '<html><head><meta charset="UTF-8"/></head><body><pre>'
            "hello from stackchan simulator!\n"
            "AI_StackChan2-compatible endpoints: "
            "/speech /face /chat /setting /role /role_get /apikey"
            "</pre></body></html>"
        )

    @app.get("/inline", response_class=PlainTextResponse)
    async def inline() -> str:
        return "this works as well"

    @app.get("/speech", response_class=PlainTextResponse)
    async def speech(request: Request) -> str:
        qp = request.query_params
        sim.speak(qp.get("say", ""), qp.get("voice"))
        return "OK"

    @app.get("/face", response_class=PlainTextResponse)
    async def face(request: Request) -> str:
        idx = _int_or(request.query_params.get("expression"), contract.EXPRESSION_NEUTRAL)
        idx = max(0, min(len(contract.EXPRESSION_BY_INDEX) - 1, idx))
        sim.set_expression(idx)
        return "OK"

    @app.get("/chat", response_class=HTMLResponse)
    async def chat(request: Request) -> str:
        qp = request.query_params
        text = qp.get("text", "")
        reply: str | None = None
        if chat_backend is not None:
            try:
                reply = await chat_backend(text, sim.role)
            except Exception:
                reply = None  # never 500: fall back to echo on any LLM failure
        if not reply:
            reply = text  # echo stub when no LLM is configured/available
        sim.speak(reply, qp.get("voice"))
        return f"<html><body><pre>{html.escape(reply)}</pre></body></html>"

    @app.get("/setting", response_class=PlainTextResponse)
    async def setting(request: Request) -> str:
        qp = request.query_params
        led = None
        if "led" in qp:
            led = qp.get("led", "").lower() == "on"
        sim.set_setting(
            volume=_int_or(qp.get("volume"), sim.volume) if "volume" in qp else None,
            speaker=_int_or(qp.get("speaker"), sim.speaker) if "speaker" in qp else None,
            led=led,
        )
        return "OK"

    @app.get("/role", response_class=HTMLResponse)
    async def role_form() -> str:
        return (
            '<html><head><meta charset="UTF-8"/></head><body>'
            '<form method="POST" action="/role_set">'
            f'<textarea name="role" rows="10" cols="60">{html.escape(sim.role)}</textarea>'
            '<br/><input type="submit" value="Set"/></form></body></html>'
        )

    @app.post("/role_set", response_class=HTMLResponse)
    async def role_set(request: Request) -> str:
        form = await _form(request)
        sim.set_role(form.get("role", ""))
        return '<html><body><pre>OK</pre></body></html>'

    @app.get("/role_get", response_class=HTMLResponse)
    async def role_get() -> str:
        body = json.dumps({"role": sim.role}, ensure_ascii=False, indent=2)
        return f"<html><body><pre>{html.escape(body)}</pre></body></html>"

    @app.get("/apikey", response_class=HTMLResponse)
    async def apikey_form() -> str:
        return (
            '<html><head><meta charset="UTF-8"/></head><body>'
            '<form method="POST" action="/apikey_set">'
            'OpenAI: <input name="openai"/><br/>'
            'VoiceVox: <input name="voicevox"/><br/>'
            'STT: <input name="stt"/><br/>'
            '<input type="submit" value="Set"/></form></body></html>'
        )

    @app.post("/apikey_set", response_class=HTMLResponse)
    async def apikey_set(request: Request) -> str:
        form = await _form(request)
        sim.set_api_keys(
            openai=form.get("openai", ""),
            voicevox=form.get("voicevox", ""),
            stt=form.get("stt", ""),
        )
        return '<html><body><pre>OK</pre></body></html>'

    @app.exception_handler(404)
    async def not_found(request: Request, _exc) -> PlainTextResponse:
        return PlainTextResponse(
            f"File Not Found\n\nURI: {request.url.path}\nMethod: {request.method}\n",
            status_code=404,
        )

    return app
