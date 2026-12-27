"""AI_StackChan_Ex (3e52c1b) の公式の既定ビルド (env:m5stack-cores3-realtime) との照合、その2。

7回目の判定に使った項目。別の担当が、実装を見ずに公式コードだけから書いた。
"""

import base64
import datetime
import io
import json
import re
import struct
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from ex_check import HTML, PLAIN, McpServer, bubble, config, main, parts, send_config, swing
from ex_live_check import BUILT_IN, READY, TALKING, Live, live, tools_result, wait

HTTP = "HTTP API (AI_StackChan_Ex 既定ビルド)"
CONFIG = "設定 (AI_StackChan_Ex 既定ビルド)"
CONNECT = "会話の接続と状態 (AI_StackChan_Ex 既定ビルド)"
START = "会話を始める要求 (AI_StackChan_Ex 既定ビルド)"
SOUND = "マイクと声 (AI_StackChan_Ex 既定ビルド)"
TOOL = "会話中のツール (AI_StackChan_Ex 既定ビルド)"
MCP = "MCP サーバー (AI_StackChan_Ex 既定ビルド)"
TIMER = "タイマー (AI_StackChan_Ex 既定ビルド)"
SCREEN = "画面とページ (AI_StackChan_Ex 既定ビルド)"
HEAD = "首 (AI_StackChan_Ex 既定ビルド)"
LEVEL = "音量と明るさ (AI_StackChan_Ex 既定ビルド)"
MEMORY = "役割と長期記憶 (AI_StackChan_Ex 既定ビルド)"
STARTING, STOPPING = "Starting...", "Stopping..."
RATE = 24000
JST = datetime.timezone(datetime.timedelta(hours=9))
ITEMS = []


def item(area, name, source):
    def add(fn):
        ITEMS.append((area, name, source, fn))
        return fn
    return add


# ---- 道具 -------------------------------------------------------------------
class Watched(Live):
    """終わった接続の数も数える。"""

    ended = 0

    def talk(self, ws):
        try:
            super().talk(ws)
        finally:
            self.ended += 1


class Ear:
    """ブラウザのつもりで、本体の声を集める。"""

    def __init__(self, d):
        self.sounds, self.stops = [], 0
        self.ws = connect(d.dashboard_url.replace("http", "ws") + "/ws", max_size=None)
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        try:
            for text in self.ws:
                message = json.loads(text)
                if message["type"] == "audio_pcm":
                    self.sounds.append(message)
                elif message["type"] == "stop_audio":
                    self.stops += 1
        except ConnectionClosed:
            pass

    @property
    def pcm(self):
        return b"".join(base64.b64decode(m["pcm"]) for m in self.sounds)


@contextmanager
def ear(d):
    e = Ear(d)
    try:
        yield e
    finally:
        e.ws.close()


def pcm16(values):
    return struct.pack(f"<{len(values)}h", *values)


