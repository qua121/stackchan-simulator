"""続けた操作への動作の照合、その3。compat_check.py が動かす。

    uv run python evaluation/scenario_check_3.py [--json 結果.json]

3回目の達成の判定に使った項目。決まりと略号は scenario_check.py と同じ。ほかに
  PT   = StackChan/firmware/patches/xiaozhi-esp32.patch
  UI   = uitk/src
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
import zlib
from pathlib import Path

import httpx
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

ROOT = Path(__file__).resolve().parents[1]
now = time.perf_counter
LIKE_DEVICE = ["--like-device"] if os.environ.get("CHECK_LIKE_DEVICE") else []  # compat_check.py が決める
PROCS: list[subprocess.Popen] = []
TMP = tempfile.TemporaryDirectory(prefix="stackchan-check3-")


AREAS = {"E": "続けた操作3 (AI_StackChan2)", "R": "続けた操作3 (遠隔操作)",
         "A": "続けた操作3 (会話)", "M": "続けた操作3 (MCP)"}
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
                    self.audio.append((now(), base64.b64decode(m["opus"])))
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
                w.write(f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n"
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
                                      timeout=60, trust_env=False)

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


LONG = ("むかしむかし、あるところに、おじいさんとおばあさんが住んでいました。おじいさんは山へしばかりに、"
        "おばあさんは川へせんたくに行きました。おばあさんが川でせんたくをしていると、大きな桃が、"
        "どんぶらこ、どんぶらこと流れてきました。おばあさんは桃を拾い上げて、家に持ち帰りました。")


@item("E1", "役割を設定する前の本体に声で話しかけ、役割を確かめてから設定する",
      "AI2:206-216, 345, 411-459, 530-579, 1077-1096, 1173-1200",
      "初めて起動 → 画面の上を押して声で質問 → /role_get → /role_set → /chat",
      "/data.json がないと InitBuffer は空で、読み込みに失敗して文書が空になる。声の質問には「わかりません」と"
      "話し、/role_get は null だけを示す。役割を設定すると普通に答え、失敗した質問は履歴に残らない", "完全一致")
async def e_freshvoice(e: Emu, c: Checks):
    await e.tel.press("listen")
    c.ok("聞き取りを始める", await e.tel.until_state(lambda s: s["listening"], 3) is not None)
    await asyncio.sleep(0.4)
    await e.tel.send(type="user_utterance", text="やあ")
    c.ok("声の答え", await e.said("わかりません", 6), (await e.status())["last_speech"])
    r, _ = await e.get("/role_get")
    m = re.search(r"<pre>(.*)</pre>", r.text, re.S)
    c.eq("role_get の中身", m and m.group(1).strip(), "null")
    await e.role("あなたは犬です")
    r, _ = await e.get("/chat", text="次")
    c.ok("設定後の返答", "<body>はい</body>" in r.text, r.text[-60:])
    c.eq("設定後の LLM 入力", e.llm.payloads[-1:],
         [[BASE_USER, {"role": "system", "content": "あなたは犬です"}, U("次")]])


@item("E1", "引用符、改行、タグ、絵文字が入った質問と答え", "AI2:308-343, 347-409",
      "/chat (引用符、円記号、改行、タブ、タグ、絵文字入り) → 同じく記号入りの答え → もう一度 /chat",
      "質問は & の前までが LLM に届く (%26 も引数の区切りになる。Parsing.cpp)。答えは改行 (LF) だけが空白になり、CR やタグや & はそのまま HTML に"
      "入る (エスケープしない)。同じ文を話し、履歴にも置き換えた後の文が残る", "完全一致")
async def e_symbols(e: Emu, c: Checks):
    await e.role()
    q = 'He said "hi" \\ <b>\n二行目\t😀'
    e.llm.reply = lambda m: e.llm.good('1行目\n<b>太字</b>&amp;\r\n"引用" 😀')
    want = '1行目 <b>太字</b>&amp;\r "引用" 😀'
    r, _ = await e.get("/chat", text=q + "&後ろは届かない")
    body = r.content.decode()
    c.ok("返答の本文", f"<body>{want}</body>" in body, body[-90:])
    c.eq("LLM に届いた質問", e.llm.payloads[-1][-1:], [U(q)])
    c.ok("話す文", await e.said(want), (await e.status())["last_speech"])
    e.llm.reply = lambda m: e.llm.good("はい")
    await e.get("/chat", text="次")
    c.eq("次の履歴", talk_only(e.llm.payloads[-1]), [U(q), A(want), U("次")])


@item("E1", "PUT、DELETE、末尾のスラッシュ、大文字の経路で呼ぶ", "AI2:231-245, 1059-1075",
      "表情 2 の状態から PUT /role_set → DELETE /nothing?a=あ&a=2 → GET /face/ → GET /Face?expression=1",
      "どれも 404 のページ。GET 以外の方法はすべて POST と表示し、同じ名前の引数も順に全部並べる。"
      "本文のない PUT と DELETE では、前の要求の引数が残る (Parsing.cpp)。"
      "経路は完全一致なので表情は変わらない", "本文は部分一致")
async def e_methods(e: Emu, c: Checks):
    await e.role()
    await e.get("/face", expression="2")
    for method, url, uri, shown, args in (
            ("PUT", "/role_set?x=1", "/role_set", "POST", [("expression", "2")]),
            ("DELETE", "/nothing?a=%E3%81%82&a=2", "/nothing", "POST", [("expression", "2")]),
            ("GET", "/nothing?a=%E3%81%82&a=2", "/nothing", "GET", [("a", "あ"), ("a", "2")]),
            ("GET", "/face/", "/face/", "GET", []),
            ("GET", "/Face?expression=1", "/Face", "GET", [("expression", "1")])):
        r = await e.http.request(method, url)
        want = (f"<body>File Not Found\n\nURI: {uri}\nMethod: {shown}\nArguments: {len(args)}\n"
                + "".join(f" {k}: {v}\n" for k, v in args) + "</body>")
        c.eq(f"{method} {uri} の状態", r.status_code, 404)
        c.ok(f"{method} {uri} の本文: 期待 {want!r}", want in r.text, r.text[-120:])
    await asyncio.sleep(0.2)
    c.eq("表情", e.tel.last["expression"], 2)
    await e.get("/face", expression="0")


@item("E1", "引数の書き方が崩れた表情の指定", "AI2:581-595",
      "/face に expression=1&expression=5、%32、+4、Expression=5、expression=5、99999999999、0x3 を順に送る",
      "同じ名前は最初の値、%32 は 2、+ は空白なので 4。名前の大文字違いは引数なしと同じで 0。"
      "大きすぎる数は範囲外で変化なし。0x3 は先頭の 0 だけ読む。応答は常に 200 OK", "完全一致")
async def e_args(e: Emu, c: Checks):
    await e.role()
    await e.get("/face", expression="3")
    for q, want in (("expression=1&expression=5", 1), ("expression=%32", 2), ("expression=+4", 4),
                    ("Expression=5", 0), ("expression=5", 5), ("expression=99999999999", 5),
                    ("expression=0x3", 0)):
        r = await e.http.get("/face?" + q)
        await asyncio.sleep(0.15)
        c.eq(q, (r.status_code, r.text, e.tel.last["expression"]), (200, "OK", want))


@item("E1", "長すぎる役割を設定する",
      "AI2:203-216 (DynamicJsonDocument chat_doc(1024*10)), 530-579; platformio.ini:30,58 (ArduinoJson 6)",
      "/role_set (9000 バイト) → /role_set (12000 バイト) → /role_get → /chat → 短い /role_set → /chat",
      "10240 バイトの領域に入る役割は使える。入らない役割は内容が null になり、応答、/role_get、"
      "LLM への入力のどれにも null で現れる。短い役割を設定し直すと元に戻る", "完全一致")
async def e_longrole(e: Emu, c: Checks):
    ok = "猫" * 3000
    r = await e.role(ok)
    c.eq("9000 バイト", ((pre_json(r.text) or {}).get("messages") or [{}])[-1], {"role": "system", "content": ok})
    r = await e.role("犬" * 4000)
    want = [BASE_USER, {"role": "system", "content": None}]

    def short(m):
        return [{k: (v[:10] + "…" if isinstance(v, str) and len(v) > 10 else v) for k, v in x.items()} for x in m or []]
    c.eq("12000 バイトの応答", short((pre_json(r.text) or {}).get("messages")), want)
    c.eq("role_get", short((pre_json((await e.get("/role_get"))[0].text) or {}).get("messages")), want)
    await e.get("/chat", text="名前は")
    c.eq("LLM 入力", short((e.llm.payloads or [[]])[-1]), want + [U("名前は")])
    await e.role("短い役割")
    await e.get("/chat", text="名前は")
    c.eq("設定し直した後", short((e.llm.payloads or [[]])[-1]),
         [BASE_USER, {"role": "system", "content": "短い役割"}, U("名前は")])


@item("E2", "答えを話している間に役割を変える", "AI2:347-409, 530-566, 1302-1328",
      "/chat → 返答が届いたらすぐ /role_set → 応答後に /role_get → /chat",
      "/role_set は話し終わってから処理される。履歴は消え、直前の質問と返答は /role_get にも"
      "次の LLM 入力にも出ない", "順序は 0.2 秒")
async def e_rolespeak(e: Emu, c: Checks):
    await e.role("前の役割")
    e.llm.reply = lambda m: e.llm.good("これは少し長めの答えなので、話すのに何秒かかかります。")
    await e.get("/chat", text="問1")
    s = now()
    r = await e.http.post("/role_set", content="新しい役割".encode(), headers={"Content-Type": "text/plain"})
    t = now()
    talk = [x for x, f in e.tel.frames if s <= x <= t and f["speaking"]]
    c.ok("間に答えを話す", bool(talk))
    c.ok("話した後に応答する", talk and t >= talk[-1] - 0.2, talk and round(t - talk[-1], 2))
    base = [BASE_USER, {"role": "system", "content": "新しい役割"}]
    c.eq("role_set の応答", (pre_json(r.text) or {}).get("messages"), base)
    c.eq("role_get", (pre_json((await e.get("/role_get"))[0].text) or {}).get("messages"), base)
    e.llm.reply = lambda m: e.llm.good("はい")
    await e.get("/chat", text="問2")
    c.eq("次の LLM 入力", e.llm.payloads[-1], base + [U("問2")])


@item("E2", "首を正面に固定したまま、声で話しかける", "AI2:705-735, 1173-1192, 1238-1246",
      "画面の中央を押す → 1.5 秒待つ → 画面の上を押して声で質問 → 答えを話す間と後の首を見る → 中央を押す",
      "声の会話の前の固定を覚えていて元に戻すので、会話の後も固定は続き、首は正面のまま。"
      "もう一度中央を押すと解ける", "首 1.5 度")
async def e_fixedvoice(e: Emu, c: Checks):
    await e.role()
    await e.tel.press("head")
    c.ok("固定", await e.tel.until_state(lambda s: s["head_fixed"], 2) is not None)
    await asyncio.sleep(1.5)
    a = now()
    await e.tel.press("listen")
    c.ok("聞き取りを始める", await e.tel.until_state(lambda s: s["listening"], 3) is not None)
    await asyncio.sleep(0.4)
    e.llm.reply = lambda m: e.llm.good("前を向いたままお答えしますね。")
    await e.tel.send(type="user_utterance", text="こっちを見て")
    c.ok("答えを話す", await e.said("前を向いたままお答えしますね。", 6), (await e.status())["last_speech"])
    c.eq("話す間も固定", e.tel.state["head_fixed"], True)
    await e.silent()
    await asyncio.sleep(2.5)
    c.eq("会話の後も固定", e.tel.state["head_fixed"], True)
    worst = max(abs(math.degrees(f["pan"])) for f in e.tel.span(a, now()))
    c.ok("ずっと正面", worst <= 1.5, round(worst, 1))
    await e.tel.press("head")
    await asyncio.sleep(0.4)
    c.eq("固定が解ける", e.tel.state["head_fixed"], False)


@item("E2", "聞き取りの途中に /chat が届き、画面の中央も押される",
      "AI2:411-459, 1173-1200, 1211-1328 (聞き取り中は loop が止まる)",
      "画面の上を押す → 0.6 秒後に中央を押し、/chat を送る → 1.5 秒後に声の質問",
      "聞き取り中のタップは失われ、首は固定されない。/chat は声の答えを話し終わってから処理され、"
      "\"busy\" にはならず、声の質問と答えが履歴に付く", "順序は 0.2 秒")
async def e_listenchat(e: Emu, c: Checks):
    await e.role()
    e.llm.reply = lambda m: e.llm.good("答" + m[-1]["content"][-1])
    await e.tel.press("listen")
    c.ok("聞き取りを始める", await e.tel.until_state(lambda s: s["listening"], 3) is not None)
    t0 = now()
    await asyncio.sleep(0.6)
    await e.tel.press("head")
    chat = asyncio.create_task(e.get("/chat", text="問2"))
    await sleep_until(t0 + 1.5)
    c.eq("聞き取り中は LLM を呼ばない", (len(e.llm.payloads), chat.done(), e.tel.state["listening"]), (0, False, True))
    await e.tel.send(type="user_utterance", text="問1")
    r, _ = await chat
    c.ok("chat の返答", "<body>答2</body>" in r.text, r.text[-60:])
    c.eq("LLM の回数", len(e.llm.payloads), 2)
    if len(e.llm.payloads) == 2:
        c.eq("声の質問", talk_only(e.llm.payloads[0]), [U("問1")])
        c.eq("chat の履歴", talk_only(e.llm.payloads[1]), [U("問1"), A("答1"), U("問2")])
        talk = [t for t, f in e.tel.frames if t0 <= t <= e.llm.times[1] and f["speaking"]]
        c.ok("声の答えを話してから呼ぶ", talk and e.llm.times[1] >= talk[-1] - 0.2)
    c.eq("首は固定されない", e.tel.state["head_fixed"], False)
    if e.tel.state["head_fixed"]:
        await e.tel.press("head")


@item("E2", "長い話の途中で電池残量のボタンを押す", "AI2:1126-1144, 1165-1171, 1249-1326; WebVoiceVoxTTS.cpp:223-243",
      "/speech (20 秒ほどの長文) → 2 秒後に画面の右 (42%) を押す → 話し終わるまで → 3 秒待つ",
      "話の途中でもボタンは効き、長文は途中で終わって「バッテリーのレベルは42％です。」と話す。"
      "長文の続きには戻らず、終わると Neutral", "電池の文は押してから 4 秒以内")
async def e_cut(e: Emu, c: Checks):
    await e.role()
    await e.tel.send(type="set_battery", level=42, charging=False)
    await e.get("/speech", say=LONG)
    c.ok("話し始める", await e.tel.until(lambda f: f["speaking"], 3) is not None)
    await asyncio.sleep(2)
    c.eq("まだ長文を話す", ((await e.status())["last_speech"] == LONG, e.tel.last["speaking"]), (True, True))
    await e.tel.press("battery")
    want = "バッテリーのレベルは42％です。"
    c.ok("電池の文に替わる", await e.said(want, 4), (await e.status())["last_speech"][:20])
    await e.silent()
    t = now()
    await asyncio.sleep(3)
    fs = e.tel.span(t, now())
    c.eq("続きに戻らない", (any(f["speaking"] for f in fs), {f["expression"] for f in fs}), (False, {0}))
    c.eq("最後の文", (await e.status())["last_speech"], want)


@item("E2", "表情を変えたまま設定を続け、その後で話す", "AI2:227-261, 471-501, 530-632, 1312-1320",
      "/face?expression=4 → /setting、/role_set、/role_get、/apikey_set、/ → /speech → 話し終わるまで",
      "設定や確認では表情は変わらず Sad のまま。話すと Happy になり、終わると Neutral "
      "(前の Sad には戻らない)", "完全一致")
async def e_keepface(e: Emu, c: Checks):
    await e.role()
    await e.get("/face", expression="4")
    text = {"Content-Type": "text/plain"}
    for name, req in (
            ("/setting", e.http.get("/setting?volume=100&led=on&speaker=5")),
            ("/role_set", e.http.post("/role_set", content=b"x", headers=text)),
            ("/role_get", e.http.get("/role_get")),
            ("/apikey_set", e.http.post("/apikey_set", data={"openai": "dummy"})),
            ("/", e.http.get("/"))):
        r = await req
        await asyncio.sleep(0.12)
        c.eq(f"{name} の後", (r.status_code, e.tel.last["expression"]), (200, 4))
    await e.get("/speech", say="こんにちは")
    c.ok("話し始める", await e.tel.until(lambda f: f["speaking"], 3) is not None)
    await asyncio.sleep(0.3)
    c.eq("話す間", e.tel.last["expression"], 1)
    await e.silent()
    c.eq("話した後", e.tel.last["expression"], 0)


@item("E3", "LLM の答えに 40 秒かかる", "AI2:263-306 (setTimeout 65000), 308-343, 705-735",
      "/chat (LLM は 40 秒後に答える)",
      "65 秒までは待つので、時間切れにならず答えが返る。待つ間はずっと Doubt と「考え中…」で、"
      "首の待機の動きは続く。LLM を呼ぶのは1回だけ", "返答は 39.5-44 秒")
async def e_slow(e: Emu, c: Checks):
    await e.role()
    e.llm.reply = lambda m: e.llm.good("お待たせしました", 40)
    t0 = now()
    r, t = await e.get("/chat", text="難しい質問")
    c.ok("返答", "<body>お待たせしました</body>" in r.text, r.text[-60:])
    c.near("かかった時間", t - t0, 41.7, 2.3)
    fs = e.tel.span(t0 + 0.5, t0 + 39.5)
    c.eq("待つ間の顔", {(f["expression"], f["speech_text"]) for f in fs}, {(3, "考え中…")})
    pans = [math.degrees(f["pan"]) for f in fs] or [0]
    c.ok("首は動き続ける", max(pans) - min(pans) >= 3, round(max(pans) - min(pans), 1))
    c.eq("LLM の回数", len(e.llm.payloads), 1)


@item("E3", "LLM が答えを分割して (chunked) 少しずつ返す", "AI2:283-292, 317-332",
      "/chat (Transfer-Encoding: chunked、0.6 秒おきに4つ、文字の途中でも切る、答えの先頭に改行2つ)",
      "全部を受け取ってから読む。先頭の改行2つは空白2つになり、本文にも話す文にも残る", "完全一致")
async def e_chunked(e: Emu, c: Checks):
    await e.role()
    e.llm.chunks = 4
    e.llm.reply = lambda m: e.llm.good("\n\nこんにちは、元気です")
    want = "  こんにちは、元気です"
    try:
        r, _ = await e.get("/chat", text="元気")
    finally:
        e.llm.chunks = 0
    c.ok("返答", f"<body>{want}</body>" in r.text, r.text[-60:])
    c.ok("話す文", await e.said(want), (await e.status())["last_speech"])
    await e.get("/chat", text="次")
    c.eq("履歴", talk_only(e.llm.payloads[-1])[1:2], [A(want)])


@item("E3", "声の質問で LLM が失敗し、/chat でやり直す", "AI2:308-343, 411-459, 1173-1200, 1302-1320",
      "画面の上を押して声で質問 (LLM は 429 と JSON) → 話し終わったら /chat",
      "考え中 (Doubt) の後、Sad で「わかりません」を約1秒出し、同じ文を Happy で話す。429 の本文は使わない。"
      "/chat には声の質問と「わかりません」が履歴に付く", "表示は 0.7-1.6 秒")
async def e_voicefail(e: Emu, c: Checks):
    await e.role()
    e.llm.reply = lambda m: (429, e.llm.good("混雑中")[1], 0.6)
    await e.tel.press("listen")
    c.ok("聞き取りを始める", await e.tel.until_state(lambda s: s["listening"], 3) is not None)
    await asyncio.sleep(0.4)
    t0 = now()
    await e.tel.send(type="user_utterance", text="問1")
    c.ok("話す文", await e.said("わかりません", 6), (await e.status())["last_speech"])
    await asyncio.sleep(0.2)
    c.eq("話す間の表情", e.tel.last["expression"], 1)
    seen = [(t, f["expression"], f["speech_text"]) for t, f in e.tel.frames if t >= t0]
    c.ok("考え中", any(x[1:] == (3, "考え中…") for x in seen))
    sad = [t for t, x, s in seen if (x, s) == (4, "わかりません")]
    c.near("失敗の表示時間", sad[-1] - sad[0] if sad else None, 1.15, 0.45)
    await e.silent()
    e.llm.reply = lambda m: e.llm.good("直った")
    r, _ = await e.get("/chat", text="問2")
    c.ok("やり直しの返答", "<body>直った</body>" in r.text, r.text[-60:])
    c.eq("履歴", talk_only(e.llm.payloads[-1]), [U("問1"), A("わかりません"), U("問2")])


@item("E3", "首の固定と独り言を始めてから電源を入れ直す", "AI2:705, 507-566, 1077-1098, 1118-1121",
      "/role_set → 中央を押して首を固定 → 左を押して独り言 → /face?expression=5 → 再起動 → 1秒後に確認 → 左を押す",
      "首の固定、独り言、表情は保存されず、再起動後はどれも初期状態。役割だけが残る。"
      "左を押すと「独り言始めます。」から始まる", "完全一致")
async def e_reset(e: Emu, c: Checks):
    await e.role("あなたは船長です")
    await e.tel.press("head")
    c.ok("固定", await e.tel.until_state(lambda s: s["head_fixed"], 2) is not None)
    await e.tel.press("monologue")
    c.ok("独り言を始める", await e.said("独り言始めます。"), (await e.status())["last_speech"])
    await e.silent()
    await e.get("/face", expression="5")
    await asyncio.sleep(0.3)
    c.eq("再起動前", (e.tel.state["head_fixed"], e.tel.state["monologue"], e.tel.last["expression"]), (True, True, 5))
    await e.reboot()
    await asyncio.sleep(1)
    c.eq("再起動後", (e.tel.state["head_fixed"], e.tel.state["monologue"], e.tel.last["expression"],
                      e.tel.last["speech_text"]), (False, False, 0, ""))
    c.eq("役割", (pre_json((await e.get("/role_get"))[0].text) or {}).get("messages"),
         [BASE_USER, {"role": "system", "content": "あなたは船長です"}])
    await e.tel.press("monologue")
    c.ok("また始まる", await e.said("独り言始めます。"), (await e.status())["last_speech"])
    await e.silent()


@item("E4", "独り言の間に電池残量を聞き、その後の聞き取りに失敗する",
      "AI2:1126-1163, 1173-1178, 1194-1208, 1215-1223",
      "画面の左を押す → 話し終わったら右を押す → 話し終わったら上を押し、空の文 → 72 秒待つ",
      "電池残量を話しても独り言は続く。聞き取りを始めた時点で独り言は止まり、失敗しても戻らない。"
      "だから 72 秒待っても LLM を呼ばず、何も話さない", "完全一致")
async def e_monofail(e: Emu, c: Checks):
    await e.role()
    await e.tel.send(type="set_battery", level=9, charging=False)
    await e.tel.press("monologue")
    c.ok("始める文", await e.said("独り言始めます。"), (await e.status())["last_speech"])
    await e.silent()
    await e.tel.press("battery")
    c.ok("電池の文", await e.said("バッテリーのレベルは9％です。"), (await e.status())["last_speech"])
    await e.silent()
    c.eq("電池の後も続く", e.tel.state["monologue"], True)
    await e.tel.press("listen")
    c.ok("聞き取りを始める", await e.tel.until_state(lambda s: s["listening"], 3) is not None)
    await asyncio.sleep(0.4)
    await e.tel.send(type="user_utterance", text="")
    await asyncio.sleep(3)
    c.eq("失敗の後は止まる", e.tel.state["monologue"], False)
    t = now()
    await asyncio.sleep(72)
    c.eq("LLM を呼ばない", len(e.llm.payloads), 0)
    c.eq("何も話さない", any(f["speaking"] for f in e.tel.span(t, now())), False)


# ------------------------------------------------------------------ 製品版: 遠隔操作
class Remote:
    """遠隔操作サーバー役。本体 (シミュレータ) が接続してくる。"""

    def __init__(self, name):
        self.name, self.port, self.dash = name, free_port(), free_port()
        self.ws, self.conns, self.inbox, self.keep = None, [], [], True

    async def start(self):
        async def handler(ws):
            self.ws = ws
            self.conns.append(now())
            try:
                async for m in ws:
                    self.inbox.append((now(), m))
            except Exception:
                pass
        self.server = await serve(handler, "127.0.0.1", self.port)
        launch("run_web_dashboard.py", self.name, "--port", self.dash, "--profile", "m5stack",
               "--server-url", f"http://127.0.0.1:{self.port}")
        self.tel = Telemetry(self.dash)
        await self.tel.start()
        end = now() + 15
        while not self.conns and now() < end:
            await asyncio.sleep(0.1)
        if not self.conns:
            raise RuntimeError("遠隔操作サーバーに接続してきません")
        self.pinger = asyncio.create_task(self._ping())
        await asyncio.sleep(0.5)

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


def rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def led_eq(c, label, f, left, right):
    l, r = leds(f)
    ok = all(all(abs(a - b) <= 2 for a, b in zip(x, rgb(w))) for s, w in ((l, left), (r, right)) for x in s)
    c.ok(f"{label}: 期待 {left}/{right}", ok, (sorted(l), sorted(r)))


def kf(ms, y, p, left, right, eyes=100, mouth=0, speed=600):
    e = {"x": 0, "y": 0, "rotation": 0, "weight": eyes, "size": 0}
    return {"leftEye": e, "rightEye": e, "mouth": {**e, "weight": mouth},
            "yawServo": {"angle": y * 10, "speed": speed}, "pitchServo": {"angle": p * 10, "speed": speed},
            "leftRgbColor": left, "rightRgbColor": right, "durationMs": ms}


def call_of(d):
    k = d.tel.state["call"]
    return k and (k["caller"], k["accepted"])


@item("R1", "通話中にメッセージが届き、相手が先に切る",
      "FW apps/app_avatar/app_avatar.cpp:27-43,140-203; stackchan/modifiers/timed.h:66-126",
      "着信 → 出る → 0.5 秒後にメッセージ「I(改行)LOVE(タブ)it」→ 3 秒後に相手が切る → 6.5 秒後に「lovely hit」",
      "通話中もメッセージは出る。改行やタブも単語の区切りで、大文字でも love で2秒喜ぶ。相手が切ると"
      "吹き出しは6秒を待たずに消える。lovely や hit では喜ばない", "目の回転は完全一致")
async def r_callmsg(d: Remote, c: Checks):
    await d.neutral()
    await d.send(0x09, "Aki")
    await asyncio.sleep(0.4)
    await d.tel.press("accept")
    await asyncio.sleep(0.5)
    c.eq("通話中", call_of(d), ("Aki", True))
    t0 = now()
    await d.send(0x07, {"name": "Ken", "content": "I\nLOVE\tit"})
    await sleep_until(t0 + 1)
    f = d.tel.last
    c.eq("文と目", (f["speech_text"], eye(f).get("rotation")), ("Ken says: I\nLOVE\tit", 1550))
    await sleep_until(t0 + 2.7)
    f = d.tel.last
    c.eq("2秒後の文と目", (f["speech_text"], eye(f).get("rotation")), ("Ken says: I\nLOVE\tit", 0))
    await sleep_until(t0 + 3)
    await d.send(0x0C)
    await asyncio.sleep(0.4)
    c.eq("切れた後", (call_of(d), d.tel.last["speech_text"]), (None, ""))
    await sleep_until(t0 + 6.5)
    await d.send(0x07, {"name": "Ken", "content": "lovely hit"})
    t = now()
    await asyncio.sleep(1)
    c.eq("次の文", d.tel.last["speech_text"], "Ken says: lovely hit")
    c.eq("喜ばない", {eye(f).get("rotation") for f in d.tel.span(t + 0.1, now())}, {0})
    await sleep_until(t + 6.5)


@item("R1", "ダンスの途中に電話がかかってきて断る",
      "FW apps/app_avatar/app_avatar.cpp:126-163,205-214; animation/animation.cpp:12-34,70-95; hal/hal_ws_avatar.cpp:97-109",
      "3場面のダンス (1.4 秒ずつ) → 0.5 秒に着信 → 1.9 秒に本体で断る → 終わるまで",
      "着信中もダンスは止まらず、首と LED は次の場面に進む。断ると 0x0A を1回だけ送り、ダンスは"
      "最後まで続いて最後の姿勢で残る", "角度 3 度、LED ±2")
async def r_dancecall(d: Remote, c: Checks):
    await d.neutral()
    t0 = now()
    await d.send(0x14, [kf(1400, 25, 40, "#400000", "#004000", 60, 10, 800), kf(1400, -25, 20, "#000040", "#404000", 80, 30, 800),
                        kf(1400, 10, 60, "#404040", "#101010", 90, 50, 800)])
    await sleep_until(t0 + 0.5)
    await d.send(0x09, "Mei")

    def scene(label, y, p, left, right):
        f = d.tel.last
        c.near(f"{label}の左右", yaw(f), y, 3)
        c.near(f"{label}の上下", pitch(f), p, 3)
        led_eq(c, f"{label}のLED", f, left, right)
    await sleep_until(t0 + 1.2)
    c.eq("着信", call_of(d), ("Mei", False))
    scene("場面1", 25, 40, "#400000", "#004000")
    await sleep_until(t0 + 1.9)
    c.eq("まだ着信中", call_of(d), ("Mei", False))
    await d.tel.press("decline")
    await sleep_until(t0 + 2.6)
    c.eq("断った後", call_of(d), None)
    scene("場面2", -25, 20, "#000040", "#404000")
    await sleep_until(t0 + 4.9)
    scene("終わった後", 10, 60, "#404040", "#101010")
    c.eq("最後の目と口", (eye(d.tel.last).get("weight"), eye(d.tel.last, "mouth").get("weight")), (90, 50))
    c.eq("送った応答", [m for t, m in d.inbox if t >= t0 and isinstance(m, bytes) and m[0] in (0x0A, 0x0B, 0x0C)],
         [b"\x0a\0\0\0\0"])


@item("R1", "場面の時間を書き忘れ、色の書き方も間違えたダンス",
      "FW stackchan/json/json_helper.cpp:198-226; animation/animation.h (durationMs = 0); animation/animation.cpp:70-95; "
      "UI core/color/color.cpp:23-37",
      "LED を赤にするダンス → 3場面のダンス (時間なし、文字列の \"1500\"、時間なし) → 0.8 秒後と 2 秒後に見る",
      "時間がない場面と文字列の時間は 0 なので、一瞬で最後の場面まで進み、その姿勢で残る。色は # と"
      "6桁の形だけ有効で、「300000」や「#3F0」は黒になる", "角度 2.5 度、LED ±2")
async def r_noduration(d: Remote, c: Checks):
    await d.neutral()
    await d.send(0x14, [kf(600, 0, 30, "#500000", "#500000")])
    await asyncio.sleep(1)
    led_eq(c, "はじめのLED", d.tel.last, "#500000", "#500000")
    a, b, z = (kf(0, 40, 60, "#005000", "#005000", 20, 80), kf(0, -40, 60, "#000050", "#000050", 40, 60),
               kf(0, 20, 45, "300000", "#3F0", 70, 25))
    del a["durationMs"], z["durationMs"]
    b["durationMs"] = "1500"
    t0 = now()
    await d.send(0x14, [a, b, z])
    for t in (0.8, 2.0):
        await sleep_until(t0 + t)
        f = d.tel.last
        c.near(f"{t}秒の左右", yaw(f), 20, 2.5)
        c.near(f"{t}秒の上下", pitch(f), 45, 2.5)
        c.eq(f"{t}秒の目と口", (eye(f).get("weight"), eye(f, "mouth").get("weight")), (70, 25))
        led_eq(c, f"{t}秒のLED", f, "#000000", "#000000")


@item("R2", "カメラの開始と停止を重ねて送る", "FW hal/hal_ws_avatar.cpp:176-179,222-233,464-467,545-552",
      "開始していないのに停止 → 開始を2回 → 3秒 → 停止を2回 → 1.5秒",
      "重なっても毎回、決まった文を返す。2回開始しても映像の間隔は変わらず (0.35 秒おき)、1回の停止で止まる",
      "間隔 0.28-0.55 秒")
async def r_camera(d: Remote, c: Checks):
    def texts(since):
        return [m for t, m in d.inbox if t >= since and isinstance(m, str)]
    t = now()
    await d.send(0x06)
    await asyncio.sleep(0.6)
    c.eq("停止だけ", (texts(t), len(d.got(t, 0x02))), (["camera stream stopped"], 0))
    t = now()
    await d.send(0x05)
    await d.send(0x05)
    await asyncio.sleep(3)
    c.eq("開始2回の文", texts(t), ["camera stream started"] * 2)
    pics = d.got(t, 0x02)
    gap = (pics[-1][0] - pics[0][0]) / (len(pics) - 1) if len(pics) > 2 else None
    c.ok("映像の間隔", gap and 0.28 <= gap <= 0.55, gap)
    c.ok("映像の形", pics and all(int.from_bytes(m[1:5], "big") == len(m) - 5 and m[5:7] == b"\xff\xd8" for _, m in pics))
    t = now()
    await d.send(0x06)
    await d.send(0x06)
    await asyncio.sleep(0.6)
    c.eq("停止2回の文", texts(t), ["camera stream stopped"] * 2)
    t = now()
    await asyncio.sleep(1.5)
    c.eq("停止後の映像", len(d.got(t, 0x02)), 0)


@item("R2", "呼び出し中にサーバーとの接続が切れる",
      "FW hal/hal_ws_avatar.cpp:97-122,142-145,413-416,500-515,554-566; apps/app_avatar/app_avatar.cpp:126-185",
      "着信 → 切断 (6 秒以上つないだ後) → つなぎ直し後に出る → 相手が切る → 着信 → すぐ切断 → "
      "切れている間に断る → つなぎ直し",
      "切れても着信の画面は残り、つなぎ直した接続に「出る」(0x0B) を送る。切れている間に断ると画面は閉じるが、"
      "0x0A は送られず、つなぎ直した後にも送られない", "2回目のつなぎ直しは前の接続から 4.5-7 秒")
async def r_ringdrop(d: Remote, c: Checks):
    async def again(n, timeout):
        end = now() + timeout
        while len(d.conns) == n and now() < end:
            await asyncio.sleep(0.02)
        return len(d.conns) > n

    def answers(since):
        return [m for t, m in d.inbox if t >= since and isinstance(m, bytes) and m[0] in (0x0A, 0x0B, 0x0C)]
    await sleep_until(d.conns[-1] + 6)
    await d.send(0x09, "Aki")
    await asyncio.sleep(0.4)
    c.eq("着信", call_of(d), ("Aki", False))
    n = len(d.conns)
    await d.ws.close()
    if not await again(n, 8):
        c.ok("つなぎ直す", False)
        return
    await asyncio.sleep(0.4)
    c.eq("つなぎ直した後も着信中", call_of(d), ("Aki", False))
    t = now()
    await d.tel.press("accept")
    await asyncio.sleep(0.4)
    c.eq("出る", (call_of(d), answers(t)), (("Aki", True), [b"\x0b\0\0\0\0"]))
    await d.send(0x0C)
    await asyncio.sleep(0.4)
    await d.send(0x09, "Ken")
    await asyncio.sleep(0.3)
    c.eq("次の着信", call_of(d), ("Ken", False))
    n, t1 = len(d.conns), d.conns[-1]
    t = now()
    await d.ws.close()
    await asyncio.sleep(0.6)
    c.eq("切れている間も着信中", (call_of(d), len(d.conns)), (("Ken", False), n))
    await d.tel.press("decline")
    await asyncio.sleep(0.4)
    c.eq("断った後", call_of(d), None)
    c.ok("つなぎ直す", await again(n, 8) and 4.5 <= d.conns[-1] - t1 <= 7, round(d.conns[-1] - t1, 1))
    await asyncio.sleep(1)
    c.eq("断ったことは送らない", answers(t), [])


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


@item("R2", "アプリと直接つながり、切れて、また直接つながる",
      "FW hal/hal_ws_avatar.cpp:376-411,447-460,578-583; hal/utils/local_network/local_network_protocol.h:125-198,369-420; "
      "hal/utils/local_network/local_avatar_client.cpp:94-166,186-235",
      "カメラ開始 → 知らせ (空の住所、余分な項目入り) → 直接の接続で首の命令 (別の本体宛て、自分宛て) → "
      "サーバーからも首の命令 → アプリが落ちる → アプリが戻る → カメラ停止",
      "映像は直接つながる間はアプリにだけ届き、切れるとサーバーに戻る。戻ったアプリには知らせなしで"
      "2秒おきの試みでつなぎ直す。別の本体宛ての命令は無視し、サーバーの命令も効き続ける",
      "角度 2.5 度、つなぎ直しは 3 秒以内")
async def r_lan(d: Remote, c: Checks):
    app = Lan()
    await app.open()
    m = Mcp(d.dash)
    info = str(outcome(await m.rpc("tools/call", {"name": "self.get_system_info", "arguments": {}})))
    found = re.search(r"mac_address\W+((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})", info)
    mac = found.group(1).replace(":", "").upper().encode() if found else b"0" * 12
    other = b"AABBCCDDEEFF"
    remote_pics = lambda a, b: sum(a <= t <= b for t, _ in d.got(a, 0x02))
    try:
        await d.neutral()
        await d.send(0x05)
        t = now()
        await asyncio.sleep(1.5)
        c.ok("はじめはサーバーへ映像", remote_pics(t, now()) >= 2, remote_pics(t, now()))
        await d.send(0x1B, {"path": "/ws", "ver": [1, {"a": None}], "ip": ["", "127.0.0.1"], "port": app.port})
        t = now()
        while not app.conns and now() < t + 3:
            await asyncio.sleep(0.02)
        if not app.conns:
            c.ok("アプリにつなぐ", False)
            return
        c.eq("経路", app.conns[0][1], "/ws")
        await asyncio.sleep(0.8)
        t = now()
        await app.send(0x04, {"yawServo": {"angle": 500, "speed": 800}}, other)
        await asyncio.sleep(0.8)
        c.near("別の本体宛て", yaw(d.tel.last), 0, 2.5)
        await app.send(0x04, {"yawServo": {"angle": 350, "speed": 800}}, mac)
        await asyncio.sleep(1)
        c.near("自分宛て", yaw(d.tel.last), 35, 2.5)
        await d.send(0x04, {"yawServo": {"angle": -300, "speed": 800}})
        await asyncio.sleep(1)
        c.near("サーバーの命令", yaw(d.tel.last), -30, 2.5)
        c.ok("映像はアプリへ", app.pics(t, now()) >= 4, app.pics(t, now()))
        c.eq("サーバーへの映像", remote_pics(t, now()), 0)
        await app.close()
        t = now() + 0.6
        await asyncio.sleep(2.6)
        c.ok("切れたらサーバーへ映像", remote_pics(t, now()) >= 3, remote_pics(t, now()))
        n = len(app.conns)
        await app.open()
        t = now()
        while len(app.conns) == n and now() < t + 6:
            await asyncio.sleep(0.02)
        c.ok("つなぎ直す", len(app.conns) > n and app.conns[-1][0] - t <= 3, len(app.conns) - n)
        await asyncio.sleep(0.6)
        t = now()
        await asyncio.sleep(1.5)
        c.ok("またアプリへ映像", app.pics(t, now()) >= 2 and remote_pics(t, now()) == 0,
             (app.pics(t, now()), remote_pics(t, now())))
    finally:
        await d.send(0x06)
        await asyncio.sleep(0.3)
        await app.close()
        await m.http.aclose()


# ------------------------------------------------------------------ 製品版: 会話サーバー (xiaozhi)
class Agent:
    """会話サーバー役。本体は画面を押したときに接続してくる。"""

    def __init__(self, name, listening=True):
        self.name, self.port, self.dash, self.listening = name, free_port(), free_port(), listening
        self.url = f"ws://127.0.0.1:{self.port}/xiaozhi/v1/"
        self.ws, self.conns, self.closed, self.inbox = None, [], [], []
        self.pressed = 0.0
        self.voice = []           # 本体が送ってきた音声
        self.hello = None         # 挨拶の返事 (None なら普通の返事)
        self.hello_delay = 0      # 挨拶を返すまでの秒数
        self.slam = False         # 挨拶を返さずに閉じる

    @property
    def session(self):
        return f"s{len(self.conns)}"

    async def _handler(self, ws):
        self.ws = ws
        self.conns.append(now())
        try:
            async for m in ws:
                if isinstance(m, bytes):
                    self.voice.append((now(), m))
                    continue
                m = json.loads(m)
                self.inbox.append((now(), m))
                if m.get("type") == "hello":
                    if self.slam:
                        await ws.close()
                        break
                    await asyncio.sleep(self.hello_delay)
                    await ws.send(json.dumps(self.hello or {
                        "type": "hello", "transport": "websocket", "session_id": self.session,
                        "audio_params": {"format": "opus", "sample_rate": 24000, "channels": 1,
                                         "frame_duration": 60}}))
        except Exception:
            pass
        self.closed.append(now())

    async def serve(self):
        self.server = await serve(self._handler, "127.0.0.1", self.port)

    async def start(self):
        if self.listening:
            await self.serve()
        launch("run_web_dashboard.py", self.name, "--port", self.dash, "--profile", "m5stack",
               "--chat-url", self.url)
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


@item("A1", "なでている途中に、サーバーが表情を変える",
      "FW stackchan/modifiers/head_pet.h:40-107; hal/hal_head_touch.cpp:61-104; hal/board/stackchan_display.cc:269-273,321-379; "
      "stackchan/avatar/skins/default/eyes.cpp:87-124",
      "聞き取り中に頭を後ろへなでて離す → 1.2 秒後に emotion=angry → 離してから 4 秒後",
      "会話中でもなでると Happy になりハートが出る。サーバーの angry はすぐ反映される。離して3秒たつと、"
      "なでる前の Neutral に戻り、サーバーの angry は残らない", "左目の回転は完全一致")
async def a_pet(a: Agent, c: Checks):
    await a.open(c)
    await asyncio.sleep(0.4)
    for zones in ([3, 0, 0], [0, 3, 0], [0, 0, 3]):
        await a.tel.send(type="touch", intensity=zones)
        await asyncio.sleep(0.2)
    await a.tel.send(type="touch", intensity=[0, 0, 0])
    t0 = now()
    await asyncio.sleep(0.5)
    f = a.tel.last
    c.eq("なでた後", (a.talk, eye(f).get("rotation")), ("listening", 1550))
    c.ok("ハート", (f["avatar"]["decorations"] or {}).get("heart") is not None, f["avatar"]["decorations"])
    await sleep_until(t0 + 1.2)
    await a.send(type="llm", emotion="angry")
    for t, want in ((1.8, 450), (2.6, 450), (4.0, 0)):
        await sleep_until(t0 + t)
        c.eq(f"{t}秒の左目", eye(a.tel.last).get("rotation"), want)
    c.eq("会話は続く", a.talk, "listening")


@item("A1", "話し始める前に、音声、文、tts stop が届く",
      "XZ application.cc:554-558,619-654,1046-1055; PT (OnIncomingAudio)",
      "聞き取り中に 音声、sentence_start、tts stop → tts start → 音声 → マイクの音 → tts stop → マイクの音",
      "聞き取り中に届いた音声は鳴らさない。文は出すが聞き取りのまま。聞き取り中の tts stop は無視し、listen も"
      "送り直さない。話し始めてからの音声だけを鳴らし、話す間のマイクの音は送らない", "完全一致")
async def a_early(a: Agent, c: Checks):
    t = await a.open(c)
    quiet = lambda n: b"\x58" + bytes([n]) * 20

    async def mic(n):
        await a.tel.send(type="mic_audio", opus=base64.b64encode(quiet(n)).decode())
        await asyncio.sleep(0.3)
    await a.ws.send(quiet(1))
    await a.send(type="tts", state="sentence_start", text="先に届いた文")
    await a.send(type="tts", state="stop")
    await asyncio.sleep(0.5)
    c.eq("聞き取り中", (a.talk, a.tel.last["speech_text"]), ("listening", "先に届いた文"))
    c.eq("listen は最初の1回", len(a.got(t, "listen")), 1)
    await mic(2)
    await a.send(type="tts", state="start")
    c.ok("話す", await a.reach("speaking"), a.talk)
    await asyncio.sleep(0.2)
    await a.ws.send(quiet(3))
    await mic(4)
    await a.send(type="tts", state="stop")
    c.ok("聞き取りに戻る", await a.reach("listening"), a.talk)
    await asyncio.sleep(0.6)
    await mic(5)
    c.eq("鳴らした音声", [x[1] for x in a.tel.audio if x[0] >= t], [quiet(3)])
    c.eq("送ったマイクの音", [m[1] for x, m in a.voice if x >= t and len(m) == 21], [2, 5])
    c.eq("listen は2回", len(a.got(t, "listen")), 2)


@item("A1", "会話中にツールで首を大きく動かす",
      "FW hal/hal.cpp:145-160 (待機中でないと1回の更新に 100ms 多くかかる); stackchan/motion/servo.cpp:38-50 (1回に進む時間は 20ms 固定)",
      "聞き取り中に 左右 -30 度へ速く → 4 秒後に 左右 60 度へ speed 150 → 1.5、3、10 秒後の角度",
      "会話中は首の更新が約 0.12 秒おきで、動きは待機中のおよそ6分の1の速さになる。1.5 秒後はまだ途中"
      "(約 1 度)、3 秒後に約 34 度、10 秒後には着いている", "1.5 秒 -14〜20 度、3 秒 15〜48 度、到着 2 度")
async def a_slowhead(a: Agent, c: Checks):
    await a.open(c)

    async def move(i, **args):
        await a.send(type="mcp", payload={"jsonrpc": "2.0", "id": i, "method": "tools/call",
                                          "params": {"name": "self.robot.set_head_angles", "arguments": args}})
    await move(1, yaw=-30, pitch=30, speed=1000)
    await asyncio.sleep(4)
    c.near("はじめ", yaw(a.tel.last), -30, 2)
    t0 = now()
    await move(2, yaw=60, speed=150)
    for t, y, tol in ((1.5, 3, 17), (3, 31.5, 16.5), (10, 60, 2)):
        await sleep_until(t0 + t)
        c.near(f"{t}秒後", yaw(a.tel.last), y, tol)
    c.eq("返事", [outcome(m["payload"]) for m in a.got(t0, "mcp")], ["true"])


@item("A1", "サーバーの挨拶を待つ間に、もう一度画面を押す",
      "XZ application.cc:183-238,780-842,1007-1045,1071-1089; protocols/websocket_protocol.cc:74-77,182-197; "
      "FW hal/board/stackchan_display.cc:256-267",
      "画面を押す → サーバーは 3.6 秒後に挨拶を返す → その間の 2.6 秒に、もう一度押す → もう一度押して会話を始める",
      "2回目は挨拶を待つ間は効かず、つながった直後に「聞き取り中に押した」ものとして処理される。"
      "listen start を1回送ってすぐ接続を閉じ、待機に戻る。次に押すと普通に始まる", "閉じるのは挨拶から 1.5 秒以内")
async def a_impatient(a: Agent, c: Checks):
    if a.talk != "idle":
        await a.ws.close()
        await a.reach("idle")
    a.hello_delay = 3.6
    try:
        n, k = len(a.conns), len(a.closed)
        await a.press()
        t0 = now()
        await sleep_until(t0 + 2.6)
        c.eq("待つ間", (a.talk, len(a.conns)), ("connecting", n + 1))
        await a.press()
        await sleep_until(t0 + 3.3)
        c.eq("押しても待つ", (a.talk, len(a.closed)), ("connecting", k))
        await sleep_until(t0 + 5.3)
        c.eq("つながった後に閉じる", (a.talk, len(a.closed), len(a.conns)), ("idle", k + 1, n + 1))
        c.eq("送った listen", [m.get("state") for m in a.got(t0, "listen")], ["start"])
    finally:
        a.hello_delay = 0
    await a.open(c)
    c.eq("次は始まる", (a.talk, len(a.conns)), ("listening", n + 2))


@item("A1", "サーバーが会話中に眠い表情を送る",
      "FW hal/board/stackchan_display.cc:348-365,498-569 (is_sleeping_ は戻らない); XZ application.cc:619-654,1007-1055; "
      "stackchan/avatar/skins/default/eyes.cpp:118-120",
      "ツールで上下 40 度 → emotion=sleepy → 5秒後に答えを話す → 終える → もう一度、普通の答えを話して終える",
      "「Zzz…」と眠い目 (開き 35) になり、首をゆっくり下げる。話し始めると文は消え、答えの文は出る。"
      "一度眠い表情になると、その後は状態が変わるたびに文が消えるので、答えの文は聞き取り中に残らない",
      "5秒後の上下 20 度以下")
async def a_sleepy(a: Agent, c: Checks):
    await a.open(c)
    await a.send(type="mcp", payload={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "self.robot.set_head_angles", "arguments": {"pitch": 40, "speed": 1000}}})
    await asyncio.sleep(3.5)
    c.near("はじめの上下", pitch(a.tel.last), 40, 3)
    await a.send(type="llm", emotion="sleepy")
    e = await a.face()
    c.eq("眠い顔", (a.tel.last["speech_text"], e[0]), ("Zzz…", 35))
    await asyncio.sleep(4.4)
    c.ok("首を下げる", pitch(a.tel.last) <= 20, round(pitch(a.tel.last), 1))
    await a.send(type="tts", state="start")
    c.ok("話す", await a.reach("speaking"), a.talk)
    await asyncio.sleep(0.3)
    c.eq("話し始めの文", a.tel.last["speech_text"], "")
    for text in ("おやすみなさい", "おはよう"):
        await a.speak(text)
        c.eq("話す間の文", a.tel.last["speech_text"], text)
        await a.send(type="tts", state="stop")
        c.ok("聞き取りに戻る", await a.reach("listening"), a.talk)
        await asyncio.sleep(0.4)
        c.eq(f"「{text}」の後の文", a.tel.last["speech_text"], "")
        c.eq("聞き取り中の目", (await a.face())[0], 100)


@item("A2", "session_id も audio_params もない挨拶を返すサーバー",
      "XZ protocols/websocket_protocol.cc:225-255; protocols/protocol.cc:66-106; application.cc:815-819",
      "1回目の挨拶は type と transport だけ → 話の途中で押す、ツールを呼ぶ → つなぎ直して session_id=abc → "
      "つなぎ直して、また session_id なし",
      "session_id がなくても会話は始まり、空の文字列を付けて送る。一度もらった session_id は、次の挨拶に"
      "なければ前の値を使い続ける", "完全一致")
async def a_nosession(a: Agent, c: Checks):
    try:
        for i, (extra, want) in enumerate((({}, ""), ({"session_id": "abc"}, "abc"), ({}, "abc")), 1):
            a.hello = {"type": "hello", "transport": "websocket", **extra}
            t = await a.open(c)
            c.eq(f"{i}回目の listen", a.got(t, "listen"),
                 [{"session_id": want, "type": "listen", "state": "start", "mode": "auto"}])
            if i == 1:
                await a.speak("こたえ")
                await a.send(type="mcp", payload={"jsonrpc": "2.0", "id": 5, "method": "nothing"})
                await a.press()
                await asyncio.sleep(0.5)
                c.eq("abort", a.got(t, "abort"), [{"session_id": "", "type": "abort"}])
                c.eq("mcp", a.got(t, "mcp"), [{"session_id": "", "type": "mcp", "payload": {
                    "jsonrpc": "2.0", "id": 5, "error": {"code": -32601, "message": "Method not implemented: nothing"}}}])
    finally:
        a.hello = None


@item("A2", "サーバーが挨拶を返さずに接続を閉じる",
      "XZ protocols/websocket_protocol.cc:161-190; application.cc:187-197,265-272,570-577,752-762,822-839,1007-1018",
      "画面を押す → サーバーは本体の挨拶を受け取ってすぐ切断 → 14 秒観察 → 普通のサーバーに戻して押す",
      "切断に気付いても挨拶を 10 秒待ち、その間は接続中のまま。時間切れの知らせは、たまっていた切断の処理が"
      "続けて消すので、待機に戻った後の文は空。押せばまた始まる", "待機に戻るのは 9.5-12 秒")
async def a_slam(a: Agent, c: Checks):
    if a.talk != "idle":
        await a.ws.close()
        await a.reach("idle")
    a.slam = True
    try:
        n = len(a.conns)
        await a.press()
        t0 = now()
        await sleep_until(t0 + 8.5)
        c.eq("待つ間", (a.talk, a.tel.last["speech_text"], len(a.conns)), ("connecting", "", n + 1))
        t = await a.tel.until_state(lambda s: s["conversation"] == "idle", 6)
        c.ok("待機に戻る時刻", t is not None and 9.5 <= t - t0 <= 12, t and round(t - t0, 1))
        await asyncio.sleep(0.8)
        c.eq("戻った後", (a.talk, a.tel.last["speech_text"], len(a.conns)), ("idle", "", n + 1))
    finally:
        a.slam = False
    await a.open(c)


@item("A2", "サーバーが会話中に再起動を命じる",
      "XZ application.cc:682-692,1192-1206",
      "話している間 (LED を付けた状態) に command=sing → command=reboot → 待つ → 画面を押す",
      "知らない命令は無視する。reboot で接続を閉じて再起動し、文、LED は消えて待機に戻る。自分からはつながず、"
      "起動後に押すと会話が始まる", "閉じるのは 2 秒以内、起動は 30 秒以内")
async def a_reboot(a: Agent, c: Checks):
    await a.open(c)
    await a.send(type="mcp", payload={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "self.robot.set_led_color", "arguments": {"red": 100}}})
    await a.speak("再起動します")
    k, n = len(a.closed), len(a.conns)
    await a.send(type="system", command="sing")
    await asyncio.sleep(1)
    c.eq("知らない命令", (a.talk, a.tel.last["speech_text"], len(a.closed)), ("speaking", "再起動します", k))
    await a.send(type="system", command="reboot")
    await asyncio.sleep(2)
    c.eq("接続を閉じる", len(a.closed), k + 1)
    await asyncio.sleep(3)
    c.eq("自分からはつながない", len(a.conns), n)
    end = now() + 25
    while a.talk != "listening" and now() < end:
        L = a.tel.last["leds"]
        text = a.tel.last["speech_text"]
        await a.press()
        await a.reach("listening", 1.5)
    c.eq("起動後に始まる", (a.talk, len(a.conns)), ("listening", n + 1))
    c.eq("起動後の文と LED", (text, [list(x) for x in L]), ("", [[0, 0, 0]] * 12))


# ------------------------------------------------------------------ 製品版: MCP
class Mcp:
    def __init__(self, dash=0):
        self.dash, self.n, self.session = dash or free_port(), 0, None
        self.http = httpx.AsyncClient(timeout=15, trust_env=False)

    async def start(self):
        launch("run_web_dashboard.py", "mcp", "--port", self.dash, "--profile", "m5stack")
        self.tel = Telemetry(self.dash)
        await self.tel.start()
        self.init = await self.rpc("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "check", "version": "1"}})
        await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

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


class Web:
    """画像や、写真の説明サービスの代わり。routes[経路] = (status, 種類, 本文)。"""

    def __init__(self):
        self.port, self.routes, self.seen = free_port(), {}, []

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    async def start(self):
        self.server = await asyncio.start_server(self._client, "127.0.0.1", self.port)

    async def _client(self, r, w):
        try:
            head = (await r.readuntil(b"\r\n\r\n")).decode("latin1")
            body = b""
            m = re.search(r"content-length:\s*(\d+)", head, re.I)
            if re.search(r"transfer-encoding:\s*chunked", head, re.I):
                while True:
                    n = int((await r.readline()).split(b";")[0], 16)
                    body += await r.readexactly(n)
                    await r.readexactly(2)
                    if n == 0:
                        break
            elif m:
                body = await r.readexactly(int(m.group(1)))
            self.seen.append((head, body))
            status, kind, data = self.routes.get(head.split()[1], (404, "text/plain", b"none"))
            w.write(f"HTTP/1.1 {status} X\r\nContent-Type: {kind}\r\nContent-Length: {len(data)}\r\n"
                    "Connection: close\r\n\r\n".encode() + data)
            await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ValueError):
            pass
        finally:
            w.close()


def png(width, height, color):
    def part(kind, data):
        return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(kind + data).to_bytes(4, "big")
    raw = (b"\0" + bytes(color) * width) * height
    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", width.to_bytes(4, "big") + height.to_bytes(4, "big") + b"\x08\x02\0\0\0")
            + part(b"IDAT", zlib.compress(raw)) + part(b"IEND", b""))


@item("M", "2つのリマインダーの通知が重なる",
      "FW apps/common/reminder/reminder.cpp:54-73; reminder_view.hpp:21-68; hal/hal.cpp:189-197",
      "1秒の「薬」と2秒の「お茶」を作る → 4秒後に一覧 → OK → OK",
      "通知は消さなければ残り、後の通知が前の通知の上に重なる。OK を押すと上の1つだけが消え、"
      "下の「薬」が見える。もう一度押すと何もなくなる", "お茶に替わるのは 1.7-2.8 秒")
async def m_stack(m: Mcp, c: Checks):
    t0 = now()
    await m.call("create_reminder", duration_seconds=1, message="薬")
    await m.call("create_reminder", duration_seconds=2, message="お茶")
    await m.tel.until(lambda f: f["reminder"], 3)
    c.eq("最初の通知", m.tel.last["reminder"], "薬")
    t = await m.tel.until(lambda f: f["reminder"] == "お茶", 3)
    c.ok("次の通知が上に出る", t and 1.7 <= t - t0 <= 2.8, t and round(t - t0, 2))
    await sleep_until(t0 + 4)
    c.eq("一覧と通知", (await m.call("get_reminders"), m.tel.last["reminder"]), ("[]", "お茶"))
    await m.tel.send(type="dismiss_reminder")
    await asyncio.sleep(0.4)
    c.eq("1回目の OK", m.tel.last["reminder"], "薬")
    await m.tel.send(type="dismiss_reminder")
    await asyncio.sleep(0.4)
    c.eq("2回目の OK", m.tel.last["reminder"], None)


@item("M", "画像の表示に失敗し、その後に続けて2枚出す",
      "XZ mcp_server.cc:265-312,500-503,617-624; FW hal/board/stackchan_display.cc:417-444",
      "preview_image に 404 の URL、画像でないファイル、つながらない URL → PNG → 3.5 秒後に別の PNG",
      "失敗は -32603 と決まった文で返り、画面には何も出ない。2枚目を出すと表示時間は6秒に戻るので、"
      "1枚目から 7.5 秒後もまだ見え、約 9.5 秒後に消える", "消える時刻 9.2-10.6 秒")
async def m_preview(m: Mcp, c: Checks):
    web = Web()
    await web.start()
    web.routes = {"/a.png": (200, "image/png", png(160, 120, (200, 0, 0))),
                  "/b.png": (200, "image/png", png(80, 60, (0, 0, 200))),
                  "/page": (200, "image/png", b"<html>not an image</html>")}

    async def show(url):
        return outcome(await m.rpc("tools/call", {"name": "self.screen.preview_image", "arguments": {"url": url}}))
    c.eq("404", await show(web.url("/none")), (-32603, "Unexpected status code: 404"))
    c.eq("画像でない", await show(web.url("/page")), (-32603, "Downloaded image is invalid: " + web.url("/page")))
    dead = f"http://127.0.0.1:{free_port()}/x.png"
    r = await show(dead)
    c.ok("つながらない", r[0] == -32603 and str(r[1]).startswith(f"Failed to open URL: {dead} ("), r)
    c.eq("何も出ない", m.tel.state["preview_shown"], False)
    t0 = now()
    c.eq("1枚目", await show(web.url("/a.png")), "true")
    await asyncio.sleep(0.4)
    c.eq("1枚目を出す", m.tel.state["preview_shown"], True)
    await sleep_until(t0 + 3.5)
    c.eq("2枚目", await show(web.url("/b.png")), "true")
    await sleep_until(t0 + 7.5)
    c.eq("7.5 秒後", m.tel.state["preview_shown"], True)
    t = await m.tel.until_state(lambda s: not s["preview_shown"], 5)
    c.ok("消える時刻", t and 9.2 <= t - t0 <= 10.6, t and round(t - t0, 1))
    web.server.close()


@item("M", "写真の説明サービスが失敗する、認証の要らないサービスに替える",
      "XZ mcp_server.cc:363-380,417-423; boards/common/esp_video.cc:415-418,945-1099; PT (EspVideo::Explain)",
      "initialize で宛先と認証の文字列を渡す → 500 → 空の返事 → つながらない宛先 → 宛先だけの initialize → 成功",
      "失敗ごとに決まった文を -32603 で返す。宛先だけを渡すと前の認証の文字列は消え、Authorization を付けない。"
      "成功すると返事の本文をそのまま文字列で返す", "完全一致")
async def m_photo(m: Mcp, c: Checks):
    web = Web()
    await web.start()
    answer = '{"text": "机の上に\\n犬がいます"}'
    web.routes = {"/bad": (500, "text/plain", b"oops"), "/empty": (200, "application/json", b""),
                  "/ok": (200, "application/json", answer.encode())}

    async def vision(**v):
        await m.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {"vision": v},
                                   "clientInfo": {"name": "check", "version": "1"}})

    async def photo(question="何が見えますか？"):
        return outcome(await m.rpc("tools/call", {"name": "self.camera.take_photo", "arguments": {"question": question}}))
    for path, want in (("/bad", "Failed to upload photo"), ("/empty", "Empty image service response")):
        await vision(url=web.url(path), token="secret")
        c.eq(path, await photo(), (-32603, want))
    c.ok("認証の文字列", len(web.seen) >= 2 and all(
        re.search(r"^authorization: Bearer secret\r?$", h, re.I | re.M) for h, _ in web.seen), [h for h, _ in web.seen])
    await vision(url=f"http://127.0.0.1:{free_port()}/x", token="secret")
    c.eq("つながらない", await photo(), (-32603, "Failed to connect to explain URL"))
    await vision(url=web.url("/ok"))
    c.eq("成功", await photo("これは\"何\"？"), answer)
    head, body = web.seen[-1] if web.seen else ("", b"")
    c.ok("認証なし", "authorization:" not in head.lower(), head)
    c.ok("質問と写真", 'name="question"\r\n\r\nこれは"何"？\r\n'.encode() in body and b"\xff\xd8\xff" in body, body[:200])
    web.server.close()


@item("M", "本体を続けて振り、目を回す間にツールで首を動かす",
      "FW stackchan/modifiers/imu.h:33-120; idle_motion.h:67-72; hal/hal_mcp.cpp:52-70",
      "左 50 度を向く → 振る → 2.5 秒後にもう一度振る → 3 秒後に set_head_angles(yaw=40) → 終わるまで",
      "振ると首は正面 (左右 0 度、上下 3 度) へ戻り、目が渦巻きになる。目を回す時間は最後に振ってから4秒なので、"
      "最初から約 6.5 秒続く。その間もツールは効き、首は 40 度へ動いてそのまま残る", "角度 2.5 度、終わりは 6.2-7.3 秒")
async def m_shake(m: Mcp, c: Checks):
    def dizzy(f):
        return ((f.get("avatar") or {}).get("decorations") or {}).get("dizzy") is not None
    await m.call("set_head_angles", yaw=50, pitch=45, speed=800)
    await asyncio.sleep(1.2)
    t0 = now()
    await m.tel.send(type="shake")
    await sleep_until(t0 + 2.4)
    f = m.tel.last
    c.eq("目を回す", (dizzy(f), eye(f, "mouth").get("weight")), (True, 65))
    c.near("左右", yaw(f), 0, 2.5)
    c.near("上下", pitch(f), 3, 2.5)
    await m.tel.send(type="shake")
    await sleep_until(t0 + 3)
    c.eq("首を動かす", await m.call("set_head_angles", yaw=40, speed=600), "true")
    await sleep_until(t0 + 5.5)
    c.near("動いた後の左右", yaw(m.tel.last), 40, 2.5)
    c.eq("まだ目を回す", dizzy(m.tel.last), True)
    t = await m.tel.until(lambda f: not dizzy(f), 4)
    c.ok("終わる時刻", t and 6.2 <= t - t0 <= 7.3, t and round(t - t0, 2))
    c.near("終わったときの左右", yaw(m.tel.last), 40, 2.5)
    await asyncio.sleep(0.3)
    c.eq("終わった後の口", eye(m.tel.last, "mouth").get("weight"), 0)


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
    groups = {"E1": Emu("e1"), "E2": Emu("e2"), "E3": Emu("e3"), "E4": Emu("e4"),
              "R1": Remote("r1"), "R2": Remote("r2"),
              "A1": Agent("a1"), "A2": Agent("a2"), "M": Mcp()}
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
        rows.append(dict(area=AREAS[i["group"][0]], name=i["name"], source=i["src"],
                         state="不一致" if bad else "一致", got="; ".join(bad)[:300]))
    return rows


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", type=Path, help="結果を保存するファイル")
    args = ap.parse_args()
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
