"""AI_StackChan_Ex (3e52c1b) の公式の既定ビルド (env:m5stack-cores3-realtime) との照合。

OpenAI の Live API の代わりに、この中のサーバーにつなぐ。期待する値は公式コードから書いた。
"""

import base64
import json
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect
from websockets.sync.server import serve

from detail_check import Device
from ex_check import (HTML, PLAIN, SCHEMA, Dash, McpServer, bubble, config, main, parts,
                      send_config, swing, tool)

HTTP = "HTTP API (AI_StackChan_Ex 既定ビルド)"
SESSION = "会話の接続 (AI_StackChan_Ex 既定ビルド)"
TOOL = "会話中のツール (AI_StackChan_Ex 既定ビルド)"
SCREEN = "本体の画面と首の動き (AI_StackChan_Ex 既定ビルド)"
ITEMS = []
FIRMWARE = "ai-stackchan-ex-realtime"
READY, TALKING = "Please touch", "Listening..."
BUILT_IN = ["update_memory", "set_avatar_expression", "timer", "timer_change", "get_date", "get_time", "get_week",
            "get_volume", "get_brightness", "set_volume", "set_brightness"]


def item(area, name, source):
    def add(fn):
        ITEMS.append((area, name, source, fn))
        return fn
    return add


class Live:
    """Live API の代わり。始める要求と終える要求に答え、届いた要求を覚える。"""

    def __init__(self, starts=True, closes=True):
        self.starts, self.closes = starts, closes
        self.connections, self.messages, self.audio = [], [], []
        self.ws = None
        self.server = serve(self.talk, "127.0.0.1", 0, max_size=None)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"ws://127.0.0.1:{self.server.socket.getsockname()[1]}"

    def talk(self, ws):
        self.ws = ws
        self.connections.append((ws.request.path, ws.request.headers.get("Authorization")))
        try:
            for text in ws:
                message = json.loads(text)
                if message["type"] == "session.input_audio.append":
                    self.audio.append(base64.b64decode(message["audio"]))
                    continue
                self.messages.append(message)
                if message["type"] == "session.start" and self.starts:
                    self.send(type="session.started", session={"id": "s1"})
                if message["type"] == "session.close" and self.closes:
                    self.send(type="session.closed", session={"id": "s1"}, usage={"seconds": 1.5}, reason="client")
        except ConnectionClosed:
            pass

    def send(self, **message):
        self.ws.send(json.dumps(message, ensure_ascii=False))

    def kinds(self):
        return [m["type"] for m in self.messages]

    def of(self, kind):
        return [m for m in self.messages if m["type"] == kind]

    def event(self, kind, delegation="d1", **event):
        self.send(type="response.event", delegation_id=delegation, event={"type": kind, **event})

    def call(self, name, arguments="{}", call_id="c1", response="r1", **options):
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments, ensure_ascii=False)
        self.event("response.output_item.done", response_id=response, **options,
                   item={"type": "function_call", "call_id": call_id, "name": name, "arguments": arguments})

    def outputs(self):
        return {m["item"]["call_id"]: m["item"]["output"] for m in self.of("response.item.create")}


def wait(ready, timeout=5.0):
    Dash.wait(ready, timeout)


@contextmanager
def live(server=None, talking=False, speed=20, **options):
    """本体、ダッシュボード、サーバー。talking なら会話を始めた所から。"""
    server = server or Live()
    with Device(speed=speed, firmware=FIRMWARE, live_url=server.url, **options) as d:
        dash = Dash(d)
        try:
            bubble(d, READY)
            if talking:
                dash.press("listen")
                bubble(d, TALKING)
            yield d, dash, server
        finally:
            dash.ws.close()
            server.server.shutdown()


def tools_result(*calls, **options):
    """会話中にツールを順に呼び、それぞれの答えを返す。"""
    with live(talking=True, **options) as (d, dash, server):
        for i, (name, arguments) in enumerate(calls):
            server.call(name, arguments, f"c{i}")
            wait(lambda: f"c{i}" in server.outputs())
        return list(server.outputs().values()), d.status()


# ---- HTTP API ---------------------------------------------------------------
@item(HTTP, "/speech は話さず 503 で断る", "WebAPI.cpp handle_speech (GPTLIVE_FULL_DUPLEX)")
def speech():
    with live() as (d, _, _server):
        got = parts(d.get("/speech?say=a"))
        return got == (503, PLAIN, "Speech API is disabled in the full-duplex experiment") and not d.said, got


