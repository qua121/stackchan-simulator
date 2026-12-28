"""AI_StackChan2-compatible HTTP layer.

Independent implementation of the same HTTP routes that the AI_StackChan2 device
firmware (robo8080/AI_StackChan2) exposes on port 80, written with reference to its
published source code so external apps that drive a real
"AIスタックチャン" over Wi-Fi can talk to this simulator unchanged. No firmware
source code is copied.

Routes and the device behaviour they emulate:

    GET  /            -> 200 text/html   "hello" page
    GET  /inline      -> 200 text/plain  "this works as well"
    GET  /speech      -> 200 text/plain  "OK"   args: say, voice
    GET  /face        -> 200 text/plain  "OK"   arg: expression (0-5)
    GET  /chat        -> 200 text/html   ChatGPT reply  args: text, voice
    GET  /apikey      -> 200 text/html   API-key form
    POST /apikey_set  -> 200 text/plain  "OK"   args: openai, voicevox, sttapikey
    GET  /role        -> 200 text/html   role form
    POST /role_set    -> 200 text/html   raw body = role; chat JSON in <pre>
    GET  /role_get    -> 200 text/html   chat JSON in <pre>
    GET  /setting     -> 200 text/plain  "OK"   args: volume, speaker, led
    (404)             -> 404 text/html   request echo

Routes listed as GET accept any method on the device; the two POST routes answer
404 to anything else. Arguments may come from the query string, a urlencoded body
or a multipart body (read by :mod:`.esp32_http`). Any other body arrives as the
argument ``plain``, which is what ``/role_set`` reads: a urlencoded ``/role_set``
therefore *clears* the role, exactly as on the device. Content types carry no charset,
and bodies are not HTML-escaped, also as on the device.

`/face` index mapping (0=neutral,1=happy,2=sleepy,3=doubt,4=sad,5=angry) matches
the AI_StackChan2 `/face` behaviour and lives in
:data:`contract.EXPRESSION_BY_INDEX`.

The handlers mutate a shared :class:`~stackchan_sim.web.simloop.SimLoop`; the
avatar/speech state then propagates to the browser via the dashboard's telemetry
stream. No audio is produced here. Without an LLM, `/chat` echoes the input as its
"reply"; this is a documented stub, not device-identical text.

The device's web server is single-threaded and is not polled during playback, so
requests are handled one at a time and wait until the current speech has ended. A
request is handled even if its sender has given up by then.
"""

from __future__ import annotations

import json

from fastapi import FastAPI, Request
from fastapi.responses import Response

from . import llm
from .conversation import FIRST_MESSAGES, converse, request_messages
from .device_http import (
    ANY_METHOD,
    HEAD,
    NO_SCRIPTS,
    create_device_app,
    get_arg,
    html_page,
    plain_text,
    request_args,
    to_int,
)
from .llm import ChatBackend
from .simloop import SimLoop

# Volume the device falls back to when /setting is called without ``volume``.
_DEFAULT_VOLUME = 180
_MAX_VOLUME = 255
_MAX_SPEAKER = 60

# Model name the device reports in its chat JSON (/role_set, /role_get).
_DEVICE_CHAT_MODEL = "gpt-4o-mini"


def _page(title: str, content: str, script: str) -> str:
    return f"""<!DOCTYPE html>
<html>
<head><meta charset="UTF-8"><title>{title}</title></head>
<body><h1>{title}</h1>{content}<script>{script}</script></body>
</html>"""


# The settings pages, with the same fields and requests as the device's. Neither shows
# the current values.
_APIKEY_PAGE = _page(
    "APIキー設定",
    """
<form>
<label for="openai">OpenAI API Key</label>
<input type="text" id="openai" name="openai"><br>
<label for="voicevox">VoiceVox API Key</label>
<input type="text" id="voicevox" name="voicevox"><br>
<label for="sttapikey">Speech to Text API Key</label>
<input type="text" id="sttapikey" name="sttapikey"><br>
<button type="button">送信する</button>
</form>
""",
    # An empty field is left out, which clears that key like an empty value would.
    """
document.querySelector("button").onclick = async () => {
  const data = new FormData();
  for (const input of document.querySelectorAll("input")) {
    if (input.value) data.append(input.name, input.value);
  }
  let ok = false;
  try {
    ok = (await fetch("/apikey_set", { method: "POST", body: data })).ok;
  } catch { /* reported below */ }
  alert(ok ? "データを送信しました！" : "送信に失敗しました。");
};
""",
)
# Sent as text/plain, because /role_set reads only that. Its answer replaces the page.
_ROLE_PAGE = _page(
    "ロール設定",
    """
<form>
<label for="textarea">ここにロールを記述してください。:</label><br>
<textarea id="textarea" name="textarea" style="width: 80%; height: 200px"></textarea><br>
<input type="submit" value="Submit">
</form>
""",
    """
document.querySelector("form").onsubmit = async (event) => {
  event.preventDefault();
  const sent = fetch("/role_set", {
    method: "POST",
    headers: { "Content-Type": "text/plain;charset=UTF-8" },
    body: document.getElementById("textarea").value.trim(),
  });
  alert("Data sent successfully!");
  const page = await (await sent).text();
  document.open();
  document.write(page);
  document.close();
};
""",
)


