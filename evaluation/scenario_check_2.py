"""続けた操作への動作の照合、その2。compat_check.py が動かす。

    uv run python evaluation/scenario_check_2.py [--json 結果.json]

2回目の達成の判定に使った項目。決まりと略号は scenario_check.py と同じ。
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

ROOT = Path(__file__).resolve().parents[1]
now = time.perf_counter
LIKE_DEVICE = ["--like-device"] if os.environ.get("CHECK_LIKE_DEVICE") else []  # compat_check.py が決める
PROCS: list[subprocess.Popen] = []
TMP = tempfile.TemporaryDirectory(prefix="stackchan-check2-")


AREAS = {"E": "続けた操作2 (AI_StackChan2)", "R": "続けた操作2 (遠隔操作)",
         "A": "続けた操作2 (会話)", "M": "続けた操作2 (MCP)"}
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


@item("E1", "役割を一度も設定していない本体に話しかける",
      "AI2:201, 345, 347-409, 530-566, 1077-1096",
      "初めて起動 → /role_get → /chat → 空の /role_set → /chat",
      "/data.json がないと InitBuffer は空のままで、/chat は messages のない要求を送る。LLM は断るので"
      "「わかりません」。空の役割でも一度設定すれば答えられる。/role_get は最初から初期の JSON を返す",
      "本文は部分一致、JSON は完全一致")
async def e_first(e: Emu, c: Checks):
    empty = {"model": "gpt-4o-mini", "messages": [BASE_USER]}
    c.eq("最初の role_get", pre_json((await e.get("/role_get"))[0].text), empty)
    e.llm.reply = lambda m: e.llm.good("はい")
    r, _ = await e.get("/chat", text="こんにちは")
    c.ok("役割なしの返答", "<body>わかりません</body>" in r.text, r.text[-80:])
    await e.role("")
    r, _ = await e.get("/chat", text="こんにちは")
    c.ok("設定後の返答", "<body>はい</body>" in r.text, r.text[-80:])
    c.eq("設定後のLLM入力", e.llm.payloads[-1:], [[BASE_USER, U("こんにちは")]])


@item("E1", "質問が空、または text を付け忘れた会話", "AI2:347-390",
      "/role_set → /chat?text= → /chat (引数なし) → /chat?text=次",
      "空の質問もそのまま LLM に送って答える。空の質問も履歴に残る", "完全一致")
async def e_blank(e: Emu, c: Checks):
    await e.role()
    e.llm.reply = lambda m: e.llm.good(f"答{len(e.llm.payloads)}")
    r, _ = await e.get("/chat", text="")
    c.ok("空の質問の返答", r.status_code == 200 and "<body>答1</body>" in r.text, r.text[-60:])
    r, _ = await e.get("/chat")
    c.ok("引数なしの返答", r.status_code == 200 and "<body>答2</body>" in r.text, r.text[-60:])
    await e.get("/chat", text="次")
    got = [m for m in (e.llm.payloads or [[]])[-1] if m["role"] != "system"]
    c.eq("3回目の履歴", got, [BASE_USER, U(""), A("答1"), U(""), A("答2"), U("次")])


@item("E1", "LLM が 200 で、文のない答えを返す", "AI2:308-343, 347-409, 1302",
      "/chat (LLM は 200 で {\"error\":...}) → /chat (content が null) → /chat (正常)",
      "JSON として読めるので「エラーです」にはならない。本文は空、何も話さず、表情は Neutral。"
      "空の返答も履歴に残る", "無言は 1.5 秒間見る")
async def e_nocontent(e: Emu, c: Checks):
    await e.role()
    seq = iter([(200, '{"error":{"message":"quota"}}', 0.1), e.llm.good(None)])
    e.llm.reply = lambda m: next(seq, None) or e.llm.good("直った")
    for q in ("一", "二"):
        r, t = await e.get("/chat", text=q)
        c.ok(f"{q}: 本文は空", r.status_code == 200 and "<body></body>" in r.text, r.text[-80:])
        await sleep_until(t + 1.5)
        fs = e.tel.span(t + 0.1, t + 1.5)
        c.eq(f"{q}: 話さない", any(f["speaking"] for f in fs), False)
        c.eq(f"{q}: 表情と文", {(f["expression"], f["speech_text"]) for f in fs}, {(0, "")})
    r, _ = await e.get("/chat", text="三")
    c.ok("次の返答", "<body>直った</body>" in r.text, r.text[-80:])
    c.eq("履歴", talk_only(e.llm.payloads[-1]), [U("一"), A(""), U("二"), A(""), U("三")])


@item("E1", "LLM の応答が長すぎる", "AI2:317-327 (DynamicJsonDocument doc(2000)); platformio.ini:30,58 (ArduinoJson 6)",
      "/chat (3000 バイトの答え) → /chat (短い答えに 2700 バイトの推論文が付く) → /chat (短い答え)",
      "読み取り用の領域は 2000 バイトなので、超えると「エラーです」と答えて話す。短い答えは普通に返る",
      "本文は部分一致")
async def e_long(e: Emu, c: Checks):
    await e.role()
    seq = iter([e.llm.good("あ" * 1000), e.llm.good("短い答え", reasoning_content="考" * 900)])
    e.llm.reply = lambda m: next(seq, None) or e.llm.good("短い答え")
    for q, want in (("長く", "エラーです"), ("推論付き", "エラーです"), ("短く", "短い答え")):
        r, _ = await e.get("/chat", text=q)
        c.ok(f"{q}: {want}", f"<body>{want}</body>" in r.text, r.text[-60:])
        c.ok(f"{q}: 話す文", await e.said(want), (await e.status())["last_speech"][:30])
        if want not in r.text:   # 長い答えを話し続けて後の項目を遅らせない
            break


@item("E1", "LLM が 201 を返す、途中で切断する", "AI2:263-306, 336-341",
      "/chat (201 と正しい JSON) → /chat (応答せずに切断) → /chat (正常)",
      "200 と 301 以外は本文を読まないので「わかりません」。切断も同じ。次の質問には普通に答え、"
      "2つの失敗も履歴に残る", "本文は部分一致")
async def e_status(e: Emu, c: Checks):
    await e.role()
    ok = e.llm.good("作りました")[1]
    e.llm.reply = lambda m: {"一": (201, ok, 0.1), "二": (0, "", 0.2)}.get(
        m[-1]["content"]) or e.llm.good("直った")
    for q, want in (("一", "わかりません"), ("二", "わかりません"), ("三", "直った")):
        r, _ = await e.get("/chat", text=q)
        c.ok(f"{q}: {want}", r.status_code == 200 and f"<body>{want}</body>" in r.text, r.text[-60:])
    c.eq("履歴", talk_only(e.llm.payloads[-1]),
         [U("一"), A("わかりません"), U("二"), A("わかりません"), U("三")])


@item("E2", "アプリが役割を JSON の配列で送る", "AI2:526-566",
      "/role_set (Content-Type: application/json, 本文は役割の配列と改行) → /chat → /role_get",
      "JSON として解釈せず、本文の文字列全体が1つの system の内容になる。LLM にも同じ文字列が届く",
      "完全一致")
async def e_jsonrole(e: Emu, c: Checks):
    await e.role()
    body = '[{"role": "system", "content": "あなたは猫"},\n {"role": "user", "content": "やあ"}]\n'
    r = await e.http.post("/role_set", content=body.encode(), headers={"Content-Type": "application/json"})
    base = [BASE_USER, {"role": "system", "content": body}]
    c.eq("role_set の応答", pre_json(r.text), {"model": "gpt-4o-mini", "messages": base})
    await e.get("/chat", text="名前は")
    c.eq("LLM 入力", e.llm.payloads[-1:], [base + [U("名前は")]])
    c.eq("role_get", (pre_json((await e.get("/role_get"))[0].text) or {}).get("messages"),
         base + [U("名前は")])


@item("E2", "アプリの会話の続きを、声で話しかける", "AI2:36-40, 411-459, 1173-1200",
      "/chat → 話し終わったら画面の上を押す → 声で質問 → /chat",
      "声の会話と /chat は同じ履歴を使う。声の質問には直前の /chat の質問と返答が、"
      "次の /chat には声の質問と返答が付く。声の答えも話す", "完全一致")
async def e_voice(e: Emu, c: Checks):
    await e.role()
    e.llm.reply = lambda m: e.llm.good("答" + m[-1]["content"][-1])
    await e.get("/chat", text="問1")
    await e.silent()
    await e.tel.press("listen")
    c.ok("聞き取りを始める", await e.tel.until_state(lambda s: s["listening"], 3) is not None)
    await asyncio.sleep(0.5)
    await e.tel.send(type="user_utterance", text="問2")
    c.ok("声の答えを話す", await e.said("答2", 5), (await e.status())["last_speech"])
    c.eq("声の質問の履歴", talk_only((e.llm.payloads or [[]])[-1]), [U("問1"), A("答1"), U("問2")])
    r, _ = await e.get("/chat", text="問3")
    c.ok("次の /chat", "<body>答3</body>" in r.text, r.text[-60:])
    c.eq("次の /chat の履歴", talk_only((e.llm.payloads or [[]])[-1]),
         [U("問1"), A("答1"), U("問2"), A("答2"), U("問3")])


@item("E2", "独り言の途中で声で話しかける", "AI2:1126-1163, 1173-1192",
      "画面の左を押す (独り言を始める) → 話し終わったら画面の上を押す → 声で質問 → 画面の左を押す",
      "声の会話を始めると独り言は止まる。だから次に左を押すと「やめます」ではなく、もう一度"
      "「独り言始めます。」と話して始まる", "文は完全一致")
async def e_monostop(e: Emu, c: Checks):
    await e.role()
    await e.tel.press("monologue")
    c.ok("1回目の文", await e.said("独り言始めます。"), (await e.status())["last_speech"])
    c.eq("独り言中", e.tel.state["monologue"], True)
    await e.silent()
    await e.tel.press("listen")
    c.ok("聞き取りを始める", await e.tel.until_state(lambda s: s["listening"], 3) is not None)
    await asyncio.sleep(0.4)
    await e.tel.send(type="user_utterance", text="元気")
    c.ok("声の答え", await e.said("はい", 5), (await e.status())["last_speech"])
    c.eq("声の会話の後は止まる", e.tel.state["monologue"], False)
    await e.silent()
    await e.tel.press("monologue")
    c.ok("2回目の文", await e.said("独り言始めます。"), (await e.status())["last_speech"])
    c.eq("また独り言中", e.tel.state["monologue"], True)
    await e.silent()
    await e.tel.press("monologue")
    c.ok("3回目の文", await e.said("独り言やめます。"), (await e.status())["last_speech"])
    c.eq("やめた", e.tel.state["monologue"], False)


@item("E2", "電池残量を話す直前に、アプリから表情の指定が届く", "AI2:1131-1144, 1293-1328",
      "充電中 0% で画面の右を押す → 0.2 秒後に /face?expression=2 → 100%・充電なしでもう一度押す",
      "「充電中、バッテリーのレベルは0％です。」「バッテリーのレベルは100％です。」と話す。/face は"
      "話し終わってから処理され、Sleepy になる。話す間は Happy", "順序は 0.2 秒")
async def e_battery(e: Emu, c: Checks):
    await e.role()
    await e.tel.send(type="set_battery", level=0, charging=True)
    await asyncio.sleep(0.2)
    await e.tel.press("battery")
    await asyncio.sleep(0.2)
    face = asyncio.create_task(e.get("/face", expression="2"))
    c.ok("0%の文", await e.said("充電中、バッテリーのレベルは0％です。"), (await e.status())["last_speech"])
    s = now()
    end = await e.tel.until(lambda f: not f["speaking"], 25)
    r, t = await face
    c.eq("faceの応答", (r.status_code, r.text), (200, "OK"))
    c.ok("faceは話した後", end is not None and t >= end - 0.2, end and round(t - end, 2))
    if end:
        c.eq("話す間の表情", {f["expression"] for f in e.tel.span(s + 0.1, end - 0.1)}, {1})
    await asyncio.sleep(0.4)
    c.eq("最後の表情", e.tel.last["expression"], 2)
    await e.tel.send(type="set_battery", level=100, charging=False)
    await asyncio.sleep(0.2)
    await e.tel.press("battery")
    c.ok("100%の文", await e.said("バッテリーのレベルは100％です。"), (await e.status())["last_speech"])
    await e.silent()
    c.eq("話した後は Neutral", e.tel.last["expression"], 0)


@item("E3", "聞き取りに失敗する間に、アプリの要求が届く", "AI2:705-735, 1173-1209, 1211-1328",
      "画面の上を押す → 1秒後に /face?expression=5 → 3秒後に聞き取り失敗 (空の文)",
      "聞き取り中は Happy で「御用でしょうか？」、首は正面。失敗すると Sad で「聞き取れませんでした」を"
      "2秒出し、LLM は呼ばない。/face はその後で処理され Angry。首の固定は残らない",
      "首 1.5 度、表示 1.7-2.6 秒")
async def e_deaf(e: Emu, c: Checks):
    await e.role()
    await e.tel.press("listen")
    t = await e.tel.until_state(lambda s: s["listening"], 3)
    c.ok("聞き取りを始める", t is not None)
    t0 = now()
    await asyncio.sleep(1)
    face = asyncio.create_task(e.get("/face", expression="5"))
    await sleep_until(t0 + 3)
    f = e.tel.last
    c.eq("聞き取り中の表情と文", (f["expression"], f["speech_text"]), (1, "御用でしょうか？"))
    c.near("聞き取り中の左右", math.degrees(f["pan"]), 0, 1.5)
    c.eq("faceは待つ", face.done(), False)
    await e.tel.send(type="user_utterance", text="")
    t1 = now()
    r, tf = await face
    sad = [t for t, f in e.tel.frames if t1 <= t <= tf + 0.05
           and (f["expression"], f["speech_text"]) == (4, "聞き取れませんでした")]
    c.near("失敗の表示時間", sad[-1] - sad[0] if sad else None, 2.15, 0.45)
    c.ok("faceは表示の後", sad and tf >= sad[-1] - 0.2, sad and tf - sad[-1])
    await asyncio.sleep(0.3)
    f = e.tel.last
    c.eq("最後の表情と文", (f["expression"], f["speech_text"]), (5, ""))
    c.eq("LLMは呼ばない", len(e.llm.payloads), 0)
    c.eq("首の固定と聞き取り", (e.tel.state["head_fixed"], e.tel.state["listening"]), (False, False))
    move = await e.tel.until(lambda f: abs(math.degrees(f["pan"])) > 1.5, 25)
    c.ok("首がまた動き出す", move is not None)


@item("E3", "話している途中で画面を押す", "AI2:705-735, 1225-1328",
      "/speech (長文) → 話の途中で画面の上 → 中央 → 1.8 秒後に確認 → もう一度中央",
      "話している間、上は無視 (聞き取りを始めない)。中央は効き、首が正面で止まる。話と笑顔は続く。"
      "もう一度押すと固定が解ける。終わると Neutral", "首 1.5 度")
async def e_tapspeech(e: Emu, c: Checks):
    await e.role()
    await e.get("/speech", say="むかしむかし、あるところに、おじいさんとおばあさんが住んでいました。"
                               "おじいさんは山へしばかりに、おばあさんは川へせんたくに行きました。")
    c.ok("話し始める", await e.tel.until(lambda f: f["speaking"], 3) is not None)
    await e.tel.press("listen")
    await asyncio.sleep(0.8)
    f = e.tel.last
    # 話す間の speech_text は話している文のこともあるので、聞き取りの文でないことだけを見る
    c.eq("上は無視", (e.tel.state["listening"], f["speech_text"] == "御用でしょうか？", f["speaking"]),
         (False, False, True))
    await e.tel.press("head")
    await asyncio.sleep(1.8)
    a = now()
    await asyncio.sleep(0.6)
    fs = e.tel.span(a, now())
    c.eq("首の固定", e.tel.state["head_fixed"], True)
    c.ok("左右は正面", max(abs(math.degrees(f["pan"])) for f in fs) <= 1.5,
         [round(math.degrees(f["pan"]), 1) for f in fs[::12]])
    c.ok("上下も止まる", max(pitch(f) for f in fs) - min(pitch(f) for f in fs) <= 0.5)
    c.eq("話は続く", {(f["speaking"], f["expression"]) for f in fs}, {(True, 1)})
    await e.tel.press("head")
    await asyncio.sleep(0.4)
    c.eq("固定が解ける", e.tel.state["head_fixed"], False)
    await e.silent()
    c.eq("話した後", e.tel.last["expression"], 0)
    c.eq("聞き取りは始まらない", e.tel.state["listening"], False)


@item("E3", "考えている途中で画面を押す", "AI2:308-313, 1211-1300 (loop が止まり M5.update が呼ばれない)",
      "/chat (LLM は 2.5 秒) → 0.6 秒から 0.4 秒おきに 中央、右、左 を押す → 話し終わって3秒待つ",
      "LLM を待つ間の短いタップは失われる。首は固定されず、電池残量も独り言も話さない",
      "完全一致")
async def e_tapthink(e: Emu, c: Checks):
    await e.role()
    e.llm.reply = lambda m: e.llm.good("考えました", 2.5)
    chat = asyncio.create_task(e.get("/chat", text="難しい質問"))
    await asyncio.sleep(0.6)
    for area in ("head", "battery", "monologue"):
        await e.tel.press(area)
        await asyncio.sleep(0.4)
    c.eq("考え中のまま", (e.tel.last["expression"], e.tel.last["speech_text"]), (3, "考え中…"))
    r, _ = await chat
    c.ok("返答", "<body>考えました</body>" in r.text, r.text[-60:])
    c.ok("返答を話す", await e.said("考えました"))
    await e.silent()
    t = now()
    await asyncio.sleep(3)
    s = e.tel.state
    c.eq("固定と独り言", (s["head_fixed"], s["monologue"]), (False, False))
    c.eq("ほかに話さない", any(f["speaking"] for f in e.tel.span(t, now())), False)
    c.eq("最後に話した文", (await e.status())["last_speech"], "考えました")
    if s["head_fixed"]:
        await e.tel.press("head")
    if s["monologue"]:
        await e.tel.press("monologue")


@item("E3", "2つのアプリが同時に質問する", "AI2:347-409, 1302-1328",
      "/chat を2つ同時に送る (LLM は 0.4 秒)",
      "1つずつ処理する。2つ目は1つ目の答えを話し終わってから LLM を呼び、\"busy\" にはならない。"
      "2つ目の入力には1つ目の質問と返答が入る", "順序は 0.2 秒")
async def e_two(e: Emu, c: Checks):
    await e.role()
    e.llm.reply = lambda m: e.llm.good("答" + m[-1]["content"][-1], 0.4)
    t0 = now()
    rs = await asyncio.gather(e.get("/chat", text="問1"), e.get("/chat", text="問2"))
    for n, (r, _) in enumerate(rs, 1):
        c.ok(f"返答{n}", f"<body>答{n}</body>" in r.text, r.text[-60:])
    c.eq("LLM の回数", len(e.llm.payloads), 2)
    if len(e.llm.payloads) == 2:
        q1 = e.llm.payloads[0][-1]["content"]
        q2 = {"問1": "問2", "問2": "問1"}[q1]
        c.eq("2つ目の履歴", talk_only(e.llm.payloads[1]), [U(q1), A("答" + q1[-1]), U(q2)])
        talk = [t for t, f in e.tel.frames if t0 <= t <= e.llm.times[1] and f["speaking"]]
        c.ok("間に1つ目を話す", bool(talk))
        c.ok("話し終わってから呼ぶ", talk and e.llm.times[1] >= talk[-1] - 0.2 and
             not any(f["speaking"] for f in e.tel.span(e.llm.times[1] + 0.05, e.llm.times[1] + 0.35)))


WORDS = ("あなたは誰", "楽しい", "怒った", "可愛い", "悲しい", "眠い", "ジョークを言って", "泣きたい", "怒ったぞ",
         "こんにちは", "お疲れ様", "詩を書いて", "疲れた", "お腹空いた", "嫌いだ", "苦しい", "俳句を作って", "歌をうたって")


@item("E4", "会話の後に独り言を始めて待つ", "AI2:411-459, 1126-1163, 1215-1223",
      "/chat → 画面の左を押す → 40〜69 秒待つ → 独り言の後に /chat",
      "決まった言葉のどれかを、それまでの会話の履歴を付けて LLM に送り、答えを話す。独り言の質問と"
      "返答も履歴に残り、次の /chat に付く", "時刻は 39-72 秒")
async def e_mono(e: Emu, c: Checks):
    await e.role()
    e.llm.reply = lambda m: e.llm.good("答%d" % len(e.llm.payloads))
    await e.get("/chat", text="問1")
    await e.silent()
    await e.tel.press("monologue")
    t0 = now()
    while len(e.llm.payloads) < 2 and now() < t0 + 78:
        await asyncio.sleep(0.05)
    if len(e.llm.payloads) < 2:
        c.ok("独り言が始まる", False, "78 秒待っても LLM を呼ばない")
        return
    c.ok("始まる時刻", 39 <= e.llm.times[1] - t0 <= 72, round(e.llm.times[1] - t0, 1))
    word = e.llm.payloads[1][-1]["content"]
    c.ok("決まった言葉", word in WORDS, word)
    c.eq("独り言の履歴", talk_only(e.llm.payloads[1]), [U("問1"), A("答1"), U(word)])
    c.ok("答えを話す", await e.said("答2"), (await e.status())["last_speech"])
    await e.get("/chat", text="問2")
    c.eq("次の /chat の履歴", talk_only(e.llm.payloads[-1]),
         [U("問1"), A("答1"), U(word), A("答2"), U("問2")])
    await e.silent()


@item("E4", "会話した後に電源を入れ直し、役割を消してもう一度入れ直す", "AI2:507-566, 1077-1098",
      "/role_set → /chat 2回 → 再起動 → /role_get → /chat → 空の /role_set → 再起動 → /chat",
      "残るのは役割だけで、会話の履歴は消える。/role_get にも前の会話は出ない。役割を消したことも残る",
      "完全一致")
async def e_reboots(e: Emu, c: Checks):
    await e.role("あなたは船長です")
    base = [BASE_USER, {"role": "system", "content": "あなたは船長です"}]
    await e.get("/chat", text="問1")
    await e.get("/chat", text="問2")
    c.eq("再起動前の履歴", talk_only(e.llm.payloads[-1]), [U("問1"), A("はい"), U("問2")])
    await e.reboot()
    c.eq("再起動後の role_get", (pre_json((await e.get("/role_get"))[0].text) or {}).get("messages"), base)
    await e.get("/chat", text="問3")
    c.eq("再起動後の LLM 入力", e.llm.payloads[-1], base + [U("問3")])
    await e.role("")
    await e.reboot()
    r, _ = await e.get("/chat", text="問4")
    c.ok("2回目の再起動後の返答", "<body>はい</body>" in r.text, r.text[-60:])
    c.eq("2回目の再起動後の LLM 入力", e.llm.payloads[-1:], [[BASE_USER, U("問4")]])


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


@item("R1", "着信が重なる、相手が先に切る、もう一度かかってくる",
      "FW apps/app_avatar/app_avatar.cpp:126-185; view/ws_call.cpp:231-259; hal/hal_ws_avatar.cpp:97-122,252-266",
      "メッセージ表示中に Aki から着信 → Ken から着信 → 目を変える → 相手が切る (2回) → Ken から着信 → "
      "出る → Mei から着信 → 本体で切る",
      "着信で吹き出しは消える。着信中と通話中の別の着信は無視。余分な切断も無視。着信中に変えた目は後に残る。"
      "本体が送るのは「出る」と「切る」1回ずつで、相手が切ったときは何も送らない", "完全一致")
async def r_calls(d: Remote, c: Checks):
    await d.neutral()
    t0 = now()
    await d.send(0x07, {"name": "Aki", "content": "see you"})
    await asyncio.sleep(0.5)
    c.eq("着信前の文", d.tel.last["speech_text"], "Aki says: see you")
    await d.send(0x09, "Aki")
    await asyncio.sleep(0.4)
    c.eq("着信", call_of(d), ("Aki", False))
    c.eq("着信中の文", d.tel.last["speech_text"], "")
    await d.send(0x09, "Ken")
    await d.send(0x03, {"leftEye": {"weight": 55}})
    await asyncio.sleep(0.4)
    c.eq("重なった着信", call_of(d), ("Aki", False))
    await d.send(0x0C)
    await asyncio.sleep(0.4)
    c.eq("相手が切った後", call_of(d), None)
    c.eq("変えた目", eye(d.tel.last).get("weight"), 55)
    await d.send(0x0C)
    await d.send(0x09, "Ken")
    await asyncio.sleep(0.4)
    c.eq("次の着信", call_of(d), ("Ken", False))
    c.eq("ここまで何も送らない", [m for k in (0x0A, 0x0B, 0x0C) for _, m in d.got(t0, k)], [])
    await d.tel.press("accept")
    await asyncio.sleep(0.4)
    c.eq("出た後", call_of(d), ("Ken", True))
    await d.send(0x09, "Mei")
    await asyncio.sleep(0.4)
    c.eq("通話中の着信", call_of(d), ("Ken", True))
    await d.tel.press("end_call")
    await asyncio.sleep(0.4)
    c.eq("切った後", call_of(d), None)
    c.eq("送った応答", [m for t, m in d.inbox if t >= t0 and isinstance(m, bytes) and m[0] in (0x0A, 0x0B, 0x0C)],
         [b"\x0b\0\0\0\0", b"\x0c\0\0\0\0"])


@item("R1", "型違い、小数、範囲外が混ざる首の操縦",
      "FW stackchan/json/json_helper.cpp:74-139; motion/servo.cpp:84-161; motion/servo.h (rotate); hal/hal_servo.cpp:155-167,331-353",
      "左右だけ角度が文字列 → 左右の速度が文字列で上下は rotate 付き → 左右の角度が小数 → 範囲外の角度と速度",
      "角度が整数でない軸は動かない。速度が整数でなければ既定のばねで動く。上下の rotate は何もせず、"
      "同じ命令の角度も使わない。範囲外は可動範囲 (左右±128度、上限87度) と速度 0-1000 に丸める", "2.5 度")
async def r_servo(d: Remote, c: Checks):
    async def go(label, body, wait, y, p):
        await d.send(0x04, body)
        await asyncio.sleep(wait)
        c.near(f"{label}: 左右", yaw(d.tel.last), y, 2.5)
        c.near(f"{label}: 上下", pitch(d.tel.last), p, 2.5)
    await d.neutral()
    await go("角度が文字列", {"yawServo": {"angle": "300", "speed": 500},
                              "pitchServo": {"angle": 500, "speed": 500}}, 1.5, 0, 50)
    await go("速度が文字列", {"yawServo": {"angle": 250, "speed": "fast"},
                              "pitchServo": {"rotate": 500, "angle": 200, "speed": 500}}, 1.5, 25, 50)
    await go("角度が小数", {"yawServo": {"angle": -100.5, "speed": 500}}, 1.2, 25, 50)
    await go("範囲外", {"yawServo": {"angle": -9999, "speed": 5000},
                        "pitchServo": {"angle": 2000, "speed": -5}}, 3.4, -128, 87)


@item("R1", "ダンスの途中に首と口を操縦する",
      "FW stackchan/animation/animation.cpp:12-34,70-95; apps/app_avatar/app_avatar.cpp:113-123,205-214",
      "2場面のダンス (2秒、1.8秒) → 0.7秒に首の命令と口の命令",
      "命令はすぐ効き、その場面の間は残る (目と LED はダンスのまま)。次の場面になると、首も口もダンスの値に戻る",
      "角度 2.5 度、LED ±2")
async def r_dancedrive(d: Remote, c: Checks):
    await d.neutral()
    t0 = now()
    await d.send(0x14, [kf(2000, 20, 40, "#500000", "#005000", 60, 10),
                        kf(1800, -20, 20, "#000050", "#505000", 80, 30)])
    await sleep_until(t0 + 0.7)
    await d.send(0x04, {"yawServo": {"angle": -400, "speed": 800}, "pitchServo": {"angle": 600, "speed": 800}})
    await d.send(0x03, {"mouth": {"weight": 77}})
    for t, y, p, l, r, e, m in ((1.8, -40, 60, "#500000", "#005000", 60, 77),
                                (3.4, -20, 20, "#000050", "#505000", 80, 30)):
        await sleep_until(t0 + t)
        f = d.tel.last
        c.near(f"{t}秒の左右", yaw(f), y, 2.5)
        c.near(f"{t}秒の上下", pitch(f), p, 2.5)
        c.eq(f"{t}秒の目と口", (eye(f).get("weight"), eye(f, "mouth").get("weight")), (e, m))
        led_eq(c, f"{t}秒のLED", f, l, r)


@item("R2", "Ping を送らず、操縦の命令だけを送るサーバー",
      "FW hal/hal_ws_avatar.cpp:166-175,202-211,393-395; apps/app_avatar/app_avatar.cpp:216-220",
      "Ping をやめ、3秒おきに顔の命令とテキストを交互に送る (13秒) → 何も送らない",
      "どの命令でも受信時刻が更新されるので、送っている間は知らせが出ない。最後の命令から10秒で"
      "「Heartbeat Timeout」が出る。接続は切らない", "9.5-11.5 秒")
async def r_heartbeat(d: Remote, c: Checks):
    d.keep = False
    try:
        n, seen = len(d.conns), len(d.tel.states)
        for i in range(5):
            if i % 2:
                await d.ws.send("still here")
            else:
                await d.send(0x03, {"mouth": {"weight": i * 10}})
            last = now()
            if i < 4:
                await asyncio.sleep(3.2)
        c.eq("送る間の知らせ", {s["toast"] for _, s in d.tel.states[seen - 1:]}, {""})
        t = await d.tel.until_state(lambda s: s["toast"] == "Heartbeat Timeout", 13)
        c.ok("10秒後の知らせ", t is not None and 9.5 <= t - last <= 11.5, t and round(t - last, 1))
        c.eq("接続の数", len(d.conns), n)
    finally:
        d.keep = True


@item("R2", "項目の欠けたメッセージと、話すときの首の小さな動き",
      "FW hal/hal_ws_avatar.cpp:296-319; apps/app_avatar/app_avatar.cpp:188-203; stackchan/modifiers/speaking.h:36-56,83-122",
      "正面で静止 → 4秒おきに4通 (普通、名前なし、内容が数値、内容なし)",
      "欠けた項目や文字列でない項目は空として「名前 says: 内容」を出す。話す2秒の間に、首が一度だけ"
      "左右4度、上下5度までの範囲でゆっくり動き、元の位置へは戻さない",
      "動きは 0.3 度以上が1回以上、1通あたり 左右 5 度、上下 6 度以内")
async def r_messages(d: Remote, c: Checks):
    await d.neutral(0, 400)
    await asyncio.sleep(1)
    t0, prev, biggest = now(), None, 0.0
    for i, (msg, want) in enumerate((({"name": "Aki", "content": "good night"}, "Aki says: good night"),
                                     ({"content": "good night"}, " says: good night"),
                                     ({"name": "Ken", "content": 5}, "Ken says: "),
                                     ({"name": "Ken"}, "Ken says: "))):
        await sleep_until(t0 + i * 4)
        prev = d.tel.last
        await d.send(0x07, msg)
        await sleep_until(t0 + i * 4 + 0.7)
        c.eq(f"{i + 1}通目の文", d.tel.last["speech_text"], want)
        await sleep_until(t0 + i * 4 + 2.95)
        dy, dp = yaw(d.tel.last) - yaw(prev), pitch(d.tel.last) - pitch(prev)
        biggest = max(biggest, abs(dy), abs(dp))
        c.ok(f"{i + 1}通目の動きの幅", abs(dy) <= 5 and abs(dp) <= 6, (round(dy, 1), round(dp, 1)))
    c.ok("首が少し動く", biggest >= 0.3, round(biggest, 2))


@item("R2", "映像を送っている途中でサーバーとの接続が切れる",
      "FW hal/hal_ws_avatar.cpp:166-180,222-233,322-333,464-467,500-520",
      "映像モード開始、カメラ開始 → 3秒 → サーバーが切断 → つなぎ直し後、開始を送らずに観察 → "
      "映像モード終了 → カメラ停止",
      "配信中かどうかと映像モードは接続が変わっても残るので、つなぎ直すと自動で送り続ける (0.7秒おき)。"
      "映像モードを終えると0.35秒おき、停止で止まる", "間隔 0.6-0.95 秒 と 0.28-0.55 秒")
async def r_stream(d: Remote, c: Checks):
    def pace(a, b):
        ts = [t for t, m in d.got(a, 0x02) if t <= b and m[5:7] == b"\xff\xd8"]
        return (ts[-1] - ts[0]) / (len(ts) - 1) if len(ts) > 2 else None
    await sleep_until(d.conns[-1] + 6)
    await d.send(0x12)
    await d.send(0x05)
    t = now()
    await asyncio.sleep(3)
    p = pace(t + 0.1, now())
    c.ok("切断前の間隔", p and 0.6 <= p <= 0.95, p)
    n = len(d.conns)
    await d.ws.close()
    t = now()
    while len(d.conns) == n and now() < t + 9:
        await asyncio.sleep(0.02)
    if len(d.conns) == n:
        c.ok("つなぎ直す", False)
        return
    t = d.conns[-1]
    await asyncio.sleep(3.5)
    p = pace(t, now())
    c.ok("つなぎ直した後の間隔", p and 0.6 <= p <= 0.95, p)
    await d.send(0x13)
    t = now() + 0.7
    await asyncio.sleep(3)
    p = pace(t, now())
    c.ok("映像モード終了後の間隔", p and 0.28 <= p <= 0.55, p)
    await d.send(0x06)
    t = now() + 0.5
    await asyncio.sleep(1.8)
    c.eq("停止後の枚数", len(d.got(t, 0x02)), 0)


# ------------------------------------------------------------------ 製品版: 会話サーバー (xiaozhi)
class Agent:
    """会話サーバー役。本体は画面を押したときに接続してくる。"""

    def __init__(self, name, listening=True):
        self.name, self.port, self.dash, self.listening = name, free_port(), free_port(), listening
        self.url = f"ws://127.0.0.1:{self.port}/xiaozhi/v1/"
        self.ws, self.conns, self.closed, self.inbox = None, [], [], []
        self.transport, self.pressed = "websocket", 0.0

    @property
    def session(self):
        return f"s{len(self.conns)}"

    async def _handler(self, ws):
        self.ws = ws
        self.conns.append(now())
        try:
            async for m in ws:
                if isinstance(m, bytes):
                    continue
                m = json.loads(m)
                self.inbox.append((now(), m))
                if m.get("type") == "hello":
                    await ws.send(json.dumps({
                        "type": "hello", "transport": self.transport, "session_id": self.session,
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


@item("A1", "答えの途中で画面を押して止める",
      "XZ application.cc:624-639,780-820,1016-1077,1176-1182; protocols/protocol.cc:66-94; FW hal/board/stackchan_display.cc:480-533",
      "会話を始める → サーバーが答え始める → 画面を押す → 1.2秒待つ → サーバーが tts stop",
      "abort を1回送る (session_id 付き、reason なし)。サーバーが止めるまでは話す状態のまま。止まると"
      "聞き取りに戻り、listen start (auto) を送り直す。答えの文は聞き取り中も残る", "完全一致")
async def a_abort(a: Agent, c: Checks):
    t = await a.open(c)
    start = {"session_id": a.session, "type": "listen", "state": "start", "mode": "auto"}
    c.eq("最初の listen", a.got(t, "listen"), [start])
    await a.speak("長い答えです")
    t = now()
    await a.press()
    await asyncio.sleep(1.2)
    c.eq("abort", a.got(t, "abort"), [{"session_id": a.session, "type": "abort"}])
    c.eq("まだ話す状態", (a.talk, a.tel.last["speech_text"]), ("speaking", "長い答えです"))
    c.eq("止まる前の listen", a.got(t, "listen"), [])
    await a.send(type="tts", state="stop")
    await asyncio.sleep(1)
    c.eq("止まった後の状態", a.talk, "listening")
    c.eq("止まった後の listen", a.got(t, "listen"), [start])
    c.eq("聞き取り中の文", a.tel.last["speech_text"], "長い答えです")
    c.eq("聞き取り中の口", eye(a.tel.last, "mouth").get("weight"), 0)


@item("A1", "画面を続けて押す",
      "FW hal/board/stackchan_display.cc:256-267; XZ application.cc:806-820; protocols/websocket_protocol.cc:74-77",
      "押す (会話開始) → 1秒後に押す → 最初から2.4秒後に押す",
      "2秒以内の2回目は無視 (聞き取りが続き、接続も切れない)。2秒を過ぎた3回目で接続を閉じ、待機に戻る",
      "完全一致")
async def a_double(a: Agent, c: Checks):
    await a.open(c)
    t0, n, k = a.pressed, len(a.conns), len(a.closed)
    await sleep_until(t0 + 1)
    await a.press(wait=False)
    await asyncio.sleep(0.8)
    c.eq("2回目は無視", (a.talk, len(a.conns), len(a.closed)), ("listening", n, k))
    await sleep_until(t0 + 2.4)
    await a.press()
    c.ok("3回目で待機", await a.reach("idle", 2), a.talk)
    await asyncio.sleep(0.4)
    c.eq("接続を閉じる", len(a.closed), k + 1)


@item("A1", "答えの途中に、知らない形のメッセージと表情が混ざる",
      "XZ application.cc:579-722,752-762; protocols/websocket_protocol.cc:141-157; FW hal/board/stackchan_display.cc:321-401; stackchan/avatar/skins/default/eyes.cpp:86-123",
      "話している間に 壊れた JSON、type なし、知らない type、state や text のない tts、数値の emotion、"
      "項目の足りない alert → laughing、angry、surprised → alert → tts stop",
      "形の崩れたものは無視して会話が続く。laughing は Happy、知らない surprised は Neutral。"
      "alert は文と表情を変えるが会話は続く。聞き取りに戻ると Neutral", "目の開きと回転は完全一致")
async def a_garbage(a: Agent, c: Checks):
    await a.open(c)
    await a.speak("こたえ")
    await a.send(type="llm", emotion="angry")
    c.eq("angry", await a.face(), (70, 450))
    await a.ws.send('{"type": "tts", "state":')
    for m in ({"foo": 1}, {"type": "dance"}, {"type": "tts"}, {"type": "tts", "state": "sentence_start"},
              {"type": "llm", "emotion": 5}, {"type": "llm"},
              {"type": "alert", "status": "Warning", "message": "欠けた知らせ"}):
        await a.ws.send(json.dumps(m, ensure_ascii=False))
    c.eq("崩れたものの後の目", await a.face(), (70, 450))
    c.eq("崩れたものの後", (a.talk, a.tel.last["speech_text"]), ("speaking", "こたえ"))
    await a.send(type="llm", emotion="laughing")
    c.eq("laughing", await a.face(), (72, 1550))
    await a.send(type="llm", emotion="surprised")
    c.eq("surprised", await a.face(), (100, 0))
    await a.send(type="alert", status="Warning", message="電池が少なくなりました", emotion="happy")
    c.eq("alert の目", await a.face(), (72, 1550))
    c.eq("alert の文", (a.talk, a.tel.last["speech_text"]), ("speaking", "電池が少なくなりました"))
    await a.send(type="tts", state="stop")
    c.ok("聞き取りに戻る", await a.reach("listening", 3), a.talk)
    c.eq("聞き取り中の目", await a.face(), (100, 0))


@item("A1", "会話の途中で、サーバーがツールを呼ぶ",
      "XZ application.cc:677-681; mcp_server.cc:382-469,564-626; protocols/protocol.cc:102-106; FW hal/hal_mcp.cpp:28-70",
      "話している間に initialize(1)、通知、id が文字列、jsonrpc なし、params が配列、首を動かす(7)、"
      "範囲外(8) → 到着後に角度を読む(9)",
      "返事は session_id 付きの mcp で、1、7、8、9 の4つだけ。形の崩れた要求には何も返さない。"
      "話しながら首が動き、会話は続く", "角度 ±1.5 度")
async def a_mcp(a: Agent, c: Checks):
    await a.open(c)
    await a.speak("右を向きます")
    t = now()

    async def call(i, name, args, **extra):
        await a.send(type="mcp", payload={"jsonrpc": "2.0", "id": i, "method": "tools/call",
                                          "params": {"name": "self.robot." + name, "arguments": args}, **extra})
    await a.send(type="mcp", payload={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    await a.send(type="mcp", payload={"jsonrpc": "2.0", "method": "notifications/initialized"})
    await call("5", "set_led_color", {"red": 100})
    await a.send(type="mcp", payload={"id": 6, "method": "tools/list"})
    await call(3, "set_led_color", {"red": 100}, params=[1])
    await call(7, "set_head_angles", {"yaw": -35, "pitch": 45, "speed": 600})
    await call(8, "set_head_angles", {"yaw": 200})
    await asyncio.sleep(6)  # 会話中の首は約6分の1の速さ (FW hal/hal.cpp:156)
    c.eq("話しながら", (a.talk, a.tel.last["speech_text"]), ("speaking", "右を向きます"))
    c.near("左右", yaw(a.tel.last), -35, 1.5)
    c.near("上下", pitch(a.tel.last), 45, 1.5)
    await call(9, "get_head_angles", {})
    await asyncio.sleep(0.6)
    got = a.got(t, "mcp")
    c.eq("返事の番号", [m["payload"].get("id") for m in got], [1, 7, 8, 9])
    c.eq("session_id", {m.get("session_id") for m in got}, {a.session})
    p = {m["payload"].get("id"): m["payload"] for m in got}
    c.eq("首を動かす", outcome(p.get(7, {})), "true")
    c.eq("範囲外", outcome(p.get(8, {})), (-32602, "Property 'yaw': value 200 exceeds maximum 128"))
    c.ok("LEDは変わらない", all(x[0] == 0 for x in a.tel.last["leds"]), a.tel.last["leds"][:2])


@item("A1", "ツールで付けた LED と、会話の LED が重なる",
      "FW hal/board/stackchan_display.cc:498-530 (0 番だけ設定); hal/hal_mcp.cpp:72-93; stackchan/addons/neon_light/neon_light.cpp:20-55",
      "聞き取り中に LED を赤 100 → 答え始める → tts stop → 画面を押して終える",
      "会話の状態で変わるのは 0 番だけ (話す: 青50、聞く: 緑50、待機: 消える)。残りの11個は赤のまま",
      "色 ±2")
async def a_led(a: Agent, c: Checks):
    await a.open(c)

    def leds_are(label, first):
        L = a.tel.last["leds"]
        ok = all(abs(x - w) <= 2 for x, w in zip(L[0], first)) and all(
            abs(x - w) <= 2 for led in L[1:] for x, w in zip(led, (100, 0, 0)))
        c.ok(f"{label}: 期待 0番 {first}、ほか (100, 0, 0)", ok, L)
    try:
        await a.send(type="mcp", payload={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "self.robot.set_led_color", "arguments": {"red": 100}}})
        await asyncio.sleep(2.5)  # 会話中は更新が 0.12 秒おきなので、0.3 秒の変化に約 1.9 秒かかる
        leds_are("ツールの後", (100, 0, 0))
        await a.speak("赤くしました")
        leds_are("話す間", (0, 0, 50))
        await a.send(type="tts", state="stop")
        await a.reach("listening")
        await asyncio.sleep(0.4)
        leds_are("聞き取り中", (0, 50, 0))
        await a.press()
        c.ok("待機に戻る", await a.reach("idle"), a.talk)
        await asyncio.sleep(0.4)
        leds_are("待機中", (0, 0, 0))
    finally:
        if a.talk != "idle":
            await a.ws.close()


@item("A1", "答えの途中でサーバーが落ち、もう一度話しかける",
      "XZ application.cc:570-577,1008-1022,806-815; protocols/websocket_protocol.cc:161-166,236-240; FW hal/board/stackchan_display.cc:403-415,509-522",
      "話している間 (Happy) にサーバーが接続を切る → 1.5秒 → 画面を押す",
      "すぐ待機に戻り、文と笑顔が消え、口が閉じ、0 番の LED が消える。自分からはつなぎ直さない。"
      "押すと新しい接続になり、新しい session_id で listen を送る", "待機まで 1 秒以内")
async def a_drop(a: Agent, c: Checks):
    await a.open(c)
    await a.speak("とちゅうで")
    await a.send(type="llm", emotion="happy")
    c.eq("話す間の目", await a.face(), (72, 1550))
    n = len(a.conns)
    await a.ws.close()
    c.ok("1秒以内に待機", await a.reach("idle", 1), a.talk)
    await asyncio.sleep(0.4)
    c.eq("待機中の目", await a.face(), (100, 0))
    f = a.tel.last
    c.eq("待機中の文と口", (f["speech_text"], eye(f, "mouth").get("weight")), ("", 0))
    c.eq("0番のLED", list(f["leds"][0]), [0, 0, 0])
    await asyncio.sleep(0.5)
    c.eq("自分からはつながない", len(a.conns), n)
    t = await a.open(c)
    c.eq("新しい接続", len(a.conns), n + 1)
    c.eq("新しい session_id", [m.get("session_id") for m in a.got(t, "listen")], [f"s{n + 1}"])


@item("A2", "会話サーバーが止まっているときと、返事の形が違うとき",
      "XZ application.cc:190-197,549-552,752-762,822-843,1008-1022; protocols/websocket_protocol.cc:168-190,225-234; assets/locales/en-US/language.json:31-32; FW sdkconfig.defaults:10",
      "サーバーなしで画面を押す → サーバーを起動して押す → 終える → transport の違う hello を返すサーバーで押す",
      "つながらないと待機に戻り「Unable to connect to service, please try again later」と接続先を改行で"
      "つないで出し、出たままになる。起動後は押せば会話が始まり、文は消える。違う transport の hello は無視し、"
      "10秒で「Waiting for response timeout」を出して待機に戻る", "10-12 秒")
async def a_down(a: Agent, c: Checks):
    await a.press()
    want = "Unable to connect to service, please try again later\n" + a.url
    await asyncio.sleep(2.2)
    c.eq("つながらない", (a.talk, a.tel.last["speech_text"]), ("idle", want))
    await asyncio.sleep(1.5)
    c.eq("文は残る", a.tel.last["speech_text"], want)
    await a.serve()
    await a.press()
    c.ok("起動後は始まる", await a.reach("listening"), a.talk)
    await asyncio.sleep(0.3)
    c.eq("始まると文は消える", a.tel.last["speech_text"], "")
    await a.press()
    c.ok("終える", await a.reach("idle"), a.talk)
    a.transport = "udp"
    await a.press()
    t = now()
    await asyncio.sleep(8.5)
    c.eq("待つ間", a.talk, "connecting")
    end = await a.tel.until(lambda f: f["speech_text"] == "Waiting for response timeout", 5)
    c.ok("10秒で時間切れ", end is not None and 9.7 <= end - t <= 12, end and round(end - t, 1))
    await asyncio.sleep(0.5)
    c.eq("時間切れの後", (a.talk, a.tel.last["speech_text"]), ("idle", "Waiting for response timeout"))


# ------------------------------------------------------------------ 製品版: MCP
class Mcp:
    def __init__(self):
        self.dash, self.n, self.session = free_port(), 0, None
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


@item("M", "音量と明るさの境界と、間違った指定",
      "XZ mcp_server.cc:52-72,564-612; mcp_server.h:85-161; boards/common/wifi_board.cc:299-330",
      "音量 100.9 → 101、-1、true、引数なし → 状態を読む → 音量 0、明るさ 0 → 電池 5% → 状態を読む",
      "小数は切り捨てて 100。間違いは決まった文で断り、値は変わらない。0 も有効。状態に今の値が出る", "完全一致")
async def m_volume(m: Mcp, c: Checks):
    async def tool(name, args):
        return outcome(await m.rpc("tools/call", {"name": name, "arguments": args}))

    async def status():
        try:
            s = json.loads(await tool("self.get_device_status", {}))
            return s["audio_speaker"]["volume"], s["screen"]["brightness"], s.get("battery", {}).get("level")
        except (TypeError, ValueError, KeyError) as ex:
            return repr(ex)
    vol, bri = "self.audio_speaker.set_volume", "self.screen.set_brightness"
    c.eq("明るさ 60", await tool(bri, {"brightness": 60}), "true")
    c.eq("音量 100.9", await tool(vol, {"volume": 100.9}), "true")
    c.eq("音量 101", await tool(vol, {"volume": 101}), (-32602, "Property 'volume': value 101 exceeds maximum 100"))
    c.eq("音量 -1", await tool(vol, {"volume": -1}), (-32602, "Property 'volume': value -1 is below minimum 0"))
    c.eq("音量 true", await tool(vol, {"volume": True}), (-32602, "Invalid type for argument: volume"))
    c.eq("引数なし", await tool(vol, {}), (-32602, "Missing required argument: volume"))
    c.eq("明るさの引数違い", await tool(bri, {"volume": 10}), (-32602, "Missing required argument: brightness"))
    await m.tel.send(type="set_battery", level=77, charging=True)
    await asyncio.sleep(0.3)
    c.eq("状態1", await status(), (100, 60, 77))
    c.eq("音量 0", await tool(vol, {"volume": 0}), "true")
    c.eq("明るさ 0", await tool(bri, {"brightness": 0}), "true")
    await m.tel.send(type="set_battery", level=5, charging=True)
    await asyncio.sleep(0.4)
    c.eq("状態2", await status(), (0, 0, 5))
    c.eq("画面の明るさ", m.tel.state["brightness"], 0)
    await tool(bri, {"brightness": 60})


@item("M", "通知が出た後と、出る前にリマインダーを止める",
      "FW apps/common/reminder/reminder.cpp:35-73; reminder_view.hpp:58-68; hal/hal.cpp:187-197; hal/hal_mcp.cpp:95-148",
      "2秒の繰り返し「薬」と1.2秒の「お茶」を作る → 0.5秒でお茶を止める → 薬の通知が出たら薬を止める → "
      "1.5秒後に OK を押す → 3秒待つ",
      "止めたお茶は出ない。出ている通知は止めても消えず、OK で消える。その後はもう出ない。"
      "最長は 86400 秒で、86401 秒は断る", "通知の時刻 1.8-2.6 秒")
async def m_notice(m: Mcp, c: Checks):
    t0 = now()
    med = await m.call("create_reminder", duration_seconds=2, message="薬", repeat=True)
    tea = await m.call("create_reminder", duration_seconds=1, message="お茶")
    await asyncio.sleep(0.4)
    c.eq("お茶を止める", await m.call("stop_reminder", id=int(tea)), "true")
    t = await m.tel.until(lambda f: f["reminder"], 4)
    c.eq("最初の通知", m.tel.last["reminder"], "薬")
    c.ok("通知の時刻", t and 1.8 <= t - t0 <= 2.6, t and round(t - t0, 2))
    await m.call("stop_reminder", id=int(med))
    c.eq("一覧", await m.call("get_reminders"), "[]")
    await asyncio.sleep(1.5)
    c.eq("止めても残る", m.tel.last["reminder"], "薬")
    await m.tel.send(type="dismiss_reminder")
    await asyncio.sleep(0.4)
    a = now()
    await asyncio.sleep(3)
    c.eq("OK の後", {f["reminder"] for f in m.tel.span(a, now())}, {None})
    c.eq("長すぎる時間", await m.call("create_reminder", duration_seconds=86401),
         (-32602, "Property 'duration_seconds': value 86401 exceeds maximum 86400"))
    i = await m.call("create_reminder", duration_seconds=86400)
    c.ok("最長の時間", isinstance(i, str) and i.isdigit(), i)
    if isinstance(i, str) and i.isdigit():
        await m.call("stop_reminder", id=int(i))


@item("M", "待機中に首を向けさせて、そのまま待つ",
      "FW stackchan/modifiers/idle_motion.h:22-113; hal/hal_mcp.cpp:52-70; hal/board/stackchan_display.cc:535-545",
      "待機モード → 左100度・上60度へ → 着いた後 12 秒観察",
      "ツールは待機中の動きを止めない。4〜8秒おきの待機の動きがまた始まり、首は指定した向きから離れる",
      "離れる角度 3 度以上、12 秒以内")
async def m_idle(m: Mcp, c: Checks):
    await m.tel.send(type="set_mode", mode="idle")
    await asyncio.sleep(1)
    for _ in range(3):   # 待機の動きと重なって着かなかったら、もう一度送る
        c.eq("首を向ける", await m.call("set_head_angles", yaw=100, pitch=60, speed=800), "true")
        t = await m.tel.until(lambda f: abs(yaw(f) - 100) < 1.5 and abs(pitch(f) - 60) < 1.5, 2)
        if t is not None:
            break
    c.ok("指定した向きに着く", t is not None, yaw(m.tel.last))
    away = await m.tel.until(lambda f: abs(yaw(f) - 100) > 3, 12)
    c.ok("待機の動きがまた始まる", away is not None, (round(yaw(m.tel.last), 1), round(pitch(m.tel.last), 1)))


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
              "A1": Agent("a1"), "A2": Agent("a2", listening=False), "M": Mcp()}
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