@item(HTTP, "/chat は何もせず、すぐに空のページを返す", "GPTLive.h chat, WebAPI.cpp handle_chat")
def chat():
    with live(speed=1) as (d, _, server):
        start = time.perf_counter()
        code, kind, body = parts(d.get("/chat?text=a"))
        took = time.perf_counter() - start
        time.sleep(.5)
        return (code, kind) == (200, HTML) and body.endswith("<body></body>") and took < .5 and not d.said and not server.messages, (code, body, took)


@item(HTTP, "役割と記憶の入口は使え、/config の名前は OpenAI GPT-Live", "WebAPI.cpp handle_role_get, handle_config_get")
def entries():
    with live() as (d, _, _server):
        got = [parts(d.get(p)) for p in ("/role_get", "/memory_get")]
        ui = json.loads(parts(d.get("/config"))[2])["ui"]
        return [g[0] for g in got] == [200, 200] and got[1][2] == "User Info: " and ui == {"openaiServiceLabel": "OpenAI GPT-Live"}, (got, ui)


@item(HTTP, "声を出している間も、すぐに答える", "main.cpp loop (web_server_handle_client), CoreS3FullDuplexAudio.cpp transmitLoop")
def answers_while_speaking():
    with live(talking=True, speed=1) as (d, _, server):
        server.send(type="session.output_audio.delta", delta=base64.b64encode(b"\0\x20" * 48000).decode())
        d.wait_until(lambda s: s.speaking, 2)
        start = time.perf_counter()
        d.get("/face?expression=1")
        took = time.perf_counter() - start
        return took < .5 and d.status().speaking, took


@item(HTTP, "MCP サーバーの登録がなければ、再起動は約1秒で済む", "GPTLive.cpp initTools (nMcpServers), main.cpp setup")
def quick_restart():
    took = []
    for servers in ([], [{"name": "m", "disabled": True, "url": "127.0.0.1", "port": 1}]):
        with live(speed=1) as (d, _, _server):
            send_config(d, config(mcpServers=servers))
            d.post("/config/restart", "text/plain", "")
            time.sleep(.4)
            start = time.perf_counter()
            d.get("/inline")
            took.append(time.perf_counter() - start)
    return .3 < took[0] < 2 and 3 < took[1] < 5, took


# ---- 会話の接続 -------------------------------------------------------------
@item(SESSION, "つながるまで「Connecting...」、つながると「Please touch」", "GPTLive.cpp GPTLive, onTransportConnected")
def connecting():
    with Device(speed=20, firmware=FIRMWARE) as d:
        time.sleep(.5)
        before = d.status().speech_text
    with live() as (d, _, _server):
        return before == "Connecting...", before


@item(SESSION, "保存した鍵を付けて /v1/live/sessions につなぐ", "GPTLive.cpp GPTLive")
def address():
    with live() as (d, _, server):
        d.post("/config", "application/json", json.dumps({"sec": {"apikey": {"aiservice": "my-key"}}}))
        d.post("/config/restart", "text/plain", "")
        wait(lambda: len(server.connections) == 2)
        return server.connections[-1] == ("/v1/live/sessions", "Bearer my-key"), server.connections


@item(SESSION, "切れると「Connecting...」に戻り、5秒ごとにつなぎ直す", "GPTLive.cpp onTransportDisconnected (setReconnectInterval)")
def reconnect():
    with live(speed=1) as (d, _, server):
        server.ws.close()
        bubble(d, "Connecting...")
        took = bubble(d, READY, 8)
        return 3.5 < took < 6.5 and len(server.connections) == 2, took


@item(SESSION, "上を押すと音の後に会話を始め、「Starting...」から「Listening...」になる", "RealtimeAiMod.cpp display_touched, GPTLive.cpp processSessionLifecycle")
def start():
    with live(Live(starts=False)) as (d, dash, server):
        dash.press("listen")
        took = bubble(d, "Starting...")
        wait(lambda: server.messages)  # 吹き出しより少し遅れて届く
        sent = server.kinds()
        server.send(type="session.started", session={"id": "s"})
        bubble(d, TALKING)
        return .7 < took < 1.2 and sent == ["session.start"], (took, sent)


@item(SESSION, "始めている間に上を押しても、変わらない", "GPTLive.cpp stopRealtimeRecord")
def press_starting():
    with live(Live(starts=False), speed=2) as (d, dash, server):
        dash.press("listen")
        bubble(d, "Starting...")
        dash.press("listen")
        time.sleep(1.5)
        got = d.status().speech_text, server.kinds()
        server.send(type="session.started", session={"id": "s"})
        bubble(d, TALKING)
        return got == ("Starting...", ["session.start"]), got


