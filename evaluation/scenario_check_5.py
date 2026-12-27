"""続けた操作への動作の照合、その5。5回目の達成の判定に使った項目。compat_check.py が動かす。

    cd リポジトリ && uv run python evaluation/scenario_check_5.py [--root リポジトリ] [--only 名前か組] [--json 結果.json]

--root の代わりに環境変数 STACKCHAN_ROOT でもよい (既定はこのファイルのリポジトリ)。
期待値はすべて公式のコードから決めた。出典の略号:
  AI2  = AI_StackChan2/M5Unified_AI_StackChan/src/main.cpp
  EWS  = ESP32WebServer (Parsing.cpp, ESP32WebServer.cpp, ESP32WebServer.h)
  FW   = StackChan/firmware/main (patches は StackChan/firmware/patches)
  XZ   = xiaozhi-esp32 v2.5.2 の main (patches を当てた後も同じ動作の所だけを使う)
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import math
import os
import random
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

ROOT = Path(os.environ.get("STACKCHAN_ROOT") or Path(__file__).parents[1]).resolve()
now = time.perf_counter
LIKE_DEVICE = ["--like-device"] if os.environ.get("CHECK_LIKE_DEVICE") else []  # compat_check.py が決める
PROCS: list[subprocess.Popen] = []
TMP = tempfile.TemporaryDirectory(prefix="stackchan-final5-")

AREAS = {"E": "続けた操作5 (AI_StackChan2)", "R": "続けた操作5 (遠隔操作)",
         "A": "続けた操作5 (会話)", "M": "続けた操作5 (MCP)"}
USED: set[int] = set()


def free_port() -> int:
    """外向きの接続に自動で割り当てられる範囲 (32768-) を避けて、空きポートを選ぶ。"""
    while True:
        port = random.randrange(20000, 32000)
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
        if port not in USED:
            USED.add(port)
            return port


def base_env() -> dict:
    env = {k: v for k, v in os.environ.items()
           if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")
           and not k.startswith("STACKCHAN_")}
    env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
    return env


def launch(script: str, memory: str, *args, env=None) -> subprocess.Popen:
    """memory ごとに別の保存ファイルを渡す (同じ名前なら電源の入れ直しになる)。"""
    p = subprocess.Popen(
        [sys.executable, str(ROOT / "scripts" / script), *map(str, args), "--no-browser",
         "--memory-file", str(Path(TMP.name) / f"{memory}.json")],
        cwd=ROOT, env=env or base_env(),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    PROCS.append(p)
    return p


def stop(p: subprocess.Popen) -> None:
    if p.poll() is None:
        p.send_signal(signal.SIGTERM)
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


# ------------------------------------------------------------------ 観測
class Telemetry:
    """/ws から telemetry、state、audio を受け取り、画面の操作を送る。"""

    def __init__(self, port: int):
        self.port, self.frames, self.states, self.audio = port, [], [], []
        self.loud, self.videos = [], []    # 効果音の音量と、映像の絵
        self.sounds, self.stops = [], []   # 効果音 (時刻, 名前) と、声の取り消し (時刻)
        self.ws = None

    async def start(self):
        end = now() + 60
        while True:
            try:
                self.ws = await connect(f"ws://127.0.0.1:{self.port}/ws", max_size=None, proxy=None)
                break
            except Exception:
                if now() > end:
                    raise RuntimeError("シミュレータが起動しません")
                await asyncio.sleep(0.3)
        self.task = asyncio.create_task(self._run(self.ws))
        while not (self.frames and self.states):
            await asyncio.sleep(0.05)
            if now() > end:
                raise RuntimeError("telemetry が届きません")

    async def _run(self, ws):
        try:
            async for raw in ws:
                m = json.loads(raw)
                kind = m.get("type")
                if kind == "telemetry":
                    self.frames.append((now(), m))
                elif kind == "state":
                    self.states.append((now(), m))
                elif kind == "audio":
                    self.audio.append((now(), base64.b64decode(m["opus"]), m["sample_rate"], m["volume"]))
                elif kind == "sound":
                    self.sounds.append((now(), m["name"]))
                    self.loud.append(m["volume"])
                elif kind == "video_frame":
                    self.videos.append(base64.b64decode(m["jpeg"]))
                elif kind == "stop_audio":
                    self.stops.append(now())
        except ConnectionClosed:
            pass

    async def send(self, **msg):
        await self.ws.send(json.dumps(msg))

    async def press(self, area):
        await self.send(type="press", area=area)

    @property
    def last(self) -> dict:
        return self.frames[-1][1]

    @property
    def state(self) -> dict:
        return self.states[-1][1]

    def span(self, a: float, b: float) -> list:
        return [f for ft, f in self.frames if a <= ft <= b]

    async def until(self, pred, timeout: float) -> float | None:
        """今より後で telemetry が pred を満たす最初の時刻。"""
        i, end = max(0, len(self.frames) - 1), now() + timeout
        while now() < end:
            while i < len(self.frames):
                if pred(self.frames[i][1]):
                    return self.frames[i][0]
                i += 1
            await asyncio.sleep(0.01)
        return None

    async def until_state(self, pred, timeout: float) -> float | None:
        end = now() + timeout
        while now() < end:
            if pred(self.state):
                return self.states[-1][0]
            await asyncio.sleep(0.01)
        return None


def yaw(f):
    return -math.degrees(f["pan"])


def pitch(f):
    return math.degrees(f["tilt"])


async def sleep_until(t):
    await asyncio.sleep(max(0, t - now()))


class Checks:
    def __init__(self):
        self.bad: list[str] = []

    def eq(self, label, got, want):
        if got != want:
            self.bad.append(f"{label}: 期待 {want!r} / 実際 {got!r}")

    def near(self, label, got, want, tol):
        if got is None or abs(got - want) > tol:
            self.bad.append(f"{label}: 期待 {want}±{tol} / 実際 {got}")

    def ok(self, label, cond, got=""):
        if not cond:
            self.bad.append(f"{label} (実際 {got!r})")


ITEMS: list[dict] = []


def item(group, name, src, steps, expected, tol):
    def deco(fn):
        ITEMS.append(dict(group=group, name=name, src=src, steps=steps,
                          expected=expected, tol=tol, fn=fn, result=None))
        return fn
    return deco


# ------------------------------------------------------------------ 模擬 LLM
class FakeLLM:
    """/chat/completions の代わり。reply(messages) -> (status, 本文, 遅延秒)。status 0 は無応答で切断。

    本物と同じく、messages のない要求は 400 で断る。"""

    def __init__(self):
        self.port, self.payloads, self.times = free_port(), [], []
        self.bodies = []
        self.chunks = 0   # 0 以外なら、返事をこの数に分けて 0.6 秒おきに送る
        self.reply = lambda m: self.good("はい")

    @staticmethod
    def good(text, delay=0.0, **extra):
        return 200, json.dumps({"id": "x", "object": "chat.completion", "choices": [
            {"index": 0, "finish_reason": "stop",
             "message": {"role": "assistant", "content": text, **extra}}]},
            ensure_ascii=False), delay

    async def start(self):
        self.server = await asyncio.start_server(self._client, "127.0.0.1", self.port)

    async def _client(self, r, w):
        try:
            head = (await r.readuntil(b"\r\n\r\n")).decode("latin1")
            m = re.search(r"content-length:\s*(\d+)", head, re.I)
            body = json.loads((await r.readexactly(int(m.group(1))) if m else b"") or b"null")
            msgs = body.get("messages") if isinstance(body, dict) else None
            if msgs:
                self.payloads.append(msgs)
                self.bodies.append(body)
                self.times.append(now())
                status, text, delay = self.reply(msgs)
            else:
                status, text, delay = 400, '{"error":{"message":"messages is required"}}', 0
            await asyncio.sleep(delay)
            if status:
                data = text.encode()
                if self.chunks:
                    w.write(f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n"
                            "Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n".encode())
                    size = len(data) // self.chunks + 1
                    for i in range(0, len(data), size):
                        part = data[i:i + size]
                        w.write(b"%x\r\n" % len(part) + part + b"\r\n")
                        await w.drain()
                        await asyncio.sleep(0.6)
                    w.write(b"0\r\n\r\n")
                    await w.drain()
                    return
                # 301 と 302 には移動先も付ける (公式の HTTPClient は追わない)
                loc = f"Location: http://127.0.0.1:{self.port}/moved\r\n" if status in (301, 302) else ""
                w.write(f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n{loc}"
                        f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode() + data)
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            w.close()


# ------------------------------------------------------------------ AI_StackChan2
class Emu:
    def __init__(self, name):
        self.name, self.api, self.dash, self.llm = name, free_port(), free_port(), FakeLLM()
        self.http = httpx.AsyncClient(base_url=f"http://127.0.0.1:{self.api}",
                                      timeout=100, trust_env=False)

    async def start(self):
        await self.llm.start()
        await self.boot()

    async def boot(self):
        env = base_env()
        env.update(STACKCHAN_LLM_BASE_URL=f"http://127.0.0.1:{self.llm.port}",
                   STACKCHAN_LLM_API_KEY="dummy", STACKCHAN_LLM_MODEL="gpt-4o-mini")
        self.proc = launch("run_device_emulator.py", self.name, "--port", self.api,
                           "--dashboard-port", self.dash, *LIKE_DEVICE, env=env)
        self.tel = Telemetry(self.dash)
        await self.tel.start()
        for _ in range(200):
            try:
                await self.http.get("/inline")
                break
            except httpx.TransportError:
                await asyncio.sleep(0.1)

    async def reboot(self):
        await asyncio.sleep(0.5)
        await asyncio.to_thread(stop, self.proc)
        await self.boot()

    async def get(self, path, **params):
        r = await self.http.get(path, params=params)
        return r, now()

    async def silent(self, timeout=25):
        """話し終わるまで待つ。終了後の 0.2 秒の待ち (main.cpp:1319) も含める。"""
        await asyncio.sleep(0.1)  # 直前の要求の結果が画面に届くのを待つ
        t = await self.tel.until(lambda f: not f["speaking"], timeout)
        await asyncio.sleep(0.4)
        return t

    async def role(self, text="簡潔に"):
        """役割を設定して履歴を空にする。"""
        await self.silent()
        await self.get("/face", expression="0")
        r = await self.http.post("/role_set", content=text.encode(),
                                 headers={"Content-Type": "text/plain"})
        self.llm.payloads.clear()
        self.llm.times.clear()
        self.llm.reply = lambda m: self.llm.good("はい")
        return r

    async def status(self):
        r = await self.http.get(f"http://127.0.0.1:{self.dash}/api/status.json")
        return r.json()

    async def said(self, text, timeout=4):
        """最後に話した文が text になり、話し始めるまで待つ。"""
        end = now() + timeout
        while now() < end:
            s = await self.status()
            if s["last_speech"] == text and s["speaking"]:
                return True
            await asyncio.sleep(0.05)
        return False


def pre_json(text):
    m = re.search(r"<pre>(.*)</pre>", text, re.S)
    try:
        return json.loads(m.group(1)) if m else None
    except ValueError:
        return None


BASE_USER = {"role": "user", "content": ""}


def U(t):
    return {"role": "user", "content": t}


def A(t):
    return {"role": "assistant", "content": t}


def talk_only(msgs):
    """LLM への入力から system と先頭の空の user を除いた、質問と返答だけの並び。"""
    msgs = list(msgs)
    if msgs[:1] == [BASE_USER]:
        msgs = msgs[1:]
    return [m for m in msgs if m["role"] != "system"]


def SYS(t):
    return {"role": "system", "content": t}


async def raw(port, data: bytes, timeout=10):
    """TCP でそのまま送り、相手が閉じるか timeout になるまで受ける。(受けたバイト列, 閉じられるまでの秒数か None)"""
    r, w = await asyncio.open_connection("127.0.0.1", port)
    t, got, closed = now(), b"", None
    try:
        w.write(data)
        await w.drain()
        while (left := t + timeout - now()) > 0:
            try:
                part = await asyncio.wait_for(r.read(65536), left)
            except asyncio.TimeoutError:
                break
            except ConnectionError:
                part = b""
            if not part:
                closed = now() - t
                break
            got += part
    finally:
        w.close()
    return got, closed


def answer(r):
    """/chat の応答ページの本文。"""
    m = re.search(r"<body>(.*)</body>", r.content.decode(), re.S)
    return m and m.group(1)


# ---------- AI_StackChan2
PLAIN = {"Content-Type": "text/plain"}


def saved(e):
    """保存ファイルの (音量, 声, LED)。"""
    d = json.loads((Path(TMP.name) / f"{e.name}.json").read_text(encoding="utf-8"))
    return d.get("volume"), d.get("speaker"), bool(d.get("led"))


@item("E1", "成功、失敗、声の質問が混ざった7回の会話",
      "AI2:36-40, 263-343, 347-409, 411-459, 568-579",
      "/role_set → /chat (成功) → /chat (LLM は 500) → /chat (JSON でない) → 声で質問 → /chat ×3 → /role_get",
      "失敗の文も声の質問も1往復に数える。6回目は1往復目、7回目は2往復目を捨て、先頭の空の user と役割は残る。"
      "/role_get は7回目に送った文書と同じ。要求の本文は model と messages だけ", "完全一致")
async def e_seven(e: Emu, c: Checks):
    await e.role("役割")
    ok = lambda t: (lambda m: e.llm.good(t))
    plan = [("一", ok("い"), "い"), ("二", lambda m: (500, "{}", 0), "わかりません"), ("三", lambda m: (200, "<html>", 0), "エラーです"),
            ("四", ok("に"), "に"), ("五", ok("ご"), "ご"), ("六", ok("ろ"), "ろ"), ("七", ok("な"), "な")]
    for q, reply, want in plan:
        e.llm.reply = reply
        if q == "四":
            await e.silent()
            await e.tel.press("listen")
            c.ok("聞き取りを始める", await e.tel.until_state(lambda s: s["listening"], 4) is not None)
            await asyncio.sleep(0.4)
            await e.tel.send(type="user_utterance", text=q)
            c.ok("声の答え", await e.said(want, 8), (await e.status())["last_speech"])
        else:
            r, _ = await e.get("/chat", text=q)
            c.eq(f"返答 {q}", answer(r), want)
    turns = [x for q, _, want in plan for x in (U(q), A(want))]
    head = [BASE_USER, SYS("役割")]
    c.eq("要求の数", len(e.llm.payloads), 7)
    c.eq("5回目", e.llm.payloads[4:5], [head + turns[:9]])
    c.eq("6回目", e.llm.payloads[5:6], [head + turns[2:11]])
    c.eq("7回目", e.llm.payloads[6:7], [head + turns[4:13]])
    c.eq("本文の項目", {tuple(sorted(b)) for b in e.llm.bodies}, {("messages", "model")})
    await e.silent()
    c.eq("role_get", (pre_json((await e.get("/role_get"))[0].text) or {}).get("messages"), head + turns[4:13])


@item("E1", "ブラウザのアプリから事前確認 (OPTIONS) と PATCH が届く",
      "AI2:231-245, 581-595, 1059-1075 (/face は方法の指定なし); EWS Parsing.cpp:97-118,140-215,216-251; ESP32WebServer.cpp:271-330",
      "/role_set (元の役割) → OPTIONS /role_set → OPTIONS /face?expression=3 → PATCH /role_set (本文つき) → /role_get",
      "POST 専用の経路への OPTIONS は 404 で、方法は POST と出る。/face への OPTIONS は実行されて表情が変わる。"
      "PATCH も 404 で、本文は plain という引数として出る。許可の見出し (Access-Control) はどこにも付かず、役割は変わらない",
      "完全一致")
async def e_options(e: Emu, c: Checks):
    await e.role("元の役割")
    pre = {"Origin": "http://app.example", "Access-Control-Request-Method": "POST",
           "Access-Control-Request-Headers": "content-type"}
    r1 = await e.http.request("OPTIONS", "/role_set", headers=pre)
    c.eq("OPTIONS /role_set", r1.status_code, 404)
    c.ok("OPTIONS の本文", "URI: /role_set\nMethod: POST\nArguments: 0\n" in r1.text, r1.text[-90:])
    r2 = await e.http.request("OPTIONS", "/face?expression=3", headers=pre)
    c.eq("OPTIONS /face", (r2.status_code, r2.text), (200, "OK"))
    await asyncio.sleep(0.3)
    c.eq("表情", e.tel.last["expression"], 3)
    r3 = await e.http.request("PATCH", "/role_set", content="新しい役割".encode(), headers=PLAIN)
    c.eq("PATCH", r3.status_code, 404)
    c.ok("PATCH の本文", "Method: POST\nArguments: 1\n plain: 新しい役割\n" in r3.text, r3.text[-90:])
    c.eq("許可の見出し", [k for r in (r1, r2, r3) for k in r.headers if k.lower().startswith("access-control")], [])
    c.eq("役割", (pre_json((await e.get("/role_get"))[0].text) or {}).get("messages"), [BASE_USER, SYS("元の役割")])
    await e.get("/face", expression="0")


@item("E1", "API キーの設定のページから、全部空のまま送信し、次に1つだけ入れて送信する",
      "AI2:136-166 (空の欄は FormData に入れない), 471-501; EWS Parsing.cpp:184-190,381-402,568-572; ESP32WebServer.cpp:196-201",
      "POST /apikey_set (項目が1つもない multipart) → /face → POST /apikey_set (openai だけの multipart)",
      "項目がない multipart は最初の行が「--区切り」と合わず、何も答えずに接続を閉じる。すぐ次の要求を受け付け、"
      "1つでも入れれば OK と答える", "閉じるまで 3 秒以内")
async def e_blankform(e: Emu, c: Checks):
    await e.role()
    b = "----WebKitFormBoundary7MA4YWxkTrZu0gW"

    def post(body):
        return (f"POST /apikey_set HTTP/1.1\r\nHost: stackchan\r\nContent-Type: multipart/form-data; boundary={b}\r\n"
                f"Content-Length: {len(body)}\r\n\r\n{body}").encode()
    got, closed = await raw(e.api, post(f"--{b}--\r\n"), 5)
    c.eq("空の送信への応答", got, b"")
    c.ok("接続を閉じる", closed is not None and closed <= 3, closed)
    r, _ = await e.get("/face", expression="4")
    c.eq("次の要求", (r.status_code, r.text), (200, "OK"))
    got, _ = await raw(e.api, post(f'--{b}\r\nContent-Disposition: form-data; name="openai"\r\n\r\nsk-test\r\n--{b}--\r\n'), 5)
    c.ok("1つ入れた送信", got.startswith(b"HTTP/1.1 200 OK\r\n") and got.endswith(b"\r\n\r\nOK"), got[:80])
    await e.get("/face", expression="0")


@item("E2", "つないだまま何も送らない客と、答えを受け取っても切らない客",
      "EWS ESP32WebServer.h:37-40; ESP32WebServer.cpp:157-230 (1つの接続が終わるまで次を受け付けない)",
      "接続だけして黙る → 0.2 秒後に別の客が /face → 別の客が /inline を受け取って切らずにいる → すぐ別の客が /face",
      "黙っている接続は1秒で切られ、それまで別の客は待たされる。答えの後も切らない接続は2秒で本体が切り、"
      "それまで次の客は待たされる", "待ち時間 0.5-2.3 秒と 1.4-3.5 秒")
async def e_idleconn(e: Emu, c: Checks):
    await e.role()
    task = asyncio.create_task(raw(e.api, b"", 6))
    await asyncio.sleep(0.2)
    t = now()
    r, t1 = await e.get("/face", expression="2")
    c.eq("黙る客の次", r.text, "OK")
    c.ok("黙る客を待つ時間", 0.5 <= t1 - t <= 2.3, round(t1 - t, 2))
    got, closed = await task
    c.ok("黙る客を切る", got == b"" and closed is not None and 0.7 <= closed <= 2.5, (got, closed))
    rd, w = await asyncio.open_connection("127.0.0.1", e.api)
    try:
        w.write(b"GET /inline HTTP/1.1\r\nHost: x\r\n\r\n")
        text = b""
        while not text.endswith(b"this works as well"):
            part = await asyncio.wait_for(rd.read(4096), 5)
            if not part:
                break
            text += part
        t = now()
        c.ok("答え", text.endswith(b"this works as well"), text[-40:])
        r, t1 = await e.get("/face", expression="0")
        c.eq("切らない客の次", r.text, "OK")
        c.ok("切らない客を待つ時間", 1.4 <= t1 - t <= 3.5, round(t1 - t, 2))
    finally:
        w.close()


@item("E2", "長く話している間に、3つの要求がたまる",
      "AI2:247-261, 581-595, 1302-1328; EWS ESP32WebServer.cpp:157-205",
      "/speech (長文) → 話している間に 0.2 秒おきに /face?expression=4、/speech (短文)、/face?expression=5",
      "話し終わってから届いた順に処理する。2つ目の話を始めるまでは待たせず続け、3つ目は2つ目の話が終わってから。"
      "話す間は Happy で、最後は Angry", "順序は 0.2 秒")
async def e_queue(e: Emu, c: Checks):
    await e.role()
    await e.get("/speech", say="これはとても長い話です。最後まで聞いてください。もう少しで終わります。")
    c.ok("話し始める", await e.tel.until(lambda f: f["speaking"], 2) is not None)
    t0 = now()
    tasks = []
    for path, args in (("/face", {"expression": "4"}), ("/speech", {"say": "二つ目の話です"}), ("/face", {"expression": "5"})):
        tasks.append(asyncio.create_task(e.get(path, **args)))
        await asyncio.sleep(0.2)
    c.ok("まだ話している", e.tel.last["speaking"] and not any(x.done() for x in tasks))
    done = [(await x)[1] for x in tasks]
    await asyncio.sleep(0.4)
    ends = [b[0] for a, b in zip(e.tel.frames, e.tel.frames[1:]) if a[0] >= t0 and a[1]["speaking"] and not b[1]["speaking"]]
    c.eq("話した回数", len(ends), 2)
    if len(ends) == 2:
        c.ok("1つ目は話の後", ends[0] - 0.2 <= done[0] <= ends[0] + 1.5, round(done[0] - ends[0], 2))
        c.ok("2つ目は2つ目の話の始まり", done[0] - 0.05 <= done[1] <= ends[1], [round(x - ends[0], 2) for x in done])
        c.ok("3つ目は2つ目の話の後", ends[1] - 0.2 <= done[2], round(done[2] - ends[1], 2))
        mid = [f["expression"] for f in e.tel.span(done[1] + 0.3, ends[1] - 0.2)]
        c.ok("2つ目の話の顔", mid and set(mid) == {1}, set(mid))
    c.eq("最後の顔", e.tel.last["expression"], 5)
    c.eq("最後の話", (await e.status())["last_speech"], "二つ目の話です")
    await e.get("/face", expression="0")


@item("E2", "アプリが /chat を待ちきれずに切り、同じ質問を送り直す",
      "AI2:308-343, 347-409, 1302-1328 (相手が切れても処理は続く)",
      "/chat (LLM は 2 秒) → 0.7 秒で接続を切る → すぐ同じ質問を送り直す",
      "切れても1回目の答えを話し、履歴に残す。送り直しはその後で処理され、LLM には同じ質問と最初の答えが付いて届く",
      "順序は 0.2 秒")
async def e_giveup(e: Emu, c: Checks):
    await e.role()
    e.llm.reply = lambda m: e.llm.good("最初の答え", 2)
    _, w = await asyncio.open_connection("127.0.0.1", e.api)
    w.write(b"GET /chat?text=q1 HTTP/1.1\r\nHost: x\r\n\r\n")
    await w.drain()
    await asyncio.sleep(0.7)
    w.close()
    task = asyncio.create_task(e.get("/chat", text="q1"))
    c.ok("切れた後も話す", await e.said("最初の答え", 6), (await e.status())["last_speech"])
    c.eq("まだ1回だけ", len(e.llm.times), 1)
    e.llm.reply = lambda m: e.llm.good("次の答え")
    end = await e.tel.until(lambda f: not f["speaking"], 15)
    r, _ = await task
    c.eq("送り直しの返答", answer(r), "次の答え")
    c.eq("LLM を呼んだ数", len(e.llm.times), 2)
    c.ok("話し終わってから呼ぶ", end and e.llm.times[-1] >= end - 0.2, end and round(e.llm.times[-1] - end, 2))
    c.eq("LLM 入力", talk_only(e.llm.payloads[-1]), [U("q1"), A("最初の答え"), U("q1")])


@item("E3", "数字でない音量や声を設定し、電源を入れ直す",
      "AI2:597-632, 866-884 (toInt は読めた所まで、負の数は size_t で大きな数になる)",
      "/setting (volume=60, speaker=5, led=on) → (volume=abc, speaker=-1, led=ON) → (volume=' 12.9', speaker=abc) → "
      "(volume=1e3, speaker=空, led=空) → 再起動",
      "読めない文字は 0、小数や指数は先頭の数字だけ。声の負の数は 60。led は小文字の on だけが点灯で、空の項目は前の値のまま。"
      "応答は常に OK。再起動しても同じ値", "保存ファイルの値が完全一致")
async def e_oddsetting(e: Emu, c: Checks):
    for label, args, want in (("普通の値", dict(volume="60", speaker="5", led="on"), (60, 5, True)),
                              ("文字と負の数", dict(volume="abc", speaker="-1", led="ON"), (0, 60, False)),
                              ("小数と文字", dict(volume=" 12.9", speaker="abc"), (12, 0, False)),
                              ("指数と空", dict(volume="1e3", speaker="", led=""), (1, 0, False))):
        r, _ = await e.get("/setting", **args)
        c.eq(f"{label}の応答", (r.status_code, r.text), (200, "OK"))
        await asyncio.sleep(0.3)
        c.eq(label, saved(e), want)
    await e.reboot()
    await asyncio.sleep(0.3)
    c.eq("再起動後", saved(e), (1, 0, False))
    await e.get("/setting", speaker="3")


@item("E3", "長すぎる役割を設定したまま電源を入れ直し、次に入る長さの役割で入れ直す",
      "AI2:201-216, 507-566, 1077-1096 (/data.json をそのまま読み戻す); platformio.ini:30,58 (ArduinoJson 6)",
      "/role_set (12000 バイト) → 再起動 → /role_get → /chat → /role_set (9000 バイト) → 再起動 → /role_get → /chat",
      "入らない役割は内容が null のまま保存され、再起動後も null で LLM に届くが、会話はできる。"
      "9000 バイトの役割は再起動後も全部残る", "完全一致")
async def e_longboot(e: Emu, c: Checks):
    for label, size, want in (("12000", 12000, None), ("9000", 9000, "z" * 9000)):
        await e.silent()
        await e.http.post("/role_set", content=b"z" * size, headers=PLAIN)
        await e.reboot()
        e.llm.payloads.clear()
        e.llm.reply = lambda m: e.llm.good("はい")
        msgs = (pre_json((await e.get("/role_get"))[0].text) or {}).get("messages")
        c.ok(f"{label} の /role_get", msgs == [BASE_USER, SYS(want)], str(msgs)[:90])
        r, _ = await e.get("/chat", text="q")
        c.eq(f"{label} の返答", answer(r), "はい")
        c.ok(f"{label} の LLM 入力", e.llm.payloads[-1:] == [[BASE_USER, SYS(want), U("q")]], str(e.llm.payloads[-1:])[:90])
    await e.role()


@item("E3", "/role_set の応答を一字ずつ確かめる",
      "AI2:99-105, 530-579; EWS Parsing.cpp:184-215; ArduinoJson 6 PrettyJsonSerializer (改行は CR LF、字下げは空白2つ)",
      "空白、タグ、タブ、引用符、円記号、末尾の改行が入った役割を /role_set → /role_get → 空白1つの役割を /role_set",
      "見出しの HTML なしで整形した JSON を返す。前後の空白も改行も削らず、タグもそのまま入る。/role_get は共通の見出しの後に"
      "同じ文字列。空白だけの役割は空ではないので、そのまま役割になる", "完全一致")
async def e_exact(e: Emu, c: Checks):
    await e.silent()

    def page(content):
        n = "\r\n"
        return ("<html><body><pre>{" + n + '  "model": "gpt-4o-mini",' + n + '  "messages": [' + n + "    {" + n
                + '      "role": "user",' + n + '      "content": ""' + n + "    }," + n + "    {" + n
                + '      "role": "system",' + n + f'      "content": "{content}"' + n + "    }" + n + "  ]" + n
                + "}</pre></body></html>")
    r = await e.http.post("/role_set", content=' 猫 </pre><b>\t"1"\\2\n'.encode(), headers=PLAIN)
    want = page(' 猫 </pre><b>\\t\\"1\\"\\\\2\\n')
    c.eq("応答", r.content.decode(), want)
    r, _ = await e.get("/role_get")
    text = r.content.decode()
    c.ok("/role_get", text.startswith("\n<!DOCTYPE html>") and text.endswith("</head>" + want), text[:40] + "…" + text[-60:])
    r = await e.http.post("/role_set", content=b" ", headers=PLAIN)
    c.eq("空白だけの役割", r.content.decode(), page(" "))
    await e.get("/chat", text="問")
    c.eq("LLM 入力", e.llm.payloads[-1:], [[BASE_USER, SYS(" "), U("問")]])


@item("E4", "独り言のボタンを、慌てて2回押す",
      "AI2:1146-1171, 1236-1300 (音 0.5 秒と delay 1 秒の間は M5.update が呼ばれない), 1302-1328",
      "画面の左を押す → 0.7 秒後にもう一度左 → 1.1 秒後に右 (電池) → 話し終わって2秒待つ → 左を押す",
      "1回目の処理で止まっている間の短いタップは失われるので、「独り言始めます。」だけを話し、独り言は続く。"
      "後で押すと「独り言やめます。」", "文は完全一致")
async def e_doubletap(e: Emu, c: Checks):
    await e.role()
    n, t = len(e.llm.times), now()
    await e.tel.press("monologue")
    await sleep_until(t + 0.7)
    await e.tel.press("monologue")
    await sleep_until(t + 1.1)
    await e.tel.press("battery")
    c.ok("始める", await e.said("独り言始めます。", 5), (await e.status())["last_speech"])
    await e.silent()
    await asyncio.sleep(2)
    c.eq("ほかは話さない", ((await e.status())["last_speech"], e.tel.last["speaking"]), ("独り言始めます。", False))
    c.eq("独り言の印", e.tel.state["monologue"], True)
    await e.tel.press("monologue")
    c.ok("やめる", await e.said("独り言やめます。", 5), (await e.status())["last_speech"])
    c.eq("やめた印", e.tel.state["monologue"], False)
    await e.silent()
    c.eq("LLM は呼ばない", len(e.llm.times), n)


@item("E4", "声の会話の間の、吹き出しと表情の移り変わり",
      "AI2:308-343, 833-862, 1165-1200, 1302-1320",
      "画面の上を押す → 1.5 秒後に録音が終わる → 0.8 秒後に文字起こし → LLM は 1.5 秒 → 話し終わるまで",
      "吹き出しは「御用でしょうか？」「わかりました」「考え中…」の順に出て消え、答えの文は出ない。"
      "表情は Happy、Happy、Doubt、話す間は Happy、最後は Neutral", "並びは完全一致。各場面は切り替わりから 0.2 秒を除いて見る")
async def e_bubbles(e: Emu, c: Checks):
    await e.role()
    e.llm.reply = lambda m: e.llm.good("こんにちは、元気です", 1.5)
    t = now()
    await e.tel.press("listen")
    c.ok("聞き取り", await e.tel.until_state(lambda s: s["listening"], 4) is not None)
    await asyncio.sleep(1.5)
    await e.tel.send(type="recorded")
    await asyncio.sleep(0.8)
    await e.tel.send(type="user_utterance", text="元気？")
    c.ok("話す", await e.said("こんにちは、元気です", 8), (await e.status())["last_speech"])
    await e.silent()
    scenes = []   # [吹き出し, 話しているか, 始まり, 終わり]
    for ft, f in e.tel.frames:
        if ft < t:
            continue
        key = (f["speech_text"], f["speaking"])
        if scenes and scenes[-1][0] == key:
            scenes[-1][2] = ft
        else:
            scenes.append([key, ft, ft])
    scenes = [x for x in scenes if x[2] - x[1] >= 0.45]
    faces = [(k, sorted({f["expression"] for f in e.tel.span(a + 0.2, b - 0.2)})) for k, a, b in scenes]
    want = [(("御用でしょうか？", False), [1]), (("わかりました", False), [1]), (("考え中…", False), [3]), (("", True), [1])]
    c.eq("移り変わり", [x for x in faces if x[0] != ("", False)], want)
    c.eq("最後の顔", (e.tel.last["expression"], e.tel.last["speech_text"]), (0, ""))


@item("E4", "音量を 0 にして話させる",
      "AI2:247-261, 597-632, 680-703 (口は鳴らす前の波形で動く), 1312-1326; AudioOutputM5Speaker.h (stop で波形を消す)",
      "/setting?volume=180 → /speech → /setting?volume=0 → 同じ文で /speech → 話している間に /inline",
      "音量 0 でも同じ長さだけ話し、口も動き、Happy になる。/inline は話し終わるまで待たされる。終わると口は閉じて Neutral",
      "長さは ±0.7 秒")
async def e_mute(e: Emu, c: Checks):
    await e.role()
    took = []
    for volume in ("180", "0"):
        await e.get("/setting", volume=volume)
        await e.get("/speech", say="静かに話しています、聞こえますか")
        start = await e.tel.until(lambda f: f["speaking"], 2)
        task = asyncio.create_task(e.get("/inline"))
        end = await e.tel.until(lambda f: not f["speaking"], 20)
        _, t = await task
        await asyncio.sleep(0.4)
        if not (start and end):
            c.ok(f"音量 {volume} で話す", False, (start, end))
            return
        took.append(end - start)
        fs = e.tel.span(start + 0.2, end - 0.2)
        c.ok(f"音量 {volume} の口", max(f["mouth_open"] for f in fs) > 0.1, max(f["mouth_open"] for f in fs))
        c.eq(f"音量 {volume} の顔", {f["expression"] for f in fs}, {1})
        c.ok(f"音量 {volume} で待たせる", t >= end - 0.2, round(t - end, 2))
        c.eq(f"音量 {volume} の終わり", (e.tel.last["mouth_open"], e.tel.last["expression"]), (0, 0))
    c.near("長さの差", took[1] - took[0], 0, 0.7)
    c.eq("保存した音量", saved(e)[0], 0)
    await e.get("/setting", volume="180")


# ---------- MCP の道具 (遠隔操作と会話の項目でも使う)
class Mcp:
    def __init__(self, dash=0, name="mcp"):
        self.name, self.dash, self.n, self.session = name, dash or free_port(), 0, None
        self.http = httpx.AsyncClient(timeout=15, trust_env=False)

    async def start(self):
        self.session = None
        self.proc = launch("run_web_dashboard.py", self.name, "--port", self.dash, "--profile", "m5stack")
        self.tel = Telemetry(self.dash)
        await self.tel.start()
        self.init = await self.rpc("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "check", "version": "1"}})
        await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    async def reboot(self):
        """電源を切って入れ直す。"""
        await asyncio.sleep(0.5)
        await asyncio.to_thread(stop, self.proc)
        await self.start()

    async def _post(self, msg):
        h = {"Accept": "application/json, text/event-stream"}
        if self.session:
            h["Mcp-Session-Id"] = self.session
        r = await self.http.post(f"http://127.0.0.1:{self.dash}/mcp", json=msg, headers=h)
        self.session = r.headers.get("mcp-session-id", self.session)
        docs = [r.text]
        if "event-stream" in r.headers.get("content-type", ""):
            docs = [l[5:] for l in r.text.splitlines() if l.startswith("data:")]
        for x in docs:
            try:
                m = json.loads(x)
            except ValueError:
                continue
            if isinstance(m, dict) and ("result" in m or "error" in m):
                return m
        return {}

    async def rpc(self, method, params=None):
        self.n += 1
        msg = {"jsonrpc": "2.0", "id": self.n, "method": method}
        if params is not None:
            msg["params"] = params
        return await self._post(msg)

    async def call(self, tool, **args):
        """成功なら文字列、失敗なら (code, message)。"""
        m = await self.rpc("tools/call", {"name": "self.robot." + tool, "arguments": args})
        return outcome(m)

    async def angles(self):
        r = await self.call("get_head_angles")
        try:
            d = json.loads(r)
            return d["yaw"], d["pitch"]
        except (TypeError, ValueError, KeyError):
            return None, None


def outcome(m):
    if "error" in m:
        return m["error"].get("code"), m["error"].get("message")
    try:
        return m["result"]["content"][0]["text"]
    except (KeyError, IndexError, TypeError):
        return m


# ------------------------------------------------------------------ 製品版: 遠隔操作
class Remote:
    """遠隔操作サーバー役。本体 (シミュレータ) が接続してくる。"""

    def __init__(self, name):
        self.name, self.port, self.dash = name, free_port(), free_port()
        self.ws, self.conns, self.inbox, self.keep = None, [], [], True

    async def start(self):
        await self.up()
        await self.boot()
        self.pinger = asyncio.create_task(self._ping())
        await asyncio.sleep(0.5)

    async def up(self):
        """サーバーを動かす。"""
        async def handler(ws):
            self.ws = ws
            self.conns.append(now())
            try:
                async for m in ws:
                    self.inbox.append((now(), m))
            except Exception:
                pass
        self.server = await serve(handler, "127.0.0.1", self.port)

    async def down(self):
        """サーバーを落とす。"""
        self.server.close()
        await self.server.wait_closed()

    async def reboot(self):
        """電源を切って入れ直し、つなぎ直すまで待つ。"""
        await asyncio.sleep(0.5)
        await asyncio.to_thread(stop, self.proc)
        self.conns.clear()
        await self.boot()
        await asyncio.sleep(0.5)

    async def boot(self):
        self.proc = launch("run_web_dashboard.py", self.name, "--port", self.dash, "--profile", "m5stack",
               "--server-url", f"http://127.0.0.1:{self.port}")
        self.tel = Telemetry(self.dash)
        await self.tel.start()
        end = now() + 15
        while not self.conns and now() < end:
            await asyncio.sleep(0.1)
        if not self.conns:
            raise RuntimeError("遠隔操作サーバーに接続してきません")

    async def _ping(self):
        """keep の間、3秒おきに Ping を送る (Heartbeat Timeout を出さないため)。"""
        while True:
            if self.keep:
                try:
                    await self.send(0x10)
                except Exception:
                    pass
            await asyncio.sleep(3)

    async def send(self, kind, body=b""):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode()
        await self.ws.send(bytes([kind]) + len(body).to_bytes(4, "big") + body)

    def got(self, since, kind) -> list:
        """since より後に届いた、種類 kind の命令 (時刻, 全体)。"""
        return [(t, m) for t, m in self.inbox if t >= since and isinstance(m, bytes) and m[:1] == bytes([kind])]

    async def neutral(self, y=0, p=300):
        e = {"x": 0, "y": 0, "rotation": 0, "weight": 100, "size": 0}
        await self.send(0x03, {"leftEye": e, "rightEye": e, "mouth": {**e, "weight": 0}})
        await self.send(0x04, {"yawServo": {"angle": y, "speed": 700}, "pitchServo": {"angle": p, "speed": 700}})
        await asyncio.sleep(1.6)


def eye(f, side="left_eye"):
    return (f.get("avatar") or {}).get(side) or {}


def leds(f):
    L = f["leds"]
    return ({tuple(x) for x in L[:6]}, {tuple(x) for x in L[6:]})


def call_of(d):
    k = d.tel.state["call"]
    return k and (k["caller"], k["accepted"])


class Lan:
    """スマートフォンのアプリ役。本体が直接 (LAN で) つないでくる。"""

    def __init__(self):
        self.port, self.ws, self.conns, self.inbox = free_port(), None, [], []

    async def open(self):
        async def handler(ws):
            self.ws = ws
            self.conns.append((now(), ws.request.path))
            try:
                async for m in ws:
                    self.inbox.append((now(), m))
            except Exception:
                pass
        self.server = await serve(handler, "127.0.0.1", self.port)

    async def close(self):
        self.server.close()
        await self.server.wait_closed()

    async def send(self, kind, body=b"", mac=b""):
        body = mac + (json.dumps(body).encode() if isinstance(body, dict) else body)
        await self.ws.send(b"SC\x01" + bytes([kind]) + bytes(2) + (7).to_bytes(8, "big") + (1).to_bytes(4, "big")
                           + len(body).to_bytes(2, "big") + body)

    def pics(self, a, b):
        return sum(a <= t <= b and isinstance(m, bytes) and m[:4] == b"SC\x01\x02" for t, m in self.inbox)



    def got(self, since, kind=None) -> list:
        """since より後に届いた、種類 kind (None なら映像以外の全部) の命令 (種類, 中身)。"""
        out = []
        for t, m in self.inbox:
            if t >= since and isinstance(m, bytes) and m[:3] == b"SC\x01" and len(m) >= 20:
                if m[3] == kind or (kind is None and m[3] != 0x02):
                    out.append((m[3], m[20:]))
        return out


# ------------------------------------------------------------------ 製品版: 会話サーバー (xiaozhi)
class Agent:
    """会話サーバー役。本体は画面を押したときに接続してくる。"""

    def __init__(self, name, token=None):
        self.name, self.port, self.dash, self.token = name, free_port(), free_port(), token
        self.url = f"ws://127.0.0.1:{self.port}/xiaozhi/v1/"
        self.ws, self.conns, self.closed, self.inbox = None, [], [], []
        self.pressed = 0.0
        self.voice = []           # 本体が送ってきた音声
        self.hello = None         # 挨拶の返事 (None なら普通の返事)
        self.hello_delay = 0      # 挨拶を返すまでの秒数
        self.headers = []         # 接続ごとの要求の見出し (名前は小文字)

    @property
    def session(self):
        return f"s{len(self.conns)}"

    async def _greet(self, ws, hello):
        await asyncio.sleep(self.hello_delay)
        await ws.send(json.dumps(hello))

    async def _handler(self, ws):
        self.ws = ws
        self.headers.append({k.lower(): v for k, v in ws.request.headers.raw_items()})
        self.conns.append(now())
        try:
            async for m in ws:
                if isinstance(m, bytes):
                    self.voice.append((now(), m))
                    continue
                m = json.loads(m)
                self.inbox.append((now(), m))
                if m.get("type") == "hello":
                    # 遅らせる間も、本体からの次の文を受け取る
                    self.greeting = asyncio.create_task(self._greet(ws, self.hello or {
                        "type": "hello", "transport": "websocket", "session_id": self.session,
                        "audio_params": {"format": "opus", "sample_rate": 24000, "channels": 1,
                                         "frame_duration": 60}}))
        except Exception:
            pass
        self.closed.append(now())

    async def serve(self):
        self.server = await serve(self._handler, "127.0.0.1", self.port)

    async def start(self):
        await self.serve()
        await self.boot()

    async def reboot(self):
        """電源を切って入れ直す。"""
        await asyncio.sleep(0.5)
        await asyncio.to_thread(stop, self.proc)
        await self.boot()

    async def boot(self):
        extra = () if self.token is None else ("--chat-token", self.token)
        self.proc = launch("run_web_dashboard.py", self.name, "--port", self.dash, "--profile", "m5stack",
                           "--chat-url", self.url, *extra)
        self.tel = Telemetry(self.dash)
        await self.tel.start()
        await asyncio.sleep(0.5)

    async def send(self, **msg):
        await self.ws.send(json.dumps(msg, ensure_ascii=False))

    def got(self, since, kind) -> list:
        return [m for t, m in self.inbox if t >= since and m.get("type") == kind]

    async def press(self, wait=True):
        """顔を押す。wait なら、前に押してから 2 秒 (公式の連打防止) が過ぎるのを待つ。"""
        if wait:
            await sleep_until(self.pressed + 2.3)
        await self.tel.press("face")
        if wait:
            self.pressed = now()

    @property
    def talk(self):
        return self.tel.state["conversation"]

    async def reach(self, name, timeout=4):
        return await self.tel.until_state(lambda s: s["conversation"] == name, timeout) is not None

    async def open(self, c: Checks):
        """つながっていない状態から会話を始め、聞き取り中にする。"""
        if self.talk != "idle":
            await self.ws.close()
            await self.reach("idle")
        t = now()
        await self.press()
        c.ok("会話を始める", await self.reach("listening"), self.talk)
        end = now() + 2
        while not self.got(t, "listen") and now() < end:
            await asyncio.sleep(0.02)
        return t

    async def speak(self, text):
        await self.send(type="tts", state="start")
        await self.send(type="tts", state="sentence_start", text=text)
        await self.reach("speaking")
        await asyncio.sleep(0.4)

    async def face(self):
        """瞬き (0.2 秒) を避けて、左目の (開き, 回転)。"""
        await asyncio.sleep(0.25)
        t = now()
        await asyncio.sleep(0.4)
        fs = self.tel.span(t, now())
        return max(eye(f)["weight"] for f in fs), eye(fs[-1])["rotation"]


    async def tool(self, name, timeout=5, **args):
        """サーバーから道具を呼び、返事の中身を返す。"""
        self.calls = getattr(self, "calls", 100) + 1
        t, k = now(), self.calls
        await self.send(type="mcp", payload={"jsonrpc": "2.0", "id": k, "method": "tools/call",
                                             "params": {"name": name, "arguments": args}})
        end = now() + timeout
        while now() < end:
            for m in self.got(t, "mcp"):
                if m["payload"].get("id") == k:
                    return outcome(m["payload"])
            await asyncio.sleep(0.02)
        return None

    async def pet(self):
        """頭を前から後ろへなでて離す。離した時刻を返す。"""
        for zones in ([3, 0, 0], [0, 3, 0], [0, 0, 3]):
            await self.tel.send(type="touch", intensity=zones)
            await asyncio.sleep(0.2)
        await self.tel.send(type="touch", intensity=[0, 0, 0])
        return now()


class LateAgent(Agent):
    """最初はサーバーが動いていない。項目の中で serve() する。"""

    async def start(self):
        await self.boot()


# ---------- 製品版: 遠隔操作
def scene(yaw10, left, right, ms):
    return {"yawServo": {"angle": yaw10, "speed": 600}, "pitchServo": {"angle": 300, "speed": 600},
            "leftRgbColor": left, "rightRgbColor": right, "durationMs": ms}


def same(got, want, tol=3):
    """片側の LED がそろって want の色か。"""
    return all(abs(a - b) <= tol for x in got for a, b in zip(x, want))


@item("R1", "踊りも命令もない AVATAR 画面で、なでたり振ったりする",
      "FW apps/app_avatar/app_avatar.cpp:85-92,235-262 (瞬き、呼吸、首の動き、なでる、振るの動作を足していない)",
      "首と目をそろえる → 14 秒待つ。4 秒でなで、8 秒で本体を振る",
      "その間、目と口は1つの値のまま変わらず (瞬きもしない)、首も動かず、ハートも目回しも出ない", "首は 0.5 度")
async def r_still(d: Remote, c: Checks):
    await d.neutral(y=100, p=350)
    await asyncio.sleep(0.5)
    t = now()
    await sleep_until(t + 4)
    await Agent.pet(d)
    await sleep_until(t + 8)
    await d.tel.send(type="shake")
    await sleep_until(t + 14)
    fs = d.tel.span(t, now())
    c.eq("目と口の種類の数", len({json.dumps([eye(f, s) for s in ("left_eye", "right_eye", "mouth")], sort_keys=True)
                       for f in fs}), 1)
    for label, fn in (("左右", yaw), ("上下", pitch)):
        v = [fn(f) for f in fs]
        c.ok(f"首の{label}", max(v) - min(v) <= 0.5, round(max(v) - min(v), 2))
    c.eq("飾り", {k for f in fs for k, v in ((f["avatar"] or {}).get("decorations") or {}).items() if v}, set())


@item("R1", "踊りを画面のタップで止め、メッセージの後に短い踊りを送る",
      "FW apps/app_avatar/app_avatar.cpp:188-214,249-256; stackchan/stackchan.h:109-125; stackchan/animation/animation.cpp:12-36,79-105; "
      "stackchan/modifiers/timed.h:107-138",
      "3 場面の踊り → 0.6 秒後に画面をタップ → 3.5 秒まで待つ → メッセージ → 1 秒後に1場面の踊り",
      "タップした場面の首の向きと LED のまま止まり、次の場面は来ない。後の踊りは動き、"
      "先に届いた文は消えず、6 秒で消える", "首 3 度 (後の踊りは話す間の動きを含めて 7 度)、LED 3、文は 5.6-6.6 秒")
async def r_dancetap(d: Remote, c: Checks):
    await d.neutral()
    t = now()
    await d.send(0x14, [scene(300, "#640000", "#006400", 1500), scene(-300, "#000064", "#000064", 1500),
                        scene(0, "#646464", "#646464", 500)])
    await sleep_until(t + 0.6)
    await d.tel.press("face")
    await sleep_until(t + 3.5)
    fs = d.tel.span(t + 2.6, now())
    c.ok("止まった首", all(abs(yaw(f) - 30) <= 3 for f in fs), (round(min(map(yaw, fs))), round(max(map(yaw, fs)))))
    left, right = leds(d.tel.last)
    c.ok("止まった LED", same(left, (100, 0, 0)) and same(right, (0, 100, 0)), (left, right))
    t = now()
    await d.send(0x07, {"name": "Aki", "content": "good night"})
    await sleep_until(t + 1)
    c.eq("文", d.tel.last["speech_text"], "Aki says: good night")
    await d.send(0x14, [scene(-200, "#000064", "#000064", 500)])
    await sleep_until(t + 2.6)
    left, right = leds(d.tel.last)
    c.near("後の踊りの首", yaw(d.tel.last), -20, 7)   # 話す間の小さな動き (4 度まで) を含む
    c.ok("後の踊りの LED", same(left | right, (0, 0, 100)), (left, right))
    c.eq("文は残る", {f["speech_text"] for f in d.tel.span(t + 1.2, t + 2.6)}, {"Aki says: good night"})
    gone = await d.tel.until(lambda f: not f["speech_text"], 6)
    c.ok("文が消える時刻", gone and 5.6 <= gone - t <= 6.6, gone and round(gone - t, 2))


@item("R1", "映像モードにする前に写真が届き、映像の間に電話が来る",
      "FW apps/app_avatar/view/video_window.hpp (隠れていても最後の絵を持つ); hal/hal_ws_avatar.cpp:320-365; app_avatar.cpp:126-185",
      "本体のカメラの絵を1枚もらう → それを映像として送る → 壊れた絵を送る → 映像モードを入れる → 別の画面を開く → "
      "着信、出る、相手が切る → 映像モードを切る → 入れる",
      "映像モードを入れるまで出ない。壊れた絵は無視され、入れるとすぐ前の絵が出る。後から開いた画面にも同じ絵が届く。"
      "電話の間も映像のまま。切ると消え、入れ直すとまた出る", "完全一致")
async def r_video(d: Remote, c: Checks):
    t = now()
    await d.send(0x05)
    end = now() + 5
    while not d.got(t, 0x02) and now() < end:
        await asyncio.sleep(0.05)
    await d.send(0x06)
    shots = d.got(t, 0x02)
    c.ok("カメラの絵", bool(shots))
    if not shots:
        return
    jpeg = shots[0][1][5:]

    def shown():
        return d.tel.state["video_shown"]
    await asyncio.sleep(0.5)
    await d.send(0x02, jpeg)
    await asyncio.sleep(0.6)
    c.eq("入れる前", shown(), False)
    await d.send(0x02, b"\xff\xd8broken")
    await asyncio.sleep(0.4)
    await d.send(0x12)
    await asyncio.sleep(0.5)
    c.eq("入れた後", shown(), True)
    kept = d.tel.videos[-1] if d.tel.videos else b""
    c.ok("持っている絵", kept[:2] == b"\xff\xd8" and len(kept) > 200, (len(kept), len(jpeg)))
    other = Telemetry(d.dash)
    await other.start()
    await asyncio.sleep(0.6)
    c.ok("後から開いた画面", other.state["video_shown"] and other.videos[-1:] == [kept], (len(other.videos), other.state["video_shown"]))
    await other.ws.close()
    await d.send(0x09, "Aki")
    await asyncio.sleep(0.5)
    c.eq("着信中", (call_of(d), shown()), (("Aki", False), True))
    await d.tel.press("accept")
    await asyncio.sleep(0.5)
    c.eq("通話中", (call_of(d), shown()), (("Aki", True), True))
    await d.send(0x0C)
    await asyncio.sleep(0.5)
    c.eq("切れた後", (call_of(d), shown()), (None, True))
    await d.send(0x13)
    await asyncio.sleep(0.4)
    c.eq("映像モードを切る", shown(), False)
    await d.send(0x12)
    await asyncio.sleep(0.4)
    c.ok("入れ直す", shown() and d.tel.videos[-1:] == [kept], shown())
    await d.send(0x13)


@item("R2", "踊っている途中で、サーバーが12秒落ちる",
      "FW hal/hal_ws_avatar.cpp:125-160 (つながるたびに挨拶), 166-176 (つながっている間だけ知らせる), 500-525; animation.cpp:79-105",
      "3 場面 (各 2 秒) の踊り → 0.5 秒後にサーバーが落ちる → 12 秒後に戻る → Ping",
      "踊りは最後まで続く。落ちている間、画面の知らせは出ない。戻ると、5 秒ごとの試みでつなぎ直して挨拶の文を送り、"
      "Ping に答える", "首 3 度、つなぎ直しは 7 秒以内")
async def r_down(d: Remote, c: Checks):
    await d.neutral()
    t = now()
    await d.send(0x14, [scene(300, "#640000", "#640000", 2000), scene(-300, "#006400", "#006400", 2000),
                        scene(100, "#000064", "#000064", 2000)])
    await sleep_until(t + 0.5)
    await d.down()
    for at, y, color in ((1.8, 30, (100, 0, 0)), (3.8, -30, (0, 100, 0)), (6.0, 10, (0, 0, 100))):
        await sleep_until(t + at)
        c.near(f"{at} 秒の首", yaw(d.tel.last), y, 3)
        left, right = leds(d.tel.last)
        c.ok(f"{at} 秒の LED", same(left | right, color), (left, right))
    await sleep_until(t + 12.5)
    c.eq("知らせ", {s["toast"] for x, s in d.tel.states if x >= t} | {d.tel.state["toast"]}, {""})
    n, back = len(d.conns), now()
    await d.up()
    while len(d.conns) == n and now() < back + 9:
        await asyncio.sleep(0.02)
    c.ok("つなぎ直し", len(d.conns) == n + 1 and d.conns[-1] - back <= 7, [round(x - back, 1) for x in d.conns[n:]])
    if len(d.conns) == n:
        return
    await asyncio.sleep(0.5)
    c.eq("挨拶", [m for x, m in d.inbox if x >= back and isinstance(m, str)],
         ['{"type":"hello", "msg":"Hello from StackChan!"}'])
    t = now()
    await d.send(0x10)
    await asyncio.sleep(0.5)
    c.eq("Pong", {m for _, m in d.got(t, 0x11)}, {b"\x11\0\0\0\0"})


@item("R2", "アプリが2つの住所を知らせ、つながっている間に新しい住所も知らせる",
      "FW hal/utils/local_network/local_avatar_client.cpp:97-185 (順に試す。つながっている間は試さない), "
      "local_network_protocol.h:260-311; hal/hal_ws_avatar.cpp:398-411",
      "住所 127.0.0.2 と 127.0.0.1 を知らせる (前者は誰もいない) → 使えない知らせ3つ → 別のポートを知らせる → 使えない知らせ → "
      "2 秒待つ → 最初のアプリが閉じる → 別のアプリから首の命令",
      "つながる方の住所でつながる。新しい知らせが来てもつないだままで、閉じるとすぐに新しい方へつなぐ。"
      "使えない知らせは前の知らせを消さない", "つなぎ直しは 2 秒以内、首 3 度")
async def r_lanmove(d: Remote, c: Checks):
    await d.neutral()
    m = Mcp(d.dash)
    info = str(outcome(await m.rpc("tools/call", {"name": "self.get_system_info", "arguments": {}})))
    await m.http.aclose()
    found = re.search(r"mac_address\W+((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})", info)
    mac = found.group(1).replace(":", "").encode() if found else b"0" * 12
    one, two = Lan(), Lan()
    await one.open()
    await two.open()
    closed = False
    try:
        await d.send(0x1B, {"port": one.port, "ip": ["127.0.0.2", "127.0.0.1"]})
        end = now() + 6
        while one.ws is None and now() < end:
            await asyncio.sleep(0.02)
        c.eq("2つ目の住所につなぐ", len(one.conns), 1)
        if one.ws is None:
            return
        await asyncio.sleep(0.5)
        for bad in ({"port": 0, "ip": ["127.0.0.1"]}, {"port": 70000, "ip": ["127.0.0.1"]}, {"port": two.port, "ip": [""]}):
            await d.send(0x1B, bad)
            await asyncio.sleep(0.2)
        await d.send(0x1B, {"port": two.port, "ip": ["127.0.0.1"]})
        await asyncio.sleep(0.2)
        await d.send(0x1B, {"port": 0, "ip": ["127.0.0.1"]})
        await asyncio.sleep(2)
        c.eq("つないだまま", (len(one.conns), len(two.conns)), (1, 0))
        t = now()
        await one.send(0x10)
        await asyncio.sleep(0.4)
        c.eq("最初のアプリの Pong", one.got(t, 0x11), [(0x11, b"")])
        t, closed = now(), True
        await one.close()
        while not two.conns and now() < t + 7:
            await asyncio.sleep(0.02)
        c.ok("新しい方へつなぐ", two.conns and two.conns[0][0] - t <= 2, [round(x - t, 1) for x, _ in two.conns])
        if two.ws is None:
            return
        await asyncio.sleep(0.6)
        await two.send(0x04, {"yawServo": {"angle": 250, "speed": 900}}, mac)
        await asyncio.sleep(1.2)
        c.near("首の命令", yaw(d.tel.last), 25, 3)
    finally:
        if not closed:
            await one.close()
        await two.close()


@item("R2", "カメラの映像を送っている間に、サーバーが21秒黙る",
      "FW hal/hal_ws_avatar.cpp:162-180,202-206; apps/app_avatar/app_avatar.cpp:216-220; apps/common/toast/toast.cpp:86-135,165-212",
      "カメラを始める → Ping も命令も送らない (21.3 秒) → Ping を再開する → 37 秒まで",
      "10 秒と 20 秒に「Heartbeat Timeout」が出て (1つ 12 秒)、間は途切れない。再開すると3つ目は出ずに消える。"
      "接続は切れず、映像も送り続ける", "最初は 9.5-12 秒。映像は 15 秒で 20 枚以上")
async def r_silent(d: Remote, c: Checks):
    d.keep = False
    try:
        await d.tel.until_state(lambda s: not s["toast"], 14)
        n, t = len(d.conns), now()
        await d.send(0x05)
        first = await d.tel.until_state(lambda s: s["toast"], 14)
        c.eq("知らせ", d.tel.state["toast"], "Heartbeat Timeout")
        c.ok("知らせまでの時間", first and 9.5 <= first - t <= 12, first and round(first - t, 1))
        await sleep_until(t + 21.3)
        d.keep = True
        await d.send(0x10)
        await sleep_until(t + 31)
        c.eq("間の知らせ", {s["toast"] for x, s in d.tel.states if first and x >= first} | {d.tel.state["toast"]}, {"Heartbeat Timeout"})
        await sleep_until(t + 37)
        c.eq("消えた後", d.tel.state["toast"], "")
        c.eq("接続の数", len(d.conns), n)
        pics = sum(t + 5 <= x <= t + 20 for x, _ in d.got(t, 0x02))
        c.ok("映像の枚数", pics >= 20, pics)
    finally:
        d.keep = True
        await d.send(0x06)


# ---------- 製品版: 会話
PACKET = b"\xfb\x03" + b"\xff\xfe" * 3   # 無音の Opus。20 ms の CELT が3つで 60 ms


async def look(a, side="right_eye"):
    """瞬きを避けて、右目の (開き, 回転)。会話中は瞬きが 0.3 秒ほどになる。"""
    t = now()
    await asyncio.sleep(0.7)
    fs = a.tel.span(t, now())
    return max(eye(f, side)["weight"] for f in fs), eye(fs[-1], side)["rotation"]


@item("A1", "3回続けて話し、サーバーが聞き取り中に気持ちを送る",
      "XZ application.cc:624-700,1019-1060; FW hal/board/stackchan_display.cc:321-401,480-530; stackchan/avatar/skins/default/eyes.cpp:86-123",
      "会話を始める → (stt、気持ち、tts start、文、tts stop) を3回。気持ちは sad、Happy (大文字)、doubtful",
      "聞き取り中に届いた気持ちは、話し始めても変わらない。大文字の Happy は知らない名前なので Neutral。聞き取りに戻ると Neutral。"
      "前の文は次の文が来るまで出たままで、聞き取った文は出ない。listen start は1回の聞き取りに1つ", "完全一致")
async def a_turns(a: Agent, c: Checks):
    t, before = await a.open(c), ""
    for i, (emotion, want) in enumerate((("sad", (70, 400)), ("Happy", (100, 0)), ("doubtful", (75, 0))), 1):
        await a.send(type="stt", text=f"質問{i}")
        await a.send(type="llm", emotion=emotion)
        await asyncio.sleep(0.4)
        c.eq(f"{i}回目の聞き取り中の文", a.tel.last["speech_text"], before)
        c.eq(f"{emotion} (聞き取り中)", await look(a), want)
        await a.send(type="tts", state="start")
        c.ok(f"{i}回目に話す", await a.reach("speaking"), a.talk)
        await asyncio.sleep(0.3)
        c.eq(f"{i}回目の話し始めの文", a.tel.last["speech_text"], before)
        before = f"答え{i}"
        await a.send(type="tts", state="sentence_start", text=before)
        await asyncio.sleep(0.3)
        c.eq(f"{emotion} (話す間)", (await look(a), a.tel.last["speech_text"]), (want, before))
        await a.send(type="tts", state="stop")
        c.ok(f"{i}回目の後の聞き取り", await a.reach("listening"), a.talk)
        await asyncio.sleep(0.4)
        c.eq(f"{i}回目の後の目", await look(a), (100, 0))
    c.eq("listen の数", [m.get("state") for m in a.got(t, "listen")], ["start"] * 4)


@item("A1", "待機中に首を動かしている本体と会話し、終える",
      "FW hal/board/stackchan_display.cc:298-319,480-555 (STANDBY 以外で動きを外し、戻ると足す); stackchan/modifiers/idle_motion.h:20-60; hal/hal.cpp:145-170; stackchan/motion/servo.cpp:39-50",
      "待機の動きを入れる → 首が動くのを確かめる → 会話を始め、途中だった動きが終わってから 10 秒 (途中で話す) → 会話を終える → 25 秒まで",
      "会話の間は首が勝手に動かず、目の横の位置も変わらない。終えるとまた動き始める", "止まる 1.5 度、動く 2 度")
async def a_idle(a: Agent, c: Checks):
    def span(t):
        fs = a.tel.span(t, now())
        return max(max(v) - min(v) for v in ([yaw(f) for f in fs], [pitch(f) for f in fs]))

    async def moves(t, limit):
        await asyncio.sleep(0.5)
        while span(t) < 2 and now() < t + limit:
            await asyncio.sleep(0.2)
        return span(t)
    if a.talk != "idle":
        await a.ws.close()
        await a.reach("idle")
    await a.tel.send(type="set_mode", mode="idle")
    await asyncio.sleep(0.2)
    try:
        v = await moves(now(), 25)
        c.ok("待機中に動く", v >= 2, round(v, 2))
        await a.open(c)
        # 始めた後も、途中だった動きは終わりまで続く (会話中は更新が 120 ms ごとなので約 6 倍ゆっくり)
        end = now() + 16
        await asyncio.sleep(3)
        while span(now() - 2) > 0.3 and now() < end:
            await asyncio.sleep(0.2)
        t = now()
        await asyncio.sleep(4)
        await a.speak("止まっています")
        await sleep_until(t + 10)
        c.ok("会話中の首", span(t) <= 1.5, round(span(t), 2))
        c.eq("会話中の目の横の位置", len({(eye(f)["x"], eye(f, "right_eye")["x"]) for f in a.tel.span(t, now())}), 1)
        await a.send(type="tts", state="stop")
        await a.reach("listening")
        await a.press()
        c.ok("会話を終える", await a.reach("idle"), a.talk)
        await asyncio.sleep(0.2)
        v = await moves(now(), 25)
        c.ok("また動く", v >= 2, round(v, 2))
    finally:
        await a.tel.send(type="set_mode", mode="manual")


@item("A1", "話している途中で、サーバーが音量を変える",
      "XZ mcp_server.cc:52-59 (最小 0); audio/audio_codec.cc SetOutputVolume; application.cc:613-622; FW hal/hal.cpp:187-197",
      "話し始める → 音声2つ → 音量 20 → 音声2つ → 音量 0 → 音声2つと1秒のリマインダー → 音量 101 → 音量 65 → 音声1つと状態",
      "音声は届いた順に、そのときの音量で鳴る。0 も受け付け、通知の音も 0。101 は断って変わらない。会話は切れない", "完全一致")
async def a_volume(a: Agent, c: Checks):
    async def play(n):
        k = len(a.tel.audio)
        for _ in range(n):
            await a.ws.send(PACKET)
        await asyncio.sleep(0.5)
        return [x[3] for x in a.tel.audio[k:]]
    await a.open(c)
    await a.speak("大きい声です")
    c.eq("前の音声の数", len(await play(2)), 2)
    c.eq("音量 20", (await a.tool("self.audio_speaker.set_volume", volume=20), await play(2)), ("true", [20, 20]))
    c.eq("音量 0", (await a.tool("self.audio_speaker.set_volume", volume=0), await play(2)), ("true", [0, 0]))
    k = len(a.tel.sounds)
    await a.tool("self.robot.create_reminder", duration_seconds=1, message="静かに")
    await a.tel.until(lambda f: f["reminder"], 3)
    await asyncio.sleep(0.4)
    c.eq("通知の音", list(zip([x[1] for x in a.tel.sounds[k:]], a.tel.loud[k:])), [("notification", 0)])
    await a.tel.send(type="dismiss_reminder")
    r = await a.tool("self.audio_speaker.set_volume", volume=101)
    c.eq("音量 101", (r, await play(1)), ((-32602, "Property 'volume': value 101 exceeds maximum 100"), [0]))
    c.eq("音量 65", (await a.tool("self.audio_speaker.set_volume", volume=65), await play(1)), ("true", [65]))
    try:
        s = json.loads(await a.tool("self.get_device_status"))["audio_speaker"]
    except (TypeError, ValueError, KeyError) as ex:
        s = repr(ex)
    c.eq("状態", s, {"volume": 65})
    c.eq("会話は続く", a.talk, "speaking")
    await a.send(type="tts", state="stop")


@item("A2", "音声を送り終えたサーバーが、鳴り終わる前に tts stop を送る",
      "XZ application.cc:215-227,636-646,1025-1045,1070-1090; audio/audio_service.h:43 (20 個までためる); FW patches/xiaozhi-esp32.patch:56-62",
      "話し始める → 60 ms の音声 15 個と tts stop をまとめて送る",
      "画面はすぐ聞き取り中になるが、listen start は音声 (0.9 秒) が鳴り終わってから1回だけ送る。15 個とも鳴る",
      "聞き取り中まで 0.5 秒以内、listen start は 0.6-2.0 秒")
async def a_drain(a: Agent, c: Checks):
    await a.open(c)
    await a.speak("さようなら")
    k, t = len(a.tel.audio), now()
    for _ in range(15):
        await a.ws.send(PACKET)
    await a.send(type="tts", state="stop")
    s = await a.tel.until_state(lambda s: s["conversation"] == "listening", 3)
    c.ok("聞き取り中になる", s and s - t <= 0.5, s and round(s - t, 2))
    await sleep_until(t + 3)
    starts = [(round(x - t, 2), m.get("state"), m.get("mode")) for x, m in a.inbox if x >= t and m.get("type") == "listen"]
    c.eq("listen の数", [x[1:] for x in starts], [("start", "auto")])
    c.ok("listen start の時刻", starts and 0.6 <= starts[0][0] <= 2.0, starts)
    c.eq("鳴った音声", [x[1] for x in a.tel.audio[k:]], [PACKET] * 15)


@item("A2", "サーバーが接続の直後に、道具の一覧を調べて使う",
      "XZ mcp_server.cc:363-440,455-560,582-627; protocols/protocol.cc:102-106; application.cc:660-664",
      "initialize → notifications/initialized → tools/list (nextCursor がなくなるまで) → 一覧にない使う人向けの道具 → id が 3.7 の呼び出し → "
      "id が文字列の呼び出し → 知らないメソッド",
      "返事はどれも session_id 付きの mcp の文。版は 2024-11-05。通知と文字列の id には答えない。一覧に出ない道具も呼べる。"
      "小数の id は切り捨てて返す", "完全一致")
async def a_mcpstart(a: Agent, c: Checks):
    t0 = await a.open(c)

    async def ask(k, method, wait=0.6, **params):
        """k に対する返事。wait 秒の間に届いた mcp の文を全部返す。"""
        t = now()
        await a.send(session_id=a.session, type="mcp", payload={"jsonrpc": "2.0", "id": k, "method": method, "params": params})
        await asyncio.sleep(wait)
        return [m["payload"] for m in a.got(t, "mcp")]
    r = await ask(1, "initialize", capabilities={}, protocolVersion="2024-11-05")
    res = (r or [{}])[0].get("result") or {}
    c.eq("initialize", (len(r), r and r[0].get("id"), res.get("protocolVersion"), res.get("capabilities"),
                        sorted(res.get("serverInfo") or {})), (1, 1, "2024-11-05", {"tools": {}}, ["name", "version"]))
    t = now()
    await a.send(type="mcp", payload={"jsonrpc": "2.0", "method": "notifications/initialized"})
    await asyncio.sleep(0.5)
    c.eq("通知への返事", a.got(t, "mcp"), [])
    names, cursor = [], ""
    for k in range(2, 12):
        r = await ask(k, "tools/list", cursor=cursor)
        res = (r or [{}])[0].get("result") or {}
        c.eq("一覧の返事", (len(r), r and r[0].get("id")), (1, k))
        names += [x["name"] for x in res.get("tools", [])]
        cursor = res.get("nextCursor", "")
        if not cursor:
            break
    c.eq("一覧の最初と最後", (names[:1], names[-1:]), (["self.get_device_status"], ["self.robot.stop_reminder"]))
    c.eq("重なりと使う人向けの道具", (len(names) - len(set(names)), "self.get_system_info" in names), (0, False))
    r = await ask(20, "tools/call", name="self.get_system_info", arguments={})
    c.ok("一覧にない道具", len(r) == 1 and "mac_address" in str(outcome(r[0])), str(r)[:120])
    r = await ask(3.7, "tools/call", name="self.robot.get_reminders", arguments={})
    c.eq("小数の id", [(x.get("id"), outcome(x)) for x in r], [(3, "[]")])
    c.eq("文字列の id", await ask("5", "tools/call", name="self.robot.get_reminders", arguments={}), [])
    r = await ask(6, "resources/list")
    c.eq("知らないメソッド", [(x.get("id"), x.get("error")) for x in r],
         [(6, {"code": -32601, "message": "Method not implemented: resources/list"})])
    c.eq("session_id", {(m.get("session_id"), tuple(sorted(m))) for m in a.got(t0, "mcp")},
         {(a.session, ("payload", "session_id", "type"))})


@item("A2", "待機中と会話中に、LED の色を変える",
      "FW hal/hal.cpp:145-170 (会話中は 1 回の更新が 120 ms); stackchan/addons/neon_light/neon_light.cpp:12-55 (1 回に 0.02 秒ずつ、全体で 0.3 秒); "
      "hal/hal_mcp.cpp:72-93",
      "待機中に赤 → 会話を始めて青 → 話している間に緑",
      "待機中は 0.3 秒ほどで変わり終わる。会話中は更新が遅いので、同じ変化に 1.8 秒ほどかかる",
      "待機 0.9 秒以内。会話中は 0.5 秒で終わらず、1.2-3.2 秒で終わる (2番目の LED で見る)")
async def a_ledslow(a: Agent, c: Checks):
    if a.talk != "idle":
        await a.ws.close()
        await a.reach("idle")
        await asyncio.sleep(0.5)

    def is_color(want):
        return lambda f: all(abs(x - y) <= 2 for x, y in zip(f["leds"][1], want))
    m = Mcp(a.dash)
    await m.call("set_led_color")
    await asyncio.sleep(1.2)
    t = now()
    await m.call("set_led_color", red=160)
    s = await a.tel.until(is_color((160, 0, 0)), 4)
    await m.http.aclose()
    c.ok("待機中の赤", s and s - t <= 0.9, s and round(s - t, 2))
    await a.open(c)
    for label, args, want in (("聞き取り中の青", {"blue": 160}, (0, 0, 160)), ("話す間の緑", {"green": 160}, (0, 160, 0))):
        t = now()
        c.eq(f"{label}の返事", await a.tool("self.robot.set_led_color", **args), "true")
        await sleep_until(t + 0.5)
        c.ok(f"{label}は 0.5 秒では途中", not is_color(want)(a.tel.last), a.tel.last["leds"][1])
        s = await a.tel.until(is_color(want), 5)
        c.ok(f"{label}が終わる時刻", s and 1.2 <= s - t <= 3.2, s and round(s - t, 2))
        await a.speak("色を変えます")
    await a.send(type="tts", state="stop")


@item("A3", "一度つながらなかった後の会話の終わり",
      "XZ application.cc:192-199,547-561,571-577,761-770,1008-1018 (前の失敗の文が残っていると待機の表示に戻さない; 消すのは DismissAlert だけで、"
      "protocols/websocket_protocol.cc からは呼ばれない); FW hal/board/stackchan_display.cc:480-530",
      "サーバーなしで画面を押す → サーバーが動き出す → 会話 → 聞き取り中に画面を押して終える → 会話 → happy で話している途中でサーバーが切る → 会話",
      "失敗の文と音が出る。その後の会話はできるが、終わると文だけが消え、1番目の LED は終わる前の色のまま点く。"
      "話している途中で切れると、喜びの目も口の動きも続く。次の会話を始めると口は閉じて Neutral に戻る", "LED は ±2")
async def a_aftererror(a: Agent, c: Checks):
    def led0():
        return tuple(a.tel.last["leds"][0])

    def near(x, y):
        return all(abs(p - q) <= 2 for p, q in zip(x, y))
    await a.press()
    await a.tel.until(lambda f: f["speech_text"], 6)
    await asyncio.sleep(0.6)
    c.ok("失敗の文", a.tel.last["speech_text"], a.tel.last["speech_text"])
    c.eq("失敗の音と状態", ([n for _, n in a.tel.sounds], a.talk), (["error"], "idle"))
    await a.serve()
    await a.open(c)
    await asyncio.sleep(0.4)
    c.ok("聞き取り中", near(led0(), (0, 50, 0)) and a.tel.last["speech_text"] == "", (led0(), a.tel.last["speech_text"]))
    await a.press()
    c.ok("終える", await a.reach("idle"), a.talk)
    await asyncio.sleep(0.8)
    c.ok("終えた後の LED", near(led0(), (0, 50, 0)), led0())
    c.eq("終えた後の文", a.tel.last["speech_text"], "")
    await a.open(c)
    await a.speak("楽しいですね")
    await a.send(type="llm", emotion="happy")
    await asyncio.sleep(0.5)
    await a.ws.close()
    c.ok("切れて待機", await a.reach("idle"), a.talk)
    await asyncio.sleep(0.6)
    t = now()
    await asyncio.sleep(2)
    c.eq("切れた後の文", {f["speech_text"] for f in a.tel.span(t, now())}, {""})
    c.ok("切れた後の LED", near(led0(), (0, 0, 50)), led0())
    c.eq("切れた後の目", eye(a.tel.last)["rotation"], 1550)
    c.ok("切れた後の口", len({eye(f, "mouth")["weight"] for f in a.tel.span(t, now())}) >= 3,
         {eye(f, "mouth")["weight"] for f in a.tel.span(t, now())})
    await a.open(c)
    await asyncio.sleep(0.5)
    t = now()
    await asyncio.sleep(1)
    c.eq("次の会話の口", {eye(f, "mouth")["weight"] for f in a.tel.span(t, now())}, {0})
    c.ok("次の会話の目と LED", eye(a.tel.last)["rotation"] == 0 and near(led0(), (0, 50, 0)), (eye(a.tel.last), led0()))


@item("A1", "話を止めさせるとサーバーが切り、すぐに押し直す",
      "FW hal/board/stackchan_display.cc:256-267 (受け付けた押下から 2 秒は無視); XZ application.cc:570-577,819-825,1008-1018,1175-1181; protocol.cc:66-73",
      "話している間に画面を押す → 0.5 秒後にサーバーが切る → 押してから 1.2 秒後にまた押す → 2.4 秒後に押す",
      "abort を1つ送り、理由は付けない。止めを頼んだだけなので切れるまで話している表示のまま。切れると待機に戻って文と LED が消える。"
      "1.2 秒後の押下は無視され、2.4 秒後の押下で新しい接続になって listen start を送る", "完全一致")
async def a_abortclose(a: Agent, c: Checks):
    await a.open(c)
    await a.speak("長いお話です")
    await sleep_until(a.pressed + 2.4)
    n, t = len(a.conns), now()
    await a.press(wait=False)
    a.pressed = t
    await sleep_until(t + 0.5)
    c.eq("止める", (a.got(t, "abort"), a.talk, a.tel.last["speech_text"]),
         ([{"session_id": a.session, "type": "abort"}], "speaking", "長いお話です"))
    await a.ws.close()
    c.ok("待機に戻る", await a.reach("idle", 1), a.talk)
    await sleep_until(t + 1.1)
    c.eq("文と LED", (a.tel.last["speech_text"], tuple(a.tel.last["leds"][0])), ("", (0, 0, 0)))
    await sleep_until(t + 1.2)
    await a.press(wait=False)
    await sleep_until(t + 2.1)
    c.eq("すぐの押下", (len(a.conns), a.talk), (n, "idle"))
    await sleep_until(t + 2.4)
    t2 = now()
    await a.press(wait=False)
    a.pressed = t2
    c.ok("次の押下", await a.reach("listening"), a.talk)
    await asyncio.sleep(0.4)
    c.eq("新しい接続", (len(a.conns), [(m.get("session_id"), m.get("state"), m.get("mode")) for m in a.got(t2, "listen")]),
         (n + 1, [(a.session, "start", "auto")]))


# ---------- 製品版: MCP
@item("M1", "リマインダーを作り、止め、断られながら、一覧を確かめる",
      "FW hal/hal_mcp.cpp:95-165; apps/common/reminder/reminder.cpp:36-60,78-86; XZ mcp_server.cc:582-612",
      "3つ作る → 時間 0 と、真偽でない繰り返しで作る → 真ん中を止める → ない番号と番号なしで止める → 空の文で作る → 一覧 → 全部止める → 作る",
      "断られた要求は番号を使わない。止めた番号も使い直さない。空の文は「Time's up!」。ない番号を止めても true。"
      "一覧は作った順の決まった書式", "完全一致")
async def m_list(m: Mcp, c: Checks):
    async def make(s, text, **more):
        return await m.call("create_reminder", duration_seconds=s, message=text, **more)
    c.eq("番号", [await make(600, "水"), await make(700, "茶", repeat=True), await make(800, "薬")], ["1", "2", "3"])
    c.eq("時間 0", await make(0, "だめ"), (-32602, "Property 'duration_seconds': value 0 is below minimum 1"))
    c.eq("真偽でない繰り返し", await make(60, "だめ", repeat=1), (-32602, "Invalid type for argument: repeat"))
    c.eq("止める", [await m.call("stop_reminder", id=2), await m.call("stop_reminder", id=99), await m.call("stop_reminder")], ["true"] * 3)
    c.eq("空の文", await make(900, "", repeat=True), "4")
    c.eq("一覧", await m.call("get_reminders"),
         '[{"id": 1, "duration_ms": 600000, "message": "水", "repeat": false}, '
         '{"id": 3, "duration_ms": 800000, "message": "薬", "repeat": false}, '
         '{"id": 4, "duration_ms": 900000, "message": "Time\'s up!", "repeat": true}]')
    for i in (4, 1, 3):
        await m.call("stop_reminder", id=i)
    c.eq("空の一覧", await m.call("get_reminders"), "[]")
    c.eq("次の番号", await make(60, "新"), "5")
    await m.call("stop_reminder", id=5)


@item("M1", "2秒ごとのリマインダーを、OK を押さずに3回鳴らす",
      "FW apps/common/reminder/reminder.cpp:54-72; hal/hal.cpp:187-197 (鳴るたびに通知を重ねる); apps/common/reminder/reminder_view.hpp:56-58",
      "2秒の繰り返しを作る → 何も押さない → 3回目の後で止める → さらに 2.5 秒待つ → OK を3回押す",
      "2、4、6 秒に音が鳴り、通知は1枚ずつ重なる。止めても出ている通知は消えない。OK 1回で1枚だけ消え、3回目でなくなる",
      "音の時刻は 0.6 秒")
async def m_stack(m: Mcp, c: Checks):
    k, t = len(m.tel.sounds), now()
    r = await m.call("create_reminder", duration_seconds=2, message="休もう", repeat=True)
    end = t + 8
    while len(m.tel.sounds) < k + 3 and now() < end:
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.4)
    c.eq("止める", await m.call("stop_reminder", id=int(r)), "true")
    await asyncio.sleep(2.5)
    got = m.tel.sounds[k:]
    c.eq("音", [n for _, n in got], ["notification"] * 3)
    c.ok("音の時刻", all(abs(x - t - 2 * i) <= 0.6 for i, (x, _) in enumerate(got, 1)), [round(x - t, 1) for x, _ in got])
    seen = [m.tel.last["reminder"]]
    for _ in range(3):
        await m.tel.send(type="dismiss_reminder")
        await asyncio.sleep(0.5)
        seen.append(m.tel.last["reminder"])
    c.eq("OK を押すたびの通知", seen, ["休もう"] * 3 + [None])


@item("M2", "ゆっくり首を回している途中で、角度のない命令と上下だけの命令を送る",
      "FW hal/hal_mcp.cpp:43-70 (省いた軸には触らない); stackchan/motion/servo.cpp:92-97,147-190; uitk の spring",
      "左右 0・上下 20 → 左右 90 を速さ 100 で → 0.3 秒後に速さ 1000 だけ → すぐ上下 50 だけを速さ 1000 で → 0.8 秒と 4 秒に見る",
      "左右の動きは遅いまま続き (0.8 秒で約 75 度)、上下だけが速く動く。最後は 90 度と 50 度", "0.8 秒の左右 55-85 度、ほかは 3 度")
async def m_axes(m: Mcp, c: Checks):
    await m.call("set_head_angles", yaw=0, pitch=20, speed=1000)
    await asyncio.sleep(1.8)
    t = now()
    await m.call("set_head_angles", yaw=90, speed=100)
    await sleep_until(t + 0.3)
    c.eq("返事", [await m.call("set_head_angles", speed=1000), await m.call("set_head_angles", pitch=50, speed=1000)], ["true"] * 2)
    await sleep_until(t + 0.8)
    f = m.tel.last
    c.ok("途中の左右", 55 <= yaw(f) <= 85, round(yaw(f), 1))
    c.near("途中の上下", pitch(f), 50, 3)
    await sleep_until(t + 4)
    f = m.tel.last
    c.near("最後の左右", yaw(f), 90, 3)
    c.near("最後の上下", pitch(f), 50, 3)
    c.ok("行き過ぎない", max(yaw(f) for f in m.tel.span(t, now())) <= 93, round(max(yaw(f) for f in m.tel.span(t, now())), 1))


@item("M2", "軽く触れ、2回なで、もう一度軽く触れる",
      "FW hal/hal_head_touch.cpp:61-105 (動かさずに離しても Release); stackchan/modifiers/head_pet.h:45-125",
      "左右 30・上下 40 を向く → 軽く触れて離す → 1 秒後になでる → 1.5 秒後にまたなでる → 2 秒後に軽く触れて離す → 7 秒後まで",
      "喜んでいないときに触れるだけでは何も起きない。喜んでいる間は触れるだけでも、元に戻るまでの3秒を数え直す。"
      "戻るのは最初になでる前の向き", "角度 3 度、戻る時刻は 2.7-3.7 秒")
async def m_tappet(m: Mcp, c: Checks):
    async def tap():
        await m.tel.send(type="touch", intensity=[0, 3, 0])
        await asyncio.sleep(0.25)
        await m.tel.send(type="touch", intensity=[0, 0, 0])
        return now()

    def happy(f):
        return eye(f)["rotation"] == 1550
    await m.call("set_head_angles", yaw=30, pitch=40, speed=900)
    await asyncio.sleep(1.8)
    t = now()
    await tap()
    await asyncio.sleep(1)
    fs = m.tel.span(t, now())
    c.ok("軽く触れる", not any(map(happy, fs)) and all(abs(yaw(f) - 30) <= 3 and abs(pitch(f) - 40) <= 3 for f in fs))
    t0 = await Agent.pet(m)
    await asyncio.sleep(1.5)
    c.ok("喜ぶ", happy(m.tel.last))
    await Agent.pet(m)
    await asyncio.sleep(2)
    t = await tap()
    end = await m.tel.until(lambda f: not happy(f), 6)
    c.ok("戻る時刻", end and 2.7 <= end - t <= 3.7, end and round(end - t, 2))
    c.ok("それまで喜ぶ", all(map(happy, m.tel.span(t0, t + 2.6))))
    await sleep_until(t + 7)
    f = m.tel.last
    c.near("最後の左右", yaw(f), 30, 3)
    c.near("最後の上下", pitch(f), 40, 3)
    c.eq("最後の目", (eye(f)["rotation"], (await look(m))[0]), (0, 100))


class Photo:
    """写真を説明するサービス役。写真を受け取り切ってから delay 秒後に答える。"""

    def __init__(self, delay):
        self.port, self.delay, self.arrived, self.answered = free_port(), delay, None, None

    async def open(self):
        self.server = await asyncio.start_server(self._client, "127.0.0.1", self.port)

    async def _client(self, r, w):
        try:
            data = b""
            while b"------ESP32_CAMERA_BOUNDARY--" not in data:
                part = await asyncio.wait_for(r.read(65536), 10)
                if not part:
                    return
                data += part
            self.arrived = now()
            await asyncio.sleep(self.delay)
            self.answered = now()
            body = '{"success":true,"message":"白い猫"}'.encode()
            w.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
            await w.drain()
        except (asyncio.TimeoutError, ConnectionError):
            pass
        finally:
            w.close()


@item("A2", "写真の説明を待つ間に、サーバーがほかの道具も使う",
      "XZ mcp_server.cc:92-117,363-385,582-640 (道具も返事も Schedule で主な処理に並ぶ); application.cc:237-244,1321-1331; "
      "FW hal/hal.cpp:145-160 (リマインダーは別の処理)",
      "写真のサービスを知らせる → 2 秒のリマインダー → take_photo → サービスが 2.5 秒考える間に、首の角度、知らない道具、tools/list を送る",
      "写真の答えが来るまでどれにも返事がなく、来た後で全部に返事が届く。その間もリマインダーは時間どおり出る", "返事は 0.05 秒、通知は 1.8-3.0 秒")
async def m_photo(a: Agent, c: Checks):
    web = Photo(2.5)
    await web.open()
    try:
        await a.open(c)

        async def ask(k, method, **params):
            await a.send(type="mcp", payload={"jsonrpc": "2.0", "id": k, "method": method, "params": params})
        await ask(1, "initialize", capabilities={"vision": {"url": f"http://127.0.0.1:{web.port}/explain", "token": "T"}})
        await asyncio.sleep(0.4)
        t0 = now()
        await a.tool("self.robot.create_reminder", duration_seconds=2, message="お茶")
        t = now()
        await ask(31, "tools/call", name="self.camera.take_photo", arguments={"question": "何が見える？"})
        while not web.arrived and now() < t + 6:
            await asyncio.sleep(0.02)
        c.ok("写真が届く", web.arrived)
        await ask(32, "tools/call", name="self.robot.get_head_angles", arguments={})
        await ask(33, "tools/call", name="self.nothing", arguments={})
        await ask(34, "tools/list")
        notice = await a.tel.until(lambda f: f["reminder"] == "お茶", 4)
        c.ok("通知の時刻", notice and 1.8 <= notice - t0 <= 3.0, notice and round(notice - t0, 2))
        await asyncio.sleep(max(0, t + 5 - now()))
        got = {m["payload"].get("id"): (x, m["payload"]) for x, m in a.inbox if x >= t and m.get("type") == "mcp"}
        c.eq("返事のあった番号", sorted(got), [31, 32, 33, 34])
        c.ok("返事は写真の答えの後", web.answered and all(x >= web.answered - 0.05 for x, _ in got.values()),
             {k: round(x - (web.answered or t), 2) for k, (x, _) in got.items()})
        c.eq("写真の答え", 31 in got and outcome(got[31][1]), '{"success":true,"message":"白い猫"}')
        c.eq("知らない道具", 33 in got and outcome(got[33][1]), (-32602, "Unknown tool: self.nothing"))
        await a.tel.send(type="dismiss_reminder")
    finally:
        web.server.close()


# ------------------------------------------------------------------ 実行
async def run_group(key, target, ready, go):
    mine = [i for i in ITEMS if i["group"] == key]
    try:
        await target.start()
    except Exception as ex:
        for i in mine:
            i["result"] = [f"起動に失敗: {ex}"]
        ready.release()
        return
    ready.release()
    await go.wait()
    for i in mine:
        c = Checks()
        try:
            await asyncio.wait_for(i["fn"](target, c), 110)
        except Exception as ex:
            c.bad.append(f"実行中の例外 {type(ex).__name__}: {ex}")
        i["result"] = c.bad


async def main():
    ready, go = asyncio.Semaphore(0), asyncio.Event()
    groups = {**{k: Emu(k.lower()) for k in ("E1", "E2", "E3", "E4")},
              "R1": Remote("r1"), "R2": Remote("r2"),
              "A1": Agent("a1"), "A2": Agent("a2"), "A3": LateAgent("a3"),
              "M1": Mcp(name="m1"), "M2": Mcp(name="m2")}
    groups = {k: v for k, v in groups.items() if any(i["group"] == k for i in ITEMS)}
    tasks = [asyncio.create_task(run_group(k, v, ready, go)) for k, v in groups.items()]
    for _ in groups:
        await ready.acquire()
    await asyncio.sleep(1.0)
    go.set()
    await asyncio.gather(*tasks)


def results() -> list[dict]:
    """compat_check.py と同じ形の結果。"""
    rows = []
    for i in ITEMS:
        bad = i["result"] if i["result"] is not None else ["実行されませんでした"]
        rows.append(dict(area=AREAS[i["fn"].__name__[0].upper()], name=i["name"], source=i["src"],
                         state="不一致" if bad else "一致", got="; ".join(bad)[:300]))
    return rows


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=ROOT, help="調べるリポジトリ (既定はこのファイルのリポジトリ)")
    ap.add_argument("--only", help="名前か組にこの文字を含む項目だけを動かす")
    ap.add_argument("--json", type=Path, help="結果を保存するファイル")
    args = ap.parse_args()
    ROOT = args.root.resolve()
    if args.only:
        ITEMS[:] = [i for i in ITEMS if args.only in i["name"] or args.only == i["group"]]
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    try:
        asyncio.run(main())
    finally:
        for p in PROCS:
            stop(p)
        TMP.cleanup()
    rows = results()
    for row in rows:
        print(f"{row['state']}: {row['name']} | {row['got']}")
    print(f"合計 {sum(row['state'] == '一致' for row in rows)}/{len(rows)}")
    if args.json:
        args.json.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