_DEVICE_ROOT = (
    '<html><head><meta charset="UTF-8"/></head><body><pre>hello from m5stack!\n'
    "&boxdr;&boxh;&boxh;&boxh;&boxdl;\n&boxv;&#729;_&#729;&boxv;\n"
    "&boxur;&boxh;&boxh;&boxh;&boxul;</pre></body></html>"
)


def _to_capped(value: str, maximum: int) -> int:
    """Parse as the device's unsigned size: negatives wrap, so they hit the cap."""
    number = to_int(value)
    return maximum if number < 0 else min(number, maximum)


def _chat_json(sim: SimLoop) -> str:
    """The device's latest chat request document, pretty-printed."""
    if sim.chat_messages is None:  # it asked without a role; see request_messages()
        return "null"
    messages = sim.chat_messages or request_messages(sim) or FIRST_MESSAGES
    doc = {"model": _DEVICE_CHAT_MODEL, "messages": messages}
    return json.dumps(doc, ensure_ascii=False, indent=2).replace("\n", "\r\n")


def create_compat_app(
    sim: SimLoop,
    chat_backend: ChatBackend | None = None,
) -> FastAPI:
    """Build the AI_StackChan2-compatible FastAPI app around a shared ``sim``.

    ``chat_backend`` is an optional async ``(messages) -> str | None`` used by
    ``/chat``. When omitted it is built from the environment via
    :func:`llm.from_env`; if that is also unconfigured, ``/chat`` echoes its
    input (the device-compatible interface still works without any LLM).
    """
    app = create_device_app(sim, "AI_StackChan2 compatible API")
    if chat_backend is None:
        chat_backend = llm.from_env()

    @app.api_route("/", methods=ANY_METHOD)
    async def root() -> Response:
        if sim.like_device:
            return html_page(_DEVICE_ROOT)
        return html_page(
            '<html><head><meta charset="UTF-8"/></head><body><pre>'
            "hello from stackchan simulator!\n"
            "AI_StackChan2-compatible endpoints: "
            "/speech /face /chat /setting /role /role_get /apikey"
            "</pre></body></html>"
        )

    @app.api_route("/speech", methods=ANY_METHOD)
    async def speech(request: Request) -> Response:
        args = request_args(request)
        sim.speak(get_arg(args, "say"), get_arg(args, "voice") or None)
        return plain_text("OK")

    @app.api_route("/chat", methods=ANY_METHOD)
    async def chat(request: Request) -> Response:
        args = request_args(request)
        if voice := get_arg(args, "voice"):
            sim.set_voice(voice)
        reply = await converse(sim, chat_backend, get_arg(args, "text"))
        return html_page(f"{HEAD}<body>{reply}</body>", headers=NO_SCRIPTS)

    @app.api_route("/setting", methods=ANY_METHOD)
    async def setting(request: Request) -> Response:
        args = request_args(request)
        volume, speaker, led = (get_arg(args, k) for k in ("volume", "speaker", "led"))
        sim.set_setting(
            volume=_to_capped(volume, _MAX_VOLUME) if volume else _DEFAULT_VOLUME,
            speaker=_to_capped(speaker, _MAX_SPEAKER) if speaker else None,
            led=(led == "on") if led else None,
        )
        return plain_text("OK")

    @app.api_route("/role", methods=ANY_METHOD)
    async def role_form() -> Response:
        return html_page(_ROLE_PAGE)

    @app.post("/role_set")
    async def role_set(request: Request) -> Response:
        sim.set_role(get_arg(request_args(request), "plain"))
        return html_page(
            f"<html><body><pre>{_chat_json(sim)}</pre></body></html>",
            headers=NO_SCRIPTS,
        )

    @app.api_route("/role_get", methods=ANY_METHOD)
    async def role_get() -> Response:
        return html_page(
            f"{HEAD}<html><body><pre>{_chat_json(sim)}</pre></body></html>",
            headers=NO_SCRIPTS,
        )

    @app.api_route("/apikey", methods=ANY_METHOD)
    async def apikey_form() -> Response:
        return html_page(_APIKEY_PAGE)

    @app.post("/apikey_set")
    async def apikey_set(request: Request) -> Response:
        args = request_args(request)
        sim.set_api_keys(
            **{name: get_arg(args, name) for name in ("openai", "voicevox", "sttapikey")}
        )
        return plain_text("OK")

    return app