@item(SESSION, "会話中に上を押すと、音を待たずに終え、つなぎ直して待つ", "GPTLive.cpp closeSession, handleSessionEvent (session.closed), main.cpp sw_tone")
def stop():
    with live(Live(closes=False), talking=True) as (d, dash, server):
        dash.press("listen")
        took = bubble(d, "Stopping...")
        wait(lambda: "session.close" in server.kinds())
        sent = server.kinds()
        server.send(type="session.closed", session={"id": "s"}, usage={"seconds": 2})
        bubble(d, READY)
        return took < .4 and sent == ["session.start", "session.close"] and len(server.connections) == 2, (took, sent)


@item(SESSION, "session.start の中身", "GPTLive.cpp session_start, sendSessionStart")
def start_message():
    with live(talking=True) as (_, _dash, server):
        got = server.messages[0]
        s = got["session"]
        back = s["delegation"]["responses"]
        ok = got["event_id"] == "event_start" and s["model"] == "gpt-live-1" and s["store"] is False
        ok = ok and s["audio"] == {"format": {"type": "audio/pcm", "rate": 24000}, "output": {"voice": "marin"}}
        ok = ok and s["delegation"]["type"] == "responses" and back["model"] == "gpt-5.6-luna"
        return ok and back["tool_choice"] == "auto" and back["parallel_tool_calls"] is False, got


@item(SESSION, "指示の文は、役割、ツールの方針、記憶の順で始まる", "GPTLive.cpp sendSessionStart, load_role")
def instructions():
    with live(talking=True) as (_, _dash, server):
        s = server.messages[0]["session"]
        got = s["instructions"], s["delegation"]["responses"]["instructions"]
        begin = "You are an AI robot named Stack-chan. Please speak in Japanese. Memory function disabled. Do not use update_memory tool. "
        return all(t.startswith(begin) and "User Info: \n" in t for t in got) and "<|SpawnThinking|>" in got[0], got


@item(SESSION, "新しい役割は、再起動しなくても次の会話から効く", "GPTLive.cpp processSessionLifecycle (load_role)")
def new_role():
    with live(talking=True) as (d, dash, server):
        dash.press("listen")
        bubble(d, READY)
        d.post("/role_set", "text/plain", "猫です。")
        dash.press("listen")
        bubble(d, TALKING)
        got = server.of("session.start")[-1]["session"]["instructions"]
        return got.startswith("猫です。 Memory"), got[:80]


@item(SESSION, "会話中だけ、マイクの音を20ミリ秒ずつ送る", "GPTLive.cpp webSocketProcess, CoreS3FullDuplexAudio.h")
def microphone():
    with live(speed=1) as (d, dash, server):
        time.sleep(.5)
        before = len(server.audio)
        dash.press("listen")
        bubble(d, TALKING)
        first = len(server.audio)
        time.sleep(2)
        count = len(server.audio) - first
        return not before and 80 < count < 120 and {len(a) for a in server.audio} == {960}, (before, count)


@item(SESSION, "始める要求に15秒答えがないと、終える要求を送る", "GPTLive.cpp processSessionLifecycle (SESSION_START_TIMEOUT_MS)")
def start_timeout():
    with live(Live(starts=False, closes=False), speed=10) as (d, dash, server):
        dash.press("listen")
        bubble(d, "Starting...")
        took = 10 * bubble(d, "Stopping...")
        return 13 < took < 18 and server.kinds() == ["session.start", "session.close"], (took, server.kinds())


@item(SESSION, "終える要求に15秒答えがないと、切ってつなぎ直す", "GPTLive.cpp processSessionLifecycle (SESSION_CLOSE_TIMEOUT_MS)")
def close_timeout():
    with live(Live(closes=False), talking=True, speed=10) as (d, dash, server):
        dash.press("listen")
        bubble(d, "Stopping...")
        took = 10 * bubble(d, "Connecting...")
        bubble(d, READY)
        return 13 < took < 18 and len(server.connections) == 2, took


@item(SESSION, "60秒話さないと終える。文字の届いた会話で延び、空白だけでは延びない", "GPTLive.cpp processSessionLifecycle, onWebSocketEvent (lastConversationAt)")
def idle():
    with live(talking=True) as (d, _, server):
        time.sleep(1.5)
        server.send(type="session.input_transcript.delta", delta="やあ")
        time.sleep(1.5)
        server.send(type="session.output_transcript.delta", delta=" \n")
        between = server.kinds()
        took = 20 * (1.5 + bubble(d, READY))
        return between == ["session.start"] and 55 < took < 75, (between, took)