def tone(seconds, top=8000):
    """0 を含まない波。"""
    return pcm16([(top if i // 30 % 2 else -top) + i % 97 for i in range(int(seconds * RATE))])


def voice(server, pcm):
    """1回に受けられるのは 100 KB までなので、1秒ずつ送る。"""
    for i in range(0, len(pcm), 48000):
        server.send(type="session.output_audio.delta", delta=base64.b64encode(pcm[i:i + 48000]).decode())


def mic(dash, pcm):
    dash.ws.send(json.dumps({"type": "mic_pcm", "pcm": base64.b64encode(pcm).decode()}))


def ask(server, name, arguments, call_id, timeout=5.0):
    """ツールを1つ頼み、その答えを返す。"""
    server.call(name, arguments, call_id)
    wait(lambda: call_id in server.outputs(), timeout)
    return server.outputs()[call_id]


def error(output):
    return json.loads(output).get("error")


def reboot(d, server):
    """再起動して、新しくつながるまで待つ。"""
    before = len(server.connections)
    d.post("/config/restart", "text/plain", "")
    wait(lambda: len(server.connections) > before, 8)
    bubble(d, READY)


def listen(d, dash):
    dash.press("listen")
    bubble(d, TALKING)


def count(server, kind):
    return len(server.of(kind))


def instructions(start):
    session = start["session"]
    return session["instructions"], session["delegation"]["responses"]["instructions"]


def weather(**schema):
    return {"name": "weather", "description": "天気を調べる", "inputSchema": schema, "outputSchema": {"type": "object"},
            "_meta": {"x": 1}, "title": "天気"}


PLACE = {"type": "object", "properties": {"place": {"type": "string"}}, "required": ["place"]}


@contextmanager
def with_mcp(mcp, speed=5, talking=True, **changes):
    """MCP サーバーを設定して再起動した後から。"""
    with live(speed=speed) as (d, dash, server):
        send_config(d, config(mcpServers=[mcp.entry(**changes)]))
        reboot(d, server)
        if talking:
            listen(d, dash)
        yield d, dash, server


# ---- HTTP API ---------------------------------------------------------------
@item(HTTP, "/speech は 503 で断り、声を出さない", "WebAPI.cpp handle_speech")
def speech_refused():
    with live() as (d, dash, server):
        got = parts(d.get("/speech?say=こんにちは"))
        return got == (503, PLAIN, "Speech API is disabled in the full-duplex experiment") and not d.said, (got, d.said)


@item(HTTP, "/chat は中身のない HTML をすぐに返し、会話のサーバーには何も送らない", "WebAPI.cpp handle_chat, GPTLive.h chat")
def chat_nothing():
    with live(talking=True) as (d, dash, server):
        code, kind, body = parts(d.get("/chat?text=元気？"))
        time.sleep(.5)
        return (code, kind) == (200, HTML) and body.rstrip().endswith("<body></body>") and server.kinds() == ["session.start"], (body, server.kinds())


@item(HTTP, "会話中に /face で変えた表情は、そのまま残る", "WebAPI.cpp handle_face, GPTLive.cpp webSocketProcess")
def face_in_talk():
    with live(talking=True, speed=5) as (d, dash, server):
        got = parts(d.get("/face?expression=5"))
        time.sleep(1)
        s = d.status()
        return got == (200, PLAIN, "OK") and (s.expression, s.speech_text) == ("angry", TALKING), (got, s)


# ---- 設定 -------------------------------------------------------------------
@item(CONFIG, "/config の OpenAI の表示名は OpenAI GPT-Live", "WebAPI.cpp handle_config_get")
def label():
    with live() as (d, dash, server):
        got = json.loads(parts(d.get("/config"))[2])["ui"]
        return got == {"openaiServiceLabel": "OpenAI GPT-Live"}, got


@item(CONFIG, "保存した AI サービスの鍵で、再起動の後の会話のサーバーにつなぐ", "GPTLive.cpp GPTLive (setAuthorization), Robot.cpp initRtLLM")
def saved_key():
    with live() as (d, dash, server):
        send_config(d, config())
        reboot(d, server)
        got = server.connections[-1][1]
        return got == "Bearer sk-a", got


@item(CONFIG, "長期記憶を有効にする設定は、再起動するまで効かない", "WebAPI.cpp handle_config_post, LLMBase.h enableMemory")
def later():
    with live(speed=5) as (d, dash, server):
        saved = send_config(d, config(enableMemory=True))
        shown = json.loads(parts(d.get("/config"))[2])["ex"]["llm"]["enableMemory"]
        listen(d, dash)
        got = ask(server, "update_memory", {"memory": "猫が好き"}, "c1")
        return saved[0] == 200 and shown is True and got == "Memory is disabled.", (saved, shown, got)


@item(CONFIG, "会話中に再起動すると、つなぎ直して、触るまで会話を始めない", "WebAPI.cpp handle_config_restart, GPTLive.cpp onTransportConnected")
def restart_in_talk():
    with live(talking=True) as (d, dash, server):
        reboot(d, server)
        time.sleep(1)
        got = d.status().speech_text, count(server, "session.start")
        return got == (READY, 1), got


# ---- 会話の接続と状態 -------------------------------------------------------
@item(CONNECT, "画面の上を触ると Starting... になり、始まった知らせで Listening... になる", "GPTLive.cpp processSessionLifecycle, handleSessionEvent")
def starting():
    server = Live(starts=False)
    with live(server, speed=2) as (d, dash, _):
        dash.press("listen")
        bubble(d, STARTING)
        time.sleep(.7)
        before = d.status().speech_text, len(server.audio)
        server.send(type="session.started", session={"id": "s1"})
        bubble(d, TALKING)
        return before == (STARTING, 0), before


@item(CONNECT, "始まった知らせが15秒来なければ、終える要求を送る", "GPTLive.cpp processSessionLifecycle (SESSION_START_TIMEOUT_MS)")
def start_timeout():
    server = Live(starts=False)
    with live(server, speed=5) as (d, dash, _):
        dash.press("listen")
        wait(lambda: "session.start" in server.kinds())
        start = time.perf_counter()
        wait(lambda: "session.close" in server.kinds(), 6)
        took = (time.perf_counter() - start) * 5
        return 13 < took < 20, took


@item(CONNECT, "会話中に触ると終える要求を送り、答えが来るまで Stopping... のまま待つ", "GPTLive.cpp stopRealtimeRecord, closeSession")
def stopping():
    server = Live(closes=False)
    with live(server, talking=True, speed=2) as (d, dash, _):
        dash.press("listen")
        wait(lambda: "session.close" in server.kinds())
        bubble(d, STOPPING)
        time.sleep(1.5)
        got = d.status().speech_text, server.of("session.close"), len(server.connections)
        return got == (STOPPING, [{"type": "session.close"}], 1), got


@item(CONNECT, "会話を終えると自動でつなぎ直し、もう一度触ると次の会話が始まる", "GPTLive.cpp handleSessionEvent (session.closed), setReconnectInterval")
def again():
    with live(talking=True) as (d, dash, server):
        dash.press("listen")
        wait(lambda: len(server.connections) == 2)
        bubble(d, READY)
        between = server.kinds()
        listen(d, dash)
        got = between, server.kinds()
        return got == (["session.start", "session.close"], ["session.start", "session.close", "session.start"]), got


@item(CONNECT, "60秒のあいだ会話の文字が届かなければ、会話を終える", "GPTLive.cpp processSessionLifecycle (SESSION_IDLE_TIMEOUT_MS)")
def idle():
    with live(talking=True, speed=10) as (d, dash, server):
        start = time.perf_counter()
        wait(lambda: "session.close" in server.kinds(), 9)
        took = (time.perf_counter() - start) * 10
        return 53 < took < 75, took


@item(CONNECT, "利用者の文字起こしが届くたびに、60秒を数え直す", "GPTLive.cpp onWebSocketEvent (session.input_transcript.delta)")
def idle_extended():
    with live(talking=True) as (d, dash, server):
        for _ in range(5):  # 合わせて 90 秒
            time.sleep(.9)
            server.send(type="session.input_transcript.delta", delta="ねえ")
        kept = "session.close" not in server.kinds()
        wait(lambda: "session.close" in server.kinds(), 5)
        return kept, server.kinds()


@item(CONNECT, "会話のサーバーがエラーを知らせると、会話を終えてつなぎ直す", "GPTLive.cpp handleSessionEvent (error), closeSession")
def server_error():
    with live(talking=True) as (d, dash, server):
        server.send(type="error", error={"code": "bad", "message": "だめ"})
        wait(lambda: "session.close" in server.kinds())
        wait(lambda: len(server.connections) == 2)
        bubble(d, READY)
        return server.kinds() == ["session.start", "session.close"], server.kinds()


@item(CONNECT, "会話中に接続が切れると、つなぎ直すが、会話は自動で再開しない", "GPTLive.cpp onTransportDisconnected, onTransportConnected")
def dropped():
    with live(talking=True) as (d, dash, server):
        server.ws.close()
        wait(lambda: len(server.connections) == 2)
        bubble(d, READY)
        time.sleep(1)
        got = d.status().speech_text, server.kinds()
        return got == (READY, ["session.start"]), got


# ---- 会話を始める要求 -------------------------------------------------------
@item(START, "モデル、声、音の形式と、保存しない指定", "GPTLive.cpp session_start, sendSessionStart")
def start_session():
    with live(talking=True) as (d, dash, server):
        s = server.of("session.start")[0]["session"]
        got = s["model"], s["audio"], s["store"]
        want = ("gpt-live-1", {"format": {"type": "audio/pcm", "rate": 24000}, "output": {"voice": "marin"}}, False)
        return got == want, got


@item(START, "調べものとツールを任せる相手の指定", "GPTLive.cpp session_start, sendSessionStart")
def start_backend():
    with live(talking=True) as (d, dash, server):
        delegation = server.of("session.start")[0]["session"]["delegation"]
        r = delegation["responses"]
        got = delegation["type"], r["model"], r["tool_choice"], r["parallel_tool_calls"], r["tools"][0]
        return got == ("responses", "gpt-5.6-luna", "auto", False, {"type": "web_search"}), got


@item(START, "本体のツールは決まった11個で、ウェイクワードのツールはない", "GPTLive.cpp initTools, FunctionCall.cpp json_Functions")
def start_tools():
    with live(talking=True) as (d, dash, server):
        tools = server.of("session.start")[0]["session"]["delegation"]["responses"]["tools"][1:]
        got = [t["name"] for t in tools]
        return got == BUILT_IN and all(t["type"] == "function" and t["strict"] is False for t in tools), tools


def one(name, **kind):
    return {"type": "object", "properties": {name: kind}, "required": [name]}


NOTHING = {"type": "object", "properties": {}}
PARAMETERS = {
    "update_memory": one("memory", type="string"),
    "set_avatar_expression": one("expression", type="string", enum=["neutral", "happy", "angry", "sad", "doubt", "sleepy"]),
    "timer": {"type": "object", "properties": {"time": {"type": "integer"}, "action": {"type": "string", "enum": ["alarm", "shutdown"]}},
              "required": ["time", "action"]},
    "timer_change": one("time", type="integer"),
    "get_date": NOTHING, "get_time": NOTHING, "get_week": NOTHING, "get_volume": NOTHING, "get_brightness": NOTHING,
    "set_volume": one("volume", type="integer"), "set_brightness": one("brightness", type="integer")}


def bare(value):
    """説明文を除いた形。"""
    if isinstance(value, dict):
        return {k: bare(v) for k, v in value.items() if k != "description"}
    return value


@item(START, "本体のツールの引数の名前、型、選べる値、必須の指定", "FunctionCall.cpp json_Functions")
def start_parameters():
    with live(talking=True) as (d, dash, server):
        tools = server.of("session.start")[0]["session"]["delegation"]["responses"]["tools"][1:]
        got = {t["name"]: bare(t["parameters"]) for t in tools}
        return got == PARAMETERS, {k: v for k, v in got.items() if v != PARAMETERS.get(k)}


# ---- 役割と長期記憶 ---------------------------------------------------------
@item(MEMORY, "/role_set の役割は、再起動しなくても次の会話から使う", "GPTLive.cpp processSessionLifecycle (load_role), sendSessionStart")
def role_next():
    with live() as (d, dash, server):
        d.post("/role_set", "text/plain", "あなたは猫です。")
        listen(d, dash)
        got = instructions(server.of("session.start")[0])
        return all(text.startswith("あなたは猫です。 ") for text in got), got


@item(MEMORY, "役割は、電源を入れ直した後の会話でも使う", "LLMBase.cpp save_system_prompt_to_spiffs, load_system_prompt_from_spiffs")
def role_kept():
    with TemporaryDirectory() as folder:
        file = Path(folder) / "memory.json"
        with live(memory_file=file) as (d, dash, server):
            d.post("/role_set", "text/plain", "あなたは犬です。")
        with live(talking=True, memory_file=file) as (d, dash, server):
            got = instructions(server.of("session.start")[0])
        return all(text.startswith("あなたは犬です。 ") for text in got), got


@item(MEMORY, "長期記憶が有効なら、update_memory の内容が /memory_get に出る", "FunctionCall.cpp fn_update_memory, LLMBase.cpp save_userInfo")
def memory_saved():
    with live(speed=5) as (d, dash, server):
        send_config(d, config(enableMemory=True))
        reboot(d, server)
        listen(d, dash)
        got = ask(server, "update_memory", {"memory": "猫が好き"}, "c1"), parts(d.get("/memory_get"))[2]
        return got == ("Memory update successful.", "User Info: 猫が好き"), got


@item(MEMORY, "覚えた長期記憶は、次の会話を始める要求に入る", "GPTLive.cpp load_role, sendSessionStart")
def memory_next():
    with live(speed=10) as (d, dash, server):
        send_config(d, config(enableMemory=True))
        reboot(d, server)
        listen(d, dash)
        ask(server, "update_memory", {"memory": "名前は太郎"}, "c1")
        dash.press("listen")
        wait(lambda: len(server.connections) == 3)
        bubble(d, READY)
        listen(d, dash)
        first, second = (instructions(s) for s in server.of("session.start"))
        ok = not any("太郎" in text for text in first) and all("User Info: 名前は太郎" in text for text in second)
        return ok, (first, second)


# ---- マイクと声 -------------------------------------------------------------
@item(SOUND, "会話中は、静かでも20ミリ秒ずつの音を続けて送る", "CoreS3FullDuplexAudio.cpp receiveLoop, GPTLive.cpp webSocketProcess")
def mic_flow():
    with live(talking=True, speed=1) as (d, dash, server):
        time.sleep(.5)
        before, start = len(server.audio), time.perf_counter()
        time.sleep(3)
        rate = (len(server.audio) - before) / (time.perf_counter() - start)
        return {len(a) for a in server.audio} == {960} and 42 < rate < 58, (rate, {len(a) for a in server.audio})


@item(SOUND, "マイクの音を、大きさを変えずに順に送る", "CoreS3FullDuplexAudio.cpp receiveLoop, GPTLive.cpp buildInputAudioJson")
def mic_same():
    with live(talking=True, speed=1) as (d, dash, server):
        time.sleep(.3)
        sent = [3000 + 100 * i for i in range(40)]
        start = time.perf_counter()
        for i, value in enumerate(sent):
            mic(dash, pcm16([value] * 480))
            time.sleep(max(0.0, start + .02 * (i + 1) - time.perf_counter()))
        time.sleep(.8)
        samples = struct.unpack(f"<{sum(map(len, server.audio)) // 2}h", b"".join(server.audio))
        got = [v for v, last in zip(samples, (0, *samples)) if v and v != last]
        return len(got) >= 32 and set(got) <= set(sent) and got == sorted(got), got


@item(SOUND, "会話の前と後は、マイクの音を送らない", "GPTLive.cpp webSocketProcess, CoreS3FullDuplexAudio.cpp setCapture")
def mic_only_in_talk():
    with live(speed=1) as (d, dash, server):
        for _ in range(20):
            mic(dash, pcm16([9000] * 480))
            time.sleep(.02)
        before = len(server.audio)
        listen(d, dash)
        time.sleep(.8)
        during = len(server.audio)
        dash.press("listen")
        wait(lambda: "session.close" in server.kinds())
        time.sleep(.3)
        after = len(server.audio)
        time.sleep(1)
        return before == 0 and during > 10 and len(server.audio) == after, (before, during, after, len(server.audio))


@item(SOUND, "声を出している間も、マイクの音を送り続け、Listening... のまま", "GPTLive.cpp webSocketProcess (continues during output)")
def full_duplex():
    with live(talking=True, speed=1) as (d, dash, server):
        voice(server, tone(3))
        d.wait_until(lambda s: s.speaking, 3)
        before = len(server.audio)
        time.sleep(1)
        s, sent = d.status(), len(server.audio) - before
        return s.speaking and s.speech_text == TALKING and sent > 35, (s, sent)


@item(SOUND, "届いた声を、分かれて届いても順につなげて鳴らす", "GPTLive.cpp enqueueAudioDelta, CoreS3FullDuplexAudio.cpp enqueue")
def voice_plays():
    with live(talking=True, speed=2) as (d, dash, server), ear(d) as e:
        pcm = pcm16([1000 + i % 7000 for i in range(RATE)])
        for i in range(0, len(pcm), 9600):
            voice(server, pcm[i:i + 9600])
        wait(lambda: pcm in e.pcm, 4)
        rates = {m["sample_rate"] for m in e.sounds}
        return rates == {RATE}, (rates, len(e.pcm))


@item(SOUND, "声の長さだけ話している状態になり、終われば戻る", "GPTLive.cpp webSocketProcess (speaking), CoreS3FullDuplexAudio.cpp transmitLoop")
def speaking():
    with live(talking=True, speed=1) as (d, dash, server):
        before = d.status().speaking
        voice(server, tone(2))
        d.wait_until(lambda s: s.speaking, 3)
        start = time.perf_counter()
        d.wait_until(lambda s: not s.speaking, 5)
        took = time.perf_counter() - start
        return not before and 1.4 < took < 2.7, (before, took)


@item(SOUND, "話している途中で触ると、すぐに声を止めて会話を終える", "GPTLive.cpp closeSession, stopSessionAudio")
def cut():
    with live(talking=True, speed=1) as (d, dash, server), ear(d) as e:
        voice(server, tone(4))
        d.wait_until(lambda s: s.speaking, 3)
        stops = e.stops
        dash.press("listen")
        wait(lambda: "session.close" in server.kinds(), 1.5)
        d.wait_until(lambda s: not s.speaking, 1)
        wait(lambda: e.stops > stops, 1)
        return True, server.kinds()


# ---- 会話中のツール ---------------------------------------------------------
@item(TOOL, "ツールの答えを返し、応答が終わってから、続きを1回だけ頼む", "GPTLive.cpp processToolResults, handleBackendEvent")
def tool_flow():
    with live(talking=True, speed=5) as (d, dash, server):
        ask(server, "get_volume", {}, "c1")
        time.sleep(.5)
        early = count(server, "response.create")
        server.event("response.completed", response={"id": "r1"})
        wait(lambda: "response.create" in server.kinds())
        time.sleep(.5)
        got = early, server.of("response.create"), server.kinds()
        return got == (0, [{"type": "response.create"}], ["session.start", "response.item.create", "response.create"]), got


@item(TOOL, "ツールを使わない応答が終わっても、続きを頼まない", "GPTLive.cpp processToolResults")
def no_tool():
    with live(talking=True, speed=5) as (d, dash, server):
        server.event("response.created", response={"id": "r1"})
        server.event("response.output_item.done", response_id="r1", item={"type": "message", "content": []})
        server.event("response.completed", response={"id": "r1"})
        time.sleep(.7)
        first = count(server, "response.create")
        server.call("get_volume", {}, "c2", "r2")
        server.event("response.completed", response={"id": "r2"})
        wait(lambda: "response.create" in server.kinds())  # ツールを使えば頼む
        return first == 0, (first, server.kinds())


@item(TOOL, "任せた相手の応答が失敗すると、続きを頼まずに会話を終える", "GPTLive.cpp handleBackendEvent (response.failed)")
def backend_failed():
    with live(talking=True) as (d, dash, server):
        server.event("response.created", response={"id": "r1"})
        server.event("response.failed", response={"id": "r1"})
        wait(lambda: "session.close" in server.kinds(), 1.5)
        bubble(d, READY)
        return server.kinds() == ["session.start", "session.close"], server.kinds()


@item(TOOL, "必須の引数がなければ、実行せずに断る", "GPTLive.cpp executeTool (required)")
def missing():
    got, _ = tools_result(("set_volume", {}), ("get_volume", {}))
    return error(got[0]) == "Missing required argument" and got[1] == "Current speaker volume is 120 (0-255).", got


@item(TOOL, "型の違う引数は、実行せずに断る", "GPTLive.cpp executeTool (Incorrect argument type)")
def wrong_type():
    got, _ = tools_result(("set_volume", {"volume": "200"}), ("get_volume", {}))
    return error(got[0]) == "Incorrect argument type" and got[1] == "Current speaker volume is 120 (0-255).", got


@item(TOOL, "表情のツールで顔が変わる", "FunctionCall.cpp set_avatar_expression")
def expression():
    got, s = tools_result(("set_avatar_expression", {"expression": "sad"}))
    return got == ["Avatar expression set to sad."] and s.expression == "sad", (got, s.expression)


@item(TOOL, "選べない表情は断り、顔は変わらない", "GPTLive.cpp executeTool (enum)")
def bad_expression():
    got, s = tools_result(("set_avatar_expression", {"expression": "happy"}), ("set_avatar_expression", {"expression": "surprised"}))
    return error(got[1]) == "Invalid argument value" and s.expression == "happy", (got, s.expression)


@item(TOOL, "日付、時刻、曜日は日本時間で、決まった書き方で返す", "FunctionCall.cpp get_date, get_time, get_week, main.cpp GMT_OFFSET")
def clock():
    def want(t):
        return [f"{t.year}年{t.month}月{t.day}日", f"{t.hour}時{t.minute}分", "月火水木金土日"[t.weekday()] + "曜日"]
    before = datetime.datetime.now(JST)
    got, _ = tools_result(("get_date", {}), ("get_time", {}), ("get_week", {}), speed=2)
    after = datetime.datetime.now(JST)
    return all(g in pair for g, pair in zip(got, zip(want(before), want(after)))), (got, want(after))


@item(TOOL, "引数が4095バイトを超えると、大きすぎると断る", "GPTLive.cpp handleBackendEvent (ToolJob arguments[4096])")
def long_arguments():
    got, _ = tools_result(("update_memory", {"memory": "あ" * 1300}), ("update_memory", {"memory": "あ" * 1400}))
    return got[0] == "Memory is disabled." and error(got[1]) == "Function request exceeds size limit", got


# ---- MCP サーバー -----------------------------------------------------------
@item(MCP, "MCP サーバーのツールを、本体のツールの後ろに、形を直して並べる", "GPTLive.cpp initTools, MCPClient.cpp MCPClient")
def mcp_listed():
    with with_mcp(McpServer([weather(**PLACE)])) as (d, dash, server):
        tools = server.of("session.start")[0]["session"]["delegation"]["responses"]["tools"][1:]
        want = {"type": "function", "name": "weather", "description": "天気を調べる", "parameters": PLACE, "strict": False}
        return [t["name"] for t in tools] == [*BUILT_IN, "weather"] and tools[-1] == want, tools[-1]


@item(MCP, "MCP のツールを呼び、サーバーの応答の JSON をそのまま返す", "FunctionCall.cpp exec_calledFunc, MCPClient.cpp mcp_call_tool")
def mcp_called():
    mcp = McpServer([weather(**PLACE)])
    with with_mcp(mcp) as (d, dash, server):
        got = json.loads(ask(server, "weather", {"place": "函館"}, "c1"))
        calls = [m["params"] for _, m in mcp.messages if m["method"] == "tools/call"]
        ok = got["result"]["content"][0]["text"] == "25度" and got.get("jsonrpc") == "2.0"
        return ok and calls == [{"name": "weather", "arguments": {"place": "函館"}}], (got, calls)


@item(MCP, "無効にした MCP サーバーにはつながず、ツールも渡さない", "MCPClient.cpp initMcpClientList, GPTLive.cpp initTools")
def mcp_disabled():
    mcp = McpServer([weather(**PLACE)])
    with with_mcp(mcp, disabled=True) as (d, dash, server):
        tools = server.of("session.start")[0]["session"]["delegation"]["responses"]["tools"][1:]
        got = mcp.connections, [t["name"] for t in tools]
        return got == (0, BUILT_IN), got


@item(MCP, "つながらない MCP サーバーがあっても、会話と本体のツールは使える", "MCPClient.cpp MCPClient, GPTLive.cpp initTools")
def mcp_down():
    mcp = McpServer([weather(**PLACE)])
    entry_port = mcp.server.server_port
    mcp.server.shutdown()
    mcp.server.server_close()
    with live(speed=5) as (d, dash, server):
        send_config(d, config(mcpServers=[{"name": "m", "disabled": False, "url": "127.0.0.1", "port": entry_port}]))
        reboot(d, server)
        listen(d, dash)
        got = ask(server, "get_volume", {}, "c1")
        return got == "Current speaker volume is 120 (0-255).", got


@item(MCP, "MCP サーバーが30秒答えなければ、時間切れのエラーを返す", "MCPClient.cpp mcp_call_tool (requestTimeoutMs), GPTLive.cpp initTools")
def mcp_timeout():
    mcp = McpServer([weather(**PLACE)])
    usual = mcp.server.RequestHandlerClass

    class Quiet(usual):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if json.loads(body)["method"] == "tools/call":  # 受け取るだけで答えない
                mcp.messages.append((self.path, json.loads(body)))
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            kept, self.rfile = self.rfile, io.BytesIO(body)
            super().do_POST()
            self.rfile = kept

    mcp.server.RequestHandlerClass = Quiet
    with with_mcp(mcp, speed=20) as (d, dash, server):
        start = time.perf_counter()
        got = error(ask(server, "weather", {"place": "函館"}, "c1", 5))
        took = (time.perf_counter() - start) * 20
        return got.startswith("MCP request timed out") and 26 < took < 48, (got, took)


# ---- タイマー ---------------------------------------------------------------
COUNTDOWN = re.compile(r"Alarm countdown: (\d+)")


def left(dash):
    found = COUNTDOWN.search(dash.panel)
    return int(found[1]) if found else None


@item(TIMER, "アラームを頼むと、残りの秒数が画面に出て減っていく", "FunctionCall.cpp timer, RealtimeAiMod.cpp alarmEventHandler")
def alarm():
    with live(talking=True, speed=5) as (d, dash, server):
        said = ask(server, "timer", {"time": 100, "action": "alarm"}, "c1")
        wait(lambda: left(dash) is not None)
        first = left(dash)
        time.sleep(2)
        second = left(dash)
        return said == "アラーム設定成功。" and 90 <= first <= 100 and 5 <= first - second <= 16, (said, first, second)


@item(TIMER, "時間になると残りの秒数が消え、会話は続く", "RealtimeAiMod.cpp alarmEventHandler, main.cpp alarm_tone")
def alarm_ends():
    with live(talking=True, speed=5) as (d, dash, server):
        ask(server, "timer", {"time": 10, "action": "alarm"}, "c1")
        wait(lambda: left(dash) is not None)
        start = time.perf_counter()
        wait(lambda: dash.panel == "", 5)
        took = (time.perf_counter() - start) * 5
        time.sleep(.3)
        got = took, d.status().speech_text, server.kinds()
        return 7 < took < 14 and got[1:] == (TALKING, ["session.start", "response.item.create"]), got


@item(TIMER, "タイマーを変えると、残りの秒数も変わる", "FunctionCall.cpp timer_change")
def alarm_changed():
    with live(talking=True, speed=5) as (d, dash, server):
        ask(server, "timer", {"time": 30, "action": "alarm"}, "c1")
        wait(lambda: left(dash) is not None)
        said = ask(server, "timer_change", {"time": 300}, "c2")
        time.sleep(.5)
        got = said, left(dash)
        return said == "タイマーの設定時間を300秒に変更しました。" and got[1] is not None and 285 <= got[1] <= 300, got


@item(TIMER, "タイマーを0秒に変えると取り消し、もう一度変えようとすると断る", "FunctionCall.cpp timer_change, GPTLive.cpp executeTool")
def alarm_cancelled():
    with live(talking=True, speed=5) as (d, dash, server):
        ask(server, "timer", {"time": 100, "action": "alarm"}, "c1")
        wait(lambda: left(dash) is not None)
        said = ask(server, "timer_change", {"time": 0}, "c2")
        wait(lambda: dash.panel == "", 2)
        after = error(ask(server, "timer_change", {"time": 10}, "c3"))
        return (said, after) == ("タイマーをキャンセルしました。", "No active timer"), (said, after)


@item(TIMER, "会話を終えても、タイマーは続く", "GPTLive.cpp closeSession, RealtimeAiMod.cpp alarmEventHandler")
def alarm_after_talk():
    with live(talking=True, speed=5) as (d, dash, server):
        ask(server, "timer", {"time": 200, "action": "alarm"}, "c1")
        dash.press("listen")
        wait(lambda: len(server.connections) == 2)
        bubble(d, READY)
        first = left(dash)
        time.sleep(1.5)
        second = left(dash)
        return first is not None and second is not None and 3 <= first - second <= 13, (first, second)


@item(TIMER, "電源を切るタイマーは、時間になると接続が切れ、もうつながない", "FunctionCall.cpp timer, powerOffTimerCallback")
def power_off():
    server = Watched()
    with live(server, talking=True, speed=5) as (d, dash, _):
        said = ask(server, "timer", {"time": 10, "action": "shutdown"}, "c1")
        time.sleep(1)
        alive = server.ended
        wait(lambda: server.ended == 1, 4)
        time.sleep(2.5)
        got = said, alive, len(server.connections)
        return got == ("10秒後にパワーオフします。", 0, 1), got


# ---- 画面とページ -----------------------------------------------------------
def turn(dash, way, page):
    dash.press(way)
    wait(lambda: dash.state["page"] == page, 4)
    time.sleep(1)  # 切り替えの間は次の操作を受けない


@item(SCREEN, "画面の右を触ると本体の URL の QR コードが出て、もう一度触ると消える", "RealtimeAiMod.cpp btnC_pressed")
def qr():
    with live(speed=5) as (d, dash, server):
        dash.press("qr")
        wait(lambda: "http://" in dash.panel)
        time.sleep(.5)
        dash.press("qr")
        wait(lambda: dash.panel == "")
        return True, dash.panel


@item(SCREEN, "ページは会話、状態、音量の順で、右へはじくと逆に進む", "ModManager.cpp change_mod, main.cpp init_mod, loop")
def pages():
    with live(speed=10) as (d, dash, server):
        first = dash.state["page"]
        for way, page in (("next_page", "status"), ("next_page", "volume"), ("next_page", "talk"), ("previous_page", "volume")):
            turn(dash, way, page)
        return first == "talk", first


@item(SCREEN, "状態のページに版の番号、AI Service のタブに使う AI と記憶と MCP サーバーが出る", "StatusMonitorMod.cpp buildSystemStatus, buildAiServiceStatus")
def status_page():
    with live(speed=10) as (d, dash, server):
        turn(dash, "next_page", "status")
        system = dash.panel
        dash.press("tab_ai")
        wait(lambda: "GPT-Live" in dash.panel, 3)
        ai = dash.panel
        ok = re.search(r"Firmware Version:\s*0\.26\.1", system) is not None and all(x in ai for x in ("OpenAI GPT-Live", "Memory: Disabled", "MCP Servers:", "(none)"))
        return ok, (system, ai)


@item(SCREEN, "会話中にページをめくると会話を終え、ほかのページではつながない", "RealtimeAiMod.cpp pause, GPTLive.cpp suspendWebSocketLoopTask")
def page_ends_talk():
    server = Watched()
    with live(server, talking=True, speed=5) as (d, dash, _):
        turn(dash, "next_page", "status")
        time.sleep(2)
        got = server.kinds(), server.ended, len(server.connections)
        return got == (["session.start", "session.close"], 1, 1), got


@item(SCREEN, "会話のページに戻るとつなぎ直し、触ると会話できる", "RealtimeAiMod.cpp init, GPTLive.cpp resumeWebSocketLoopTask")
def page_returns():
    with live(speed=10) as (d, dash, server):
        turn(dash, "next_page", "status")
        away = len(server.connections)
        turn(dash, "previous_page", "talk")
        wait(lambda: len(server.connections) == 2)
        bubble(d, READY)
        before = count(server, "session.start")
        listen(d, dash)
        return (away, before) == (1, 0), (away, before)


# ---- 首 ---------------------------------------------------------------------
@item(HEAD, "会話中に声を出しても、首は正面のまま", "main.cpp servo, servo_home")
def head_still():
    with live(talking=True, speed=5, idle_motion=True) as (d, dash, server):
        fixed = dash.state["head_fixed"]
        voice(server, tone(4))
        most = swing(d, 4)
        return fixed is True and most < 2, (fixed, most)


@item(HEAD, "画面の中央を触ると、首が視線に合わせて動き出す", "RealtimeAiMod.cpp display_touched, main.cpp servo")
def head_moves():
    with live(speed=10, idle_motion=True) as (d, dash, server):
        dash.press("head")
        wait(lambda: dash.state["head_fixed"] is False)
        most = swing(d, 7)
        return 2 < most < 18, most


@item(HEAD, "画面の中央をもう一度触ると、首が正面に戻って止まる", "RealtimeAiMod.cpp display_touched, ServoCustom.cpp moveToOrigin")
def head_returns():
    with live(speed=10, idle_motion=True) as (d, dash, server):
        dash.press("head")
        wait(lambda: dash.state["head_fixed"] is False)
        moved = swing(d, 4)
        dash.press("head")
        wait(lambda: dash.state["head_fixed"] is True)
        time.sleep(1.5)
        most = swing(d, 2.5)
        return moved > 1 and most < 2, (moved, most)


# ---- 音量と明るさ -----------------------------------------------------------
@item(LEVEL, "音量のツールは 0〜255 に収めて設定する", "FunctionCall.cpp set_volume, get_volume")
def volume_range():
    got, _ = tools_result(("set_volume", {"volume": 300}), ("get_volume", {}), ("set_volume", {"volume": -5}), ("get_volume", {}))
    want = ["音量を255に設定しました。", "Current speaker volume is 255 (0-255).", "音量を0に設定しました。",
            "Current speaker volume is 0 (0-255)."]
    return got == want, got


@item(LEVEL, "声の大きさは音量の2乗に比例し、会話中に変えた音量もすぐに効く", "CoreS3FullDuplexAudio.cpp transmitLoop, GPTLive.cpp webSocketProcess")
def volume_gain():
    with live(talking=True, speed=2) as (d, dash, server), ear(d) as e:
        got = []
        for i, volume in enumerate((None, 255, 60)):
            if volume is not None:
                ask(server, "set_volume", {"volume": volume}, f"c{i}")
                time.sleep(.3)
            heard = len(e.sounds)
            voice(server, tone(.4))
            wait(lambda: len(e.sounds) > heard, 3)
            time.sleep(.7)
            got.append(e.sounds[-1]["gain"])
        return all(abs(g - (v / 255) ** 2) < .01 for g, v in zip(got, (120, 255, 60))), got


@item(LEVEL, "音量のページに今の音量が出て、左右のボタンで10ずつ変わる", "VolumeSettingMod.cpp update, btnA_pressed, btnC_pressed")
def volume_page():
    with live(speed=5) as (d, dash, server):
        turn(dash, "previous_page", "volume")
        wait(lambda: "Volume: 120" in dash.panel)
        shown = d.status().speech_text
        for area, text in (("volume_up", "Volume: 130"), ("volume_down", "Volume: 120"), ("volume_down", "Volume: 110")):
            dash.press(area)
            wait(lambda: text in dash.panel, 3)
            time.sleep(1)  # 操作音の間は次の操作を受けない
        return shown == "A:- B:Test C:+", shown


@item(LEVEL, "再起動すると、音量は初めの120に戻る", "main.cpp setup, DefaultParams.h DEFAULT_SPEAKER_VOLUME")
def volume_reset():
    with live(talking=True, speed=10) as (d, dash, server):
        ask(server, "set_volume", {"volume": 200}, "c1")
        before = ask(server, "get_volume", {}, "c2")
        reboot(d, server)
        listen(d, dash)
        after = ask(server, "get_volume", {}, "c3")
        return "200" in before and after == "Current speaker volume is 120 (0-255).", (before, after)


@item(LEVEL, "明るさのツールで画面が暗くなり、今の値も変わる", "FunctionCall.cpp set_brightness, get_brightness")
def brightness():
    with live(talking=True, speed=5) as (d, dash, server):
        first = ask(server, "get_brightness", {}, "c1"), dash.state["brightness"]
        said = ask(server, "set_brightness", {"brightness": 30}, "c2")
        wait(lambda: dash.state["brightness"] < 100, 2)
        second = ask(server, "get_brightness", {}, "c3")
        ok = first == ("Current display brightness is 127 (0-255).", 100) and said == "画面の明るさを30に設定しました。"
        return ok and second == "Current display brightness is 30 (0-255).", (first, said, second)


if __name__ == "__main__":
    main(ITEMS)