def closes_after(send):
    with live(talking=True) as (d, _, server):
        send(server)
        wait(lambda: "session.close" in server.kinds(), 3)
        bubble(d, READY)
        return len(server.connections) == 2, server.kinds()


@item(SESSION, "error が届くと、会話を終えてつなぎ直す", "GPTLive.cpp handleSessionEvent (error)")
def error():
    return closes_after(lambda s: s.send(type="error", error={"code": "x", "message": "y"}))


@item(SESSION, "読めない JSON が届くと、会話を終える", "GPTLive.cpp onWebSocketEvent")
def broken_json():
    return closes_after(lambda s: s.ws.send("{"))


@item(SESSION, "壊れた音が届くと、会話を終える", "GPTLive.cpp enqueueAudioDelta")
def broken_audio():
    return closes_after(lambda s: s.send(type="session.output_audio.delta", delta="abc"))


@item(SESSION, "知らない知らせと、会話の外で届いた session.started は無視する", "GPTLive.cpp handleSessionEvent")
def ignored():
    with live() as (d, _, server):
        server.send(type="session.started", session={"id": "s"})
        server.send(type="session.something")
        time.sleep(.5)
        return d.status().speech_text == READY and not server.messages and len(server.connections) == 1, d.status()


@item(SESSION, "届いた音を、話しているように出し、終わると止まる", "GPTLive.cpp enqueueAudioDelta, webSocketProcess (speaking), main.cpp lipSync")
def audio_out():
    with live(talking=True, speed=1) as (d, _, server):
        second = b"\x00\x20\x00\xe0" * 12000
        server.send(type="session.output_audio.delta", delta=base64.b64encode(second).decode())
        d.wait_until(lambda s: s.speaking, 2)
        started = time.perf_counter()
        d.wait_until(lambda s: not s.speaking, 4)
        took = time.perf_counter() - started
        return .7 < took < 1.5 and d.status().speech_text == TALKING, took


class Page:
    """ダッシュボードのページのつもりで、マイクの音を送り、流れてきた声を覚える。"""

    def __init__(self, d):
        self.ws = connect(d.dashboard_url.replace("http", "ws") + "/ws", max_size=None)
        self.sounds, self.effects = [], []
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        for text in self.ws:
            message = json.loads(text)
            if message["type"] in ("audio_pcm", "stop_audio"):
                self.sounds.append(message)
            elif message["type"] == "audio_gain":
                self.gain = message["gain"]
            elif message["type"] == "sound":
                self.effects.append(message)

    def speak(self, sound):
        self.ws.send(json.dumps({"type": "mic_pcm", "pcm": base64.b64encode(sound).decode()}))


@item(SESSION, "マイクの音が、そのまま順に届く", "GPTLive.cpp webSocketProcess, CoreS3FullDuplexAudio.cpp receiveLoop")
def microphone_sound():
    with live(talking=True, speed=1) as (d, _, server):
        page = Page(d)
        frames = [bytes([n, 1]) * 480 for n in range(1, 41)]
        for frame in frames:
            page.speak(frame)
            time.sleep(.02)
        wait(lambda: frames[-1] in server.audio)
        got = [a for a in server.audio if any(a)]
        return got == frames, [a[0] for a in got]


@item(SESSION, "会話していない間のマイクの音は送らない", "GPTLive.cpp webSocketProcess, CoreS3FullDuplexAudio.cpp setCapture")
def microphone_off():
    with live(speed=1) as (d, dash, server):
        page = Page(d)
        page.speak(b"\1\1" * 480)
        time.sleep(.3)
        dash.press("listen")
        bubble(d, TALKING)
        page.speak(b"\2\1" * 480)
        wait(lambda: any(any(a) for a in server.audio))
        got = [a for a in server.audio if any(a)]
        return got == [b"\2\1" * 480], [a[:2] for a in got]


@item(SESSION, "届いた声を鳴らす間も、マイクの音を送り続ける", "GPTLive.cpp webSocketProcess, CoreS3FullDuplexAudio.cpp transmitLoop")
def both_ways():
    with live(talking=True, speed=1) as (d, _, server):
        page = Page(d)
        second = b"\x00\x20\x00\xe0" * 12000
        server.send(type="session.output_audio.delta", delta=base64.b64encode(second).decode())
        d.wait_until(lambda s: s.speaking, 2)
        before = len(server.audio)
        for _ in range(20):
            page.speak(b"\3\1" * 480)
            time.sleep(.02)
        wait(lambda: len(server.audio) >= before + 20)
        heard = b"".join(base64.b64decode(m["pcm"]) for m in page.sounds)
        loud = {(m["sample_rate"], round(m["gain"], 3)) for m in page.sounds}
        return heard == second and loud == {(24000, round((120 / 255) ** 2, 3))}, (len(heard), loud)


@item(SESSION, "会話を終えると、残りの声を鳴らさない", "GPTLive.cpp closeSession, stopAudio, CoreS3FullDuplexAudio.cpp end")
def cut_off():
    with live(talking=True, speed=1) as (d, dash, server):
        page = Page(d)
        server.send(type="session.output_audio.delta", delta=base64.b64encode(b"\0\x20" * 48000).decode())
        d.wait_until(lambda s: s.speaking, 2)
        dash.press("listen")
        wait(lambda: page.sounds and page.sounds[-1]["type"] == "stop_audio")
        d.wait_until(lambda s: not s.speaking, 1)
        return True, len(page.sounds)


@item(SESSION, "音量を下げると、続きの声が小さくなる", "GPTLive.cpp webSocketProcess (setVolume), CoreS3FullDuplexAudio.cpp transmitLoop")
def quieter():
    with live(talking=True, speed=1) as (d, _, server):
        page = Page(d)
        sound = base64.b64encode(b"\0\x20" * 2400).decode()
        server.call("set_volume", {"volume": 51})
        wait(lambda: server.outputs())
        server.send(type="session.output_audio.delta", delta=sound)
        wait(lambda: page.sounds)
        return abs(page.sounds[0]["gain"] - .04) < 1e-6, page.sounds[0]["gain"]


@item(SESSION, "話している途中で音量を下げると、残りの声も小さくなる", "CoreS3FullDuplexAudio.cpp transmitLoop (volume_)")
def quieter_now():
    with live(talking=True, speed=1) as (d, _, server):
        page = Page(d)
        server.send(type="session.output_audio.delta", delta=base64.b64encode(b"\0\x20" * 48000).decode())
        d.wait_until(lambda s: s.speaking, 2)
        server.call("set_volume", {"volume": 51})
        wait(lambda: abs(getattr(page, "gain", 1) - .04) < 1e-6, 2)
        return d.status().speaking, page.gain


@item(SESSION, "始める要求が60KBを超えると、送らずに終える", "GPTLive.cpp sendSessionStart (measureJson)")
def too_long_role():
    with live() as (d, dash, server):
        d.post("/role_set", "text/plain", "a" * 31_000)
        dash.press("listen")
        wait(lambda: server.messages)
        return server.kinds() == ["session.close"], server.kinds()


@item(SESSION, "1回に100KB、合わせて512KBを超える声が届くと、会話を終える", "GPTLive.cpp enqueueAudioDelta, CoreS3FullDuplexAudio.cpp enqueue")
def too_much_sound():
    def piece(size):
        return base64.b64encode(b"\0\1" * (size // 2)).decode()

    one = closes_after(lambda s: s.send(type="session.output_audio.delta", delta=piece(103_000)))
    with live(talking=True, speed=1) as (d, _, server):
        for _ in range(5):
            server.send(type="session.output_audio.delta", delta=piece(99_000))
        time.sleep(.5)
        between = "session.close" in server.kinds()
        server.send(type="session.output_audio.delta", delta=piece(99_000))
        wait(lambda: "session.close" in server.kinds(), 2)
    return one[0] and not between, (one, between)


# ---- 会話中のツール ---------------------------------------------------------
@item(TOOL, "裏の LLM に渡すツールの名前と順番。ウェイクワードのツールはない", "GPTLive.cpp initTools, FunctionCall.cpp json_Functions")
def tool_names():
    with live(talking=True) as (_, _dash, server):
        tools = server.messages[0]["session"]["delegation"]["responses"]["tools"]
        ok = tools[0] == {"type": "web_search"} and [t["name"] for t in tools[1:]] == BUILT_IN
        return ok and all(t["type"] == "function" and t["strict"] is False and t["description"] for t in tools[1:]), tools


@item(TOOL, "MCP サーバーのツールは、自分のツールの後に加わり、呼べる", "GPTLive.cpp initTools, MCPClient.cpp mcp_call_tool")
def mcp():
    mcp = McpServer([tool("weather")])
    with live() as (d, dash, server):
        send_config(d, config(mcpServers=[mcp.entry()]))
        d.post("/config/restart", "text/plain", "")
        wait(lambda: len(server.connections) == 2)
        bubble(d, READY)
        dash.press("listen")
        bubble(d, TALKING)
        tools = server.messages[0]["session"]["delegation"]["responses"]["tools"]
        server.call("weather", {"place": "函館"})
        wait(lambda: server.outputs())
        got = json.loads(server.outputs()["c1"])["result"]["content"][0]["text"]
        want = {"type": "function", "name": "weather", "description": "説明 parameters", "parameters": SCHEMA, "strict": False}
        return tools[-1] == want and got == "25度", (tools[-1], got)


@item(TOOL, "説明のない MCP のツールは、説明が null という文字になる", "GPTLive.cpp initTools (as<String>), ArduinoJson ConverterImpl.hpp")
def no_description():
    server = McpServer([{"name": "bare", "inputSchema": {"type": "object"}}])
    with live() as (d, dash, llm):
        send_config(d, config(mcpServers=[server.entry()]))
        d.post("/config/restart", "text/plain", "")
        wait(lambda: len(llm.connections) == 2)
        bubble(d, READY)
        dash.press("listen")
        bubble(d, TALKING)
        got = llm.messages[0]["session"]["delegation"]["responses"]["tools"][-1]
        return (got["name"], got["description"]) == ("bare", "null"), got


@item(TOOL, "答えはすぐ返し、続きは response.completed の後に1回だけ頼む", "GPTLive.cpp handleBackendEvent, processToolResults")
def continuation():
    with live(talking=True) as (_, _dash, server):
        server.event("response.created", response={"id": "r1"})
        server.call("get_week", call_id="a")
        server.call("get_volume", call_id="b")
        wait(lambda: len(server.outputs()) == 2)
        time.sleep(.3)
        before = server.kinds()[1:]
        server.event("response.completed", response={"id": "r1"})
        wait(lambda: "response.create" in server.kinds())
        time.sleep(.3)
        item = server.of("response.item.create")[1]["item"]
        want = {"type": "function_call_output", "call_id": "b", "output": "Current speaker volume is 120 (0-255)."}
        return before == ["response.item.create"] * 2 and server.kinds().count("response.create") == 1 and item == want, server.messages[1:]


@item(TOOL, "同じ call_id の呼び出しは1回だけ行う", "GPTLive.cpp handleBackendEvent (toolCalls)")
def repeated():
    with live(talking=True) as (_, _dash, server):
        server.call("get_week")
        server.call("get_week")
        time.sleep(.7)
        return len(server.of("response.item.create")) == 1 and "session.close" not in server.kinds(), server.kinds()


@item(TOOL, "ツールのない応答では、続きを頼まない", "GPTLive.cpp processToolResults")
def no_tool():
    with live(talking=True) as (_, _dash, server):
        server.event("response.created", response={"id": "r1"})
        server.event("response.completed", response={"id": "r1"})
        time.sleep(.5)
        return server.kinds() == ["session.start"], server.kinds()


@item(TOOL, "引数がおかしいと、ツールを使わずに理由を返す", "GPTLive.cpp executeTool")
def refused():
    got, status = tools_result(
        ("x", {}), ("set_volume", "{"), ("set_volume", "[]"), ("set_volume", {}), ("set_volume", {"volume": "9"}),
        ("timer", {"time": 5, "action": "x"}), ("timer", {"time": 0, "action": "alarm"}), ("timer_change", {"time": 3}),
        ("get_volume", {}))
    want = ["Unknown function", "Invalid function arguments", "Invalid function arguments", "Missing required argument",
            "Incorrect argument type", "Invalid argument value", "Invalid timer duration", "No active timer"]
    return got[:-1] == [f'{{"error":"{w}"}}' for w in want] and "120" in got[-1], got


@item(TOOL, "表情のツールで顔が変わり、会話が終わっても残る", "FunctionCall.cpp set_avatar_expression")
def expression():
    with live(talking=True) as (d, dash, server):
        server.call("set_avatar_expression", {"expression": "sad"})
        wait(lambda: server.outputs())
        during = d.status().expression
        dash.press("listen")
        bubble(d, READY)
        got = server.outputs()["c1"], during, d.status().expression
        return got == ("Avatar expression set to sad.", "sad", "sad"), got


@item(TOOL, "response.failed で会話を終える", "GPTLive.cpp handleBackendEvent (response.failed)")
def failed():
    return closes_after(lambda s: s.event("response.failed", response={"id": "r1"}))


@item(TOOL, "delegation_id のない呼び出しで会話を終える", "GPTLive.cpp handleBackendEvent")
def no_delegation():
    return closes_after(lambda s: s.call("get_week", delegation=""))


@item(TOOL, "response_id のない呼び出しは、同じ依頼の直前の応答のものとみなす", "GPTLive.cpp handleBackendEvent (backendResponses)")
def no_response_id():
    with live(talking=True) as (_, _dash, server):
        server.event("response.created", response={"id": "r1"})
        server.call("get_week", response="")
        wait(lambda: server.outputs())
        server.event("response.completed", response={"id": "r1"})
        wait(lambda: "response.create" in server.kinds())
        return "session.close" not in server.kinds(), server.kinds()


# ---- 画面と首 ---------------------------------------------------------------
@item(SCREEN, "タイマーの残りを小さな画面に出し、時間が来ると消して鳴らす", "RealtimeAiMod.cpp alarmEventHandler, main.cpp alarm_tone")
def alarm():
    with live(talking=True, speed=2) as (d, dash, server):
        server.call("timer", {"time": 8, "action": "alarm"})
        wait(lambda: dash.panel)
        first = dash.panel
        dash.press("listen")
        bubble(d, READY)
        wait(lambda: dash.panel == "Alarm countdown: 0")
        wait(lambda: not dash.panel)
        start = time.perf_counter()
        d.get("/inline")
        took = time.perf_counter() - start
        return first in ("Alarm countdown: 8", "Alarm countdown: 7", "Alarm countdown: 6") and 5 < took < 6.5, (first, took)


@item(SCREEN, "タイマーを取り消すと、小さな画面が消える", "RealtimeAiMod.cpp alarmEventHandler (alarmTimerCanceled)")
def alarm_cancel():
    with live(talking=True, speed=1) as (_, dash, server):
        server.call("timer", {"time": 60, "action": "alarm"})
        wait(lambda: dash.panel)
        server.call("timer_change", {"time": 0}, "c2")
        wait(lambda: not dash.panel)
        return server.outputs()["c2"] == "タイマーをキャンセルしました。", server.outputs()


@item(SCREEN, "ほかのページへ行くと会話を終えて切り、戻るとつなぎ直す", "RealtimeAiMod.cpp pause, init, GPTLive.cpp suspendWebSocketLoopTask")
def pages():
    with live(talking=True) as (d, dash, server):
        dash.press("next_page")
        wait(lambda: "Firmware Version" in dash.panel)
        time.sleep(1)
        away = server.kinds()[-1], len(server.connections)
        dash.press("tab_ai")
        wait(lambda: "Service:" in dash.panel)
        service = dash.panel.split("\n")[1]
        dash.press("previous_page")
        bubble(d, READY)
        got = away, service, len(server.connections)
        return got == (("session.close", 1), "  OpenAI GPT-Live", 2), got


@item(SCREEN, "ほかのページから戻ると、小さな画面は消える", "StatusMonitorMod.cpp pause, SubWindow.cpp set_isDrawEnable")
def window_left():
    with live() as (d, dash, _server):
        first = dash.panel
        dash.press("next_page")
        wait(lambda: "Firmware Version" in dash.panel)
        dash.press("previous_page")
        bubble(d, "Connecting...")
        bubble(d, READY)
        got = first, dash.state["page"], dash.panel
        return got == ("", "talk", ""), got


@item(SCREEN, "QR を出している間は、タイマーの残りを出さない", "SubWindow.cpp updateDrawContentTxt")
def code_first():
    with live(talking=True, speed=1) as (_, dash, server):
        dash.press("qr")
        wait(lambda: "http://" in dash.panel)
        server.call("timer", {"time": 60, "action": "alarm"})
        wait(lambda: server.outputs())
        time.sleep(1)
        before = dash.panel
        dash.press("qr")
        wait(lambda: "Alarm countdown" in dash.panel)
        return "http://" in before, before


@item(SCREEN, "会話中に時間が来ても鳴らず、会話の後にも鳴らない", "main.cpp alarm_tone, RealtimeAiMod.cpp alarmEventHandler")
def alarm_in_talk():
    with live(talking=True, speed=1) as (d, dash, server):
        page = Page(d)
        server.send(type="session.output_audio.delta", delta=base64.b64encode(b"\0\x20" * 48000).decode())
        d.wait_until(lambda s: s.speaking, 2)
        server.call("timer", {"time": 1, "action": "alarm"})
        wait(lambda: dash.panel)
        wait(lambda: not dash.panel)
        dash.press("listen")
        d.wait_until(lambda s: s.speech_text != TALKING, 2)
        time.sleep(.7)
        start = time.perf_counter()
        d.get("/inline")
        took = time.perf_counter() - start
        return took < .5 and not page.effects, (took, page.effects)


@item(SCREEN, "アラームの音は、今の音量で鳴る", "FunctionCall.cpp set_volume (M5.Speaker.setVolume), main.cpp alarm_tone")
def alarm_volume():
    with live(talking=True, speed=5) as (d, dash, server):
        page = Page(d)
        server.call("set_volume", {"volume": 0})
        server.call("timer", {"time": 6, "action": "alarm"}, "c2")
        wait(lambda: len(server.outputs()) == 2)
        dash.press("listen")
        wait(lambda: page.effects)
        return page.effects[0]["volume"] == 0, page.effects


@item(SCREEN, "首は、中央を押すまで正面のままで、押すと動き始め、もう一度押すと戻る", "RealtimeAiMod.cpp display_touched, main.cpp servo")
def head():
    with live(idle_motion=True) as (d, dash, _server):
        time.sleep(.5)
        rest = swing(d, 1)
        dash.press("head")
        time.sleep(1)
        moving = swing(d, 2)
        dash.press("head")
        time.sleep(1.8)
        still = swing(d, 1)
        return rest < 1 < moving < 25 and still < 1, (rest, moving, still)


@item(SCREEN, "右の QR は使え、ウェイクワードの操作はない", "RealtimeAiMod.cpp btnC_pressed, platformio.ini (-UENABLE_WAKEWORD)")
def areas():
    with live() as (d, dash, _server):
        dash.press("wakeword")
        time.sleep(.2)
        start = time.perf_counter()
        d.get("/inline")  # 操作を受けたなら、音の間は待たされる
        took = time.perf_counter() - start
        dash.press("qr")
        wait(lambda: "http://" in dash.panel)
        dash.press("qr")
        wait(lambda: not dash.panel)
        return took < .4, took


@item(HTTP, "Gemini を選んだ本体でも、役割と記憶の入口は使える", "Robot.cpp:193-195 initRtLLM, GeminiLive.cpp:346-375 load_role")
def gemini_role():
    with live() as (d, _, _server):
        send_config(d, config(type=3))
        d.post("/config/restart", "text/plain", "")
        time.sleep(.5)
        saved = parts(d.post("/role_set", "text/plain", "猫"))[0]
        got = saved, parts(d.get("/role_get"))[::2], parts(d.get("/memory_get"))[0], d.status().speech_text
        return got == (200, (200, "猫"), 200, "Connecting..."), got


@item(SESSION, "声の知らせに delta がなければ、会話を終える。空の文字なら続ける", "GPTLive.cpp:116, 355-372 enqueueAudioDelta")
def no_delta():
    with live(talking=True) as (d, _, server):
        server.send(type="session.output_audio.delta", delta="")
        time.sleep(.5)
        before = len(server.of("session.close"))
        server.send(type="session.output_audio.delta")
        wait(lambda: server.of("session.close"), 1)  # 60秒話さなくても終わるので、その前に
        return before == 0, before


@item(SESSION, "MCP サーバーが結果を送らずに切っても気づかず、30秒待ってから起動を続ける", "MCPClient.cpp:149-161, GPTLive.cpp:478 initTools")
def mcp_closes():
    class Closes(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_error(404)

        def log_message(self, *args):
            pass

    mcp = ThreadingHTTPServer(("127.0.0.1", 0), Closes)
    threading.Thread(target=mcp.serve_forever, daemon=True).start()
    with live(speed=10) as (d, _, _server):
        send_config(d, config(mcpServers=[{"name": "m", "disabled": False, "url": "127.0.0.1", "port": mcp.server_port}]))
        d.post("/config/restart", "text/plain", "")
        time.sleep(.3)
        start = time.perf_counter()
        code = parts(d.get("/inline"))[0]
        took = (time.perf_counter() - start + .3) * 10
        mcp.shutdown()
        return code == 200 and 32 < took < 42, (code, took)


if __name__ == "__main__":
    main(ITEMS)
