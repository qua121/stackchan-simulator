"""続けた操作への動作の照合、その4。4回目の達成の判定に使った項目。compat_check.py が動かす。

    cd リポジトリ && uv run python evaluation/scenario_check_4.py [--root リポジトリ] [--json 結果.json]

--root の代わりに環境変数 STACKCHAN_ROOT でもよい (既定はこのファイルのリポジトリ)。
期待値はすべて公式のコードから決めた。出典の略号:
  AI2  = AI_StackChan2/M5Unified_AI_StackChan/src/main.cpp
  EWS  = ESP32WebServer (Parsing.cpp, ESP32WebServer.cpp)
  FW   = StackChan/firmware/main
  XZ   = xiaozhi-esp32 v2.5.2 の main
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
TMP = tempfile.TemporaryDirectory(prefix="stackchan-check4-")

AREAS = {"E": "続けた操作4 (AI_StackChan2)", "R": "続けた操作4 (遠隔操作)",
         "A": "続けた操作4 (会話)", "M": "続けた操作4 (MCP)"}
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
                    self.audio.append((now(), base64.b64decode(m["opus"]), m["sample_rate"]))
                elif kind == "sound":
                    self.sounds.append((now(), m["name"]))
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
@item("E1", "設定を続けて変え、電源を入れ直しても残るか確かめる",
      "AI2:247-261, 597-632, 866-884",
      "/setting (volume=300, speaker=99, led=on) → /speech?voice=8 → 再起動 → /setting (volume=-5, speaker=12) → "
      "/setting (引数なし) → 再起動",
      "音量は 0-255、声は 0-60 に丸めて残る。/speech の voice は残らない。負の音量は size_t になるので 255。"
      "volume を省くと 180 に戻り、省いた speaker と led は前の値のまま残る", "保存ファイルの値が完全一致")
async def e_setting(e: Emu, c: Checks):
    def saved():
        d = json.loads((Path(TMP.name) / f"{e.name}.json").read_text(encoding="utf-8"))
        return d.get("volume"), d.get("speaker"), bool(d.get("led"))
    r, _ = await e.get("/setting", volume="300", speaker="99", led="on")
    c.eq("応答", (r.status_code, r.text), (200, "OK"))
    await e.get("/speech", say="あ", voice="8")
    await e.silent()
    await e.get("/inline")
    c.eq("大きすぎる値", saved(), (255, 60, True))
    await e.reboot()
    c.eq("再起動後", saved(), (255, 60, True))
    await e.get("/setting", volume="-5", speaker="12")
    await asyncio.sleep(0.3)
    c.eq("負の音量", saved(), (255, 12, True))
    await e.get("/setting")
    await asyncio.sleep(0.3)
    c.eq("引数なし", saved(), (180, 12, True))
    await e.get("/setting", volume="77", led="off")
    await asyncio.sleep(0.3)
    await e.reboot()
    c.eq("2回目の再起動後", saved(), (77, 12, False))


@item("E1", "いろいろな形の POST で役割を送る",
      "AI2:530-566; EWS Parsing.cpp:140-262,381-452,516-566 (本文は plain、フォームは引数、arg() は最初に合う名前)",
      "本文を text/plain (URL に ?plain=猫) → 種類なし → フォーム plain=鳥 → multipart の plain (2行) → フォーム role=犬",
      "URL の plain が本文より先に見つかる。種類がなければ本文が役割。フォームは項目名が plain のときだけ役割になり、"
      "改行は LF になる。role という名前では空と同じで、役割が消える", "完全一致")
async def e_roleways(e: Emu, c: Checks):
    await e.role("元の役割")

    async def check(label, r, want):
        c.eq(label, (pre_json(r.text) or {}).get("messages"), [BASE_USER] + ([SYS(want)] if want else []))
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    await check("URL と本文", await e.http.post("/role_set?plain=%E7%8C%AB", content="犬".encode(),
                                            headers={"Content-Type": "text/plain"}), "猫")
    await check("種類なし", await e.http.post("/role_set", content="種類のない本文".encode()), "種類のない本文")
    await check("フォームの plain", await e.http.post("/role_set", content="plain=%E9%B3%A5+%2B", headers=form), "鳥 +")
    await check("multipart の plain", await e.http.post("/role_set", files={"plain": (None, "一行目\r\n二行目")}),
                "一行目\n二行目")
    await e.get("/chat", text="問")
    c.eq("LLM 入力", e.llm.payloads[-1:], [[BASE_USER, SYS("一行目\n二行目"), U("問")]])
    await e.silent()
    await check("フォームの role", await e.http.post("/role_set", content="role=%E7%8A%AC", headers=form), None)
    await e.get("/chat", text="問2")
    c.eq("消えた後の LLM 入力", e.llm.payloads[-1:], [[BASE_USER, U("問2")]])


@item("E1", "フォームの POST で質問し、設定も変える",
      "AI2:347-409, 597-632; EWS Parsing.cpp:193-206,272-330,571-600",
      "POST /chat?text=先 (本文 text=後) → POST /chat (本文 text=1%2B1%3D%3F+です&voice=5) → POST /setting (フォーム)",
      "URL の引数が本文より先。%2B は +、+ は空白、最初の = より後ろの = は値の一部。設定もフォームで変わる", "完全一致")
async def e_form(e: Emu, c: Checks):
    await e.role()
    form = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"}
    r = await e.http.post("/chat?text=%E5%85%88", content="text=%E5%BE%8C", headers=form)
    c.eq("返答1", answer(r), "はい")
    r = await e.http.post("/chat", content="text=1%2B1%3D%3F+%E3%81%A7%E3%81%99&voice=5", headers=form)
    c.eq("返答2", answer(r), "はい")
    c.eq("LLM に届いた質問", talk_only((e.llm.payloads or [[]])[-1]), [U("先"), A("はい"), U("1+1=? です")])
    r = await e.http.post("/setting", content="volume=41&speaker=7", headers=form)
    await asyncio.sleep(0.3)
    d = json.loads((Path(TMP.name) / f"{e.name}.json").read_text(encoding="utf-8"))
    c.eq("設定", (r.text, d.get("volume"), d.get("speaker")), ("OK", 41, 7))


@item("E2", "LLM が 301 と 302 を返す", "AI2:263-306 (HTTPClient は既定で移動先を追わない), 308-343",
      "/chat (301 と正しい JSON、移動先つき) → /chat (302 と正しい JSON、移動先つき) → /chat (200)",
      "301 は本文を読むので普通に答えて話す。302 は「わかりません」。どちらも移動先へは行かず、要求は1回ずつ。"
      "履歴には両方の返答が残る", "完全一致")
async def e_moved(e: Emu, c: Checks):
    await e.role()

    def moved(status):
        return lambda m: (status, e.llm.good("移動した答え")[1], 0)
    e.llm.reply = moved(301)
    r, _ = await e.get("/chat", text="問1")
    c.eq("301 の返答", answer(r), "移動した答え")
    c.ok("301 の答えを話す", await e.said("移動した答え"), (await e.status())["last_speech"])
    await e.silent()
    c.eq("301 の要求の数", len(e.llm.times), 1)
    e.llm.reply = moved(302)
    r, _ = await e.get("/chat", text="問2")
    c.eq("302 の返答", answer(r), "わかりません")
    await e.silent()
    c.eq("302 までの要求の数", len(e.llm.times), 2)
    e.llm.reply = lambda m: e.llm.good("はい")
    await e.get("/chat", text="問3")
    c.eq("履歴", talk_only(e.llm.payloads[-1]),
         [U("問1"), A("移動した答え"), U("問2"), A("わかりません"), U("問3")])


@item("E2", "LLM が 200 で、空、空白だけ、余分な文字つき、複数の答えを返す",
      "AI2:263-306, 308-343 (ret が空なら「わかりません」、deserializeJson の失敗なら「エラーです」); ArduinoJson 6 JsonDeserializer",
      "/chat ×4 (LLM の本文: 空 → 空白と改行だけ → 正しい JSON の後ろに余分な文字 → choices が2つ) → /chat",
      "空は「わかりません」、空白だけは「エラーです」。JSON の後ろの文字は読まないので普通に答える。"
      "choices は最初だけ使う。失敗も履歴に残る", "完全一致")
async def e_odd(e: Emu, c: Checks):
    await e.role()
    good = e.llm.good("いち")[1]
    two = json.dumps({"choices": [{"message": {"content": "に"}}, {"message": {"content": "さん"}}]}, ensure_ascii=False)
    want = [("空", "", "わかりません"), ("空白", " \r\n \n", "エラーです"),
            ("余分", good + "\n]} data: [DONE]", "いち"), ("2つ", two, "に")]
    for label, body, text in want:
        e.llm.reply = lambda m, body=body: (200, body, 0)
        r, _ = await e.get("/chat", text=label)
        c.eq(label, answer(r), text)
    e.llm.reply = lambda m: e.llm.good("はい")
    await e.get("/chat", text="次")
    c.eq("履歴", talk_only(e.llm.payloads[-1]),
         [x for label, _, text in want for x in (U(label), A(text))] + [U("次")])


@item("E2", "声で質問し、独り言や電池残量や /speech の後で役割と履歴を確かめる",
      "AI2:247-261, 411-459, 568-579, 1131-1163, 1173-1200",
      "声で質問 → 左 (独り言を始める) → 左 (やめる) → 右 (電池残量) → /speech → /role_get → /chat",
      "/role_get が示すのは最後に LLM へ送った文書なので、声の質問までが入り、答えは入らない。"
      "決まった文と /speech の文は、/role_get にも次の LLM への入力にも入らない", "完全一致")
async def e_phrases(e: Emu, c: Checks):
    await e.role("猫です")
    e.llm.reply = lambda m: e.llm.good("にゃあ")
    await e.tel.press("listen")
    c.ok("聞き取りを始める", await e.tel.until_state(lambda s: s["listening"], 4) is not None)
    await asyncio.sleep(0.4)
    await e.tel.send(type="user_utterance", text="声の質問")
    c.ok("声の答え", await e.said("にゃあ", 8), (await e.status())["last_speech"])
    await e.silent()
    await e.tel.send(type="set_battery", level=64, charging=False)
    for area, text in (("monologue", "独り言始めます。"), ("monologue", "独り言やめます。"),
                       ("battery", "バッテリーのレベルは64％です。")):
        await e.tel.press(area)
        c.ok(text, await e.said(text, 6), (await e.status())["last_speech"])
        await e.silent()
    await e.get("/speech", say="お知らせです")
    await e.silent()
    c.eq("LLM を呼んだ数", len(e.llm.times), 1)
    c.eq("role_get", (pre_json((await e.get("/role_get"))[0].text) or {}).get("messages"),
         [BASE_USER, SYS("猫です"), U("声の質問")])
    await e.get("/chat", text="次")
    c.eq("LLM 入力", e.llm.payloads[-1], [BASE_USER, SYS("猫です"), U("声の質問"), A("にゃあ"), U("次")])


@item("E3", "首を正面に固定したまま、質問、失敗、発話、役割の変更を続ける",
      "AI2:705-735, 308-343, 1238-1300 (servo_home は画面の中央と声の会話だけが変える)",
      "中央を押す → /chat (LLM は 2 秒) → /chat (LLM は 500) → /speech → /role_set → 中央を押す",
      "どの間も首は正面で止まり、固定の印も残る。もう一度押すと固定が解け、首がまた動き出す",
      "固定中は左右 1.5 度、解いた後は 20 秒以内に左右 2.5 度以上")
async def e_fixed(e: Emu, c: Checks):
    await e.role()
    await e.tel.press("head")
    c.ok("固定する", await e.tel.until_state(lambda s: s["head_fixed"], 3) is not None)
    await asyncio.sleep(2.5)
    t = now()
    e.llm.reply = lambda m: e.llm.good("長めの答えを話しています。", 2)
    await e.get("/chat", text="問1")
    await e.silent()
    e.llm.reply = lambda m: (500, "{}", 0)
    r, _ = await e.get("/chat", text="問2")
    c.eq("失敗", answer(r), "わかりません")
    await e.get("/speech", say="まだ正面を向いたままです")
    await e.role("新しい役割")
    c.ok("固定中の左右", max(abs(yaw(f)) for f in e.tel.span(t, now())) <= 1.5,
         max(abs(yaw(f)) for f in e.tel.span(t, now())))
    c.eq("固定の印", e.tel.state["head_fixed"], True)
    await e.tel.press("head")
    c.ok("解く", await e.tel.until_state(lambda s: not s["head_fixed"], 3) is not None)
    c.ok("また動く", await e.tel.until(lambda f: abs(yaw(f)) > 2.5, 20) is not None)


@item("E3", "履歴が長くなりすぎて、質問が入りきらない",
      "AI2:201 (DynamicJsonDocument chat_doc(1024*10)), 347-390; platformio.ini:30,58 (ArduinoJson 6: 入らない文字列は null)",
      "/role_set (6000 バイト) → /chat (2000 バイト) → /chat (3000 バイト) → /chat (短い) → 短い /role_set → /chat",
      "合わせて 10240 バイトを超える質問だけが null で LLM に届く。後の短い質問は入り、前の長い質問は次も null。"
      "役割を設定し直すと普通に戻る", "完全一致")
async def e_overflow(e: Emu, c: Checks):
    role, q1, q2 = "r" * 6000, "a" * 2000, "b" * 3000

    def short(msgs):
        return [(m["role"][0], m["content"] if m["content"] is None or len(m["content"]) < 20
                 else f"{m['content'][0]}{len(m['content'])}") for m in msgs]
    await e.role(role)
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    base = [("u", ""), ("s", "r6000")]
    r = await e.http.post("/chat", content="text=" + q1, headers=form)
    c.eq("質問1", (answer(r), short(e.llm.payloads[-1])), ("はい", base + [("u", "a2000")]))
    r = await e.http.post("/chat", content="text=" + q2, headers=form)
    want = base + [("u", "a2000"), ("a", "はい"), ("u", None)]
    c.eq("質問2", (answer(r), short(e.llm.payloads[-1])), ("はい", want))
    await e.get("/chat", text="short")
    c.eq("質問3", short(e.llm.payloads[-1]), want + [("a", "はい"), ("u", "short")])
    await e.role("短い役割")
    await e.http.post("/chat", content="text=" + q2, headers=form)
    c.eq("設定し直した後", short((e.llm.payloads or [[]])[-1]), [("u", ""), ("s", "短い役割"), ("u", "b3000")])


@item("E3", "HEAD と HTTP/1.0 で操作する",
      "AI2:231-245, 581-595; EWS Parsing.cpp:97-118 (知らない方法は GET 扱い), ESP32WebServer.cpp:260-300",
      "表情 0 → GET /face?expression=1 HTTP/1.0 → HEAD /face?expression=2 HTTP/1.1 → HEAD /role_set HTTP/1.0",
      "HTTP/1.0 には HTTP/1.0 で答える。HEAD は GET と同じに処理され、表情が変わり、本文も送る。"
      "POST 専用の経路への HEAD は 404 で、方法は GET と出る。どれも Content-Length と Connection: close が付く", "完全一致")
async def e_head(e: Emu, c: Checks):
    await e.role()
    for line, status, body, face in (("GET /face?expression=1 HTTP/1.0", "HTTP/1.0 200 OK", "OK", 1),
                                     ("HEAD /face?expression=2 HTTP/1.1", "HTTP/1.1 200 OK", "OK", 2),
                                     ("HEAD /role_set HTTP/1.0", "HTTP/1.0 404 Not Found", None, 2)):
        got, _ = await raw(e.api, f"{line}\r\nHost: stackchan\r\n\r\n".encode(), 4)
        head, _, rest = got.decode().partition("\r\n\r\n")
        lines = head.split("\r\n")
        size = len(rest.encode()) if body is None else len(body)
        hdr = {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in lines[1:])}
        c.eq(f"{line} の1行目", lines[0], status)
        c.eq(f"{line} の見出し", (hdr.get("content-length"), hdr.get("connection")), (str(size), "close"))
        if body is not None:
            c.eq(f"{line} の本文", rest, body)
        else:
            c.ok(f"{line} の本文", "URI: /role_set\nMethod: GET\nArguments: 0\n" in rest, rest[-80:])
        await asyncio.sleep(0.2)
        c.eq(f"{line} の後の表情", e.tel.last["expression"], face)
    await e.get("/face", expression="0")


@item("E4", "LLM が 65 秒たっても答えない", "AI2:263-306 (setTimeout 65000), 308-343, 347-409",
      "/chat (LLM は 80 秒かかる) → 話し終わる → /chat",
      "65 秒までは「考え中…」と Doubt のまま待ち、そこで諦めて「わかりません」と答えて話す。送り直さない。"
      "次の質問には普通に答え、失敗も履歴に残る", "応答は 65-72 秒 (1 秒の表示を含む)")
async def e_timeout(e: Emu, c: Checks):
    await e.role()
    e.llm.reply = lambda m: e.llm.good("遅い答え", 80)
    t = now()
    task = asyncio.create_task(e.get("/chat", text="問1"))
    await sleep_until(t + 60)
    c.eq("60 秒の画面", (e.tel.last["speech_text"], e.tel.last["expression"], task.done()), ("考え中…", 3, False))
    r, t1 = await task
    c.eq("返答", answer(r), "わかりません")
    c.ok("応答までの時間", 65 <= t1 - t <= 72, round(t1 - t, 1))
    c.ok("話す", await e.said("わかりません"), (await e.status())["last_speech"])
    await e.silent()
    c.eq("要求の数", len(e.llm.times), 1)
    e.llm.reply = lambda m: e.llm.good("はい")
    r, _ = await e.get("/chat", text="問2")
    c.eq("次の返答", answer(r), "はい")
    c.eq("履歴", talk_only(e.llm.payloads[-1]), [U("問1"), A("わかりません"), U("問2")])


@item("E1", "役割を送る途中で本文が止まる",
      "EWS Parsing.cpp:34-64,180-184 (HTTP_MAX_POST_WAIT 1000 ms), ESP32WebServer.cpp:198-202; AI2:530-566",
      "Content-Length 60 と書いて 10 バイトだけ送り、つないだまま待つ → その間に別の接続で /face → /role_get",
      "約1秒待って、何も返さずに接続を閉じる。役割は変わらず、待っていた別の要求にはその後で普通に答える",
      "閉じるまで 0.8-5 秒")
async def e_short(e: Emu, c: Checks):
    await e.role("元の役割")
    task = asyncio.create_task(raw(e.api, b"POST /role_set HTTP/1.1\r\nHost: x\r\nContent-Type: text/plain\r\n"
                                          b"Content-Length: 60\r\n\r\n0123456789", 8))
    await asyncio.sleep(0.3)
    r, _ = await e.get("/face", expression="4")
    c.eq("別の要求", (r.status_code, r.text), (200, "OK"))
    got, closed = await task
    c.eq("途中の要求への応答", got, b"")
    c.ok("閉じるまでの時間", closed is not None and 0.8 <= closed <= 5, closed)
    await asyncio.sleep(0.2)
    c.eq("表情", e.tel.last["expression"], 4)
    c.eq("役割", (pre_json((await e.get("/role_get"))[0].text) or {}).get("messages"), [BASE_USER, SYS("元の役割")])
    await e.get("/face", expression="0")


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
        async def handler(ws):
            self.ws = ws
            self.conns.append(now())
            try:
                async for m in ws:
                    self.inbox.append((now(), m))
            except Exception:
                pass
        self.server = await serve(handler, "127.0.0.1", self.port)
        await self.boot()
        self.pinger = asyncio.create_task(self._ping())
        await asyncio.sleep(0.5)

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


async def join_lan(d: Remote, c: Checks):
    """アプリ役を開き、サーバーから住所を知らせてつながせる。(アプリ役、MAC の 12 文字)。"""
    app, m = Lan(), Mcp(d.dash)
    await app.open()
    info = str(outcome(await m.rpc("tools/call", {"name": "self.get_system_info", "arguments": {}})))
    await m.http.aclose()
    found = re.search(r"mac_address\W+((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})", info)
    await d.send(0x1B, {"port": app.port, "ip": ["127.0.0.1"]})
    end = now() + 6
    while app.ws is None and now() < end:
        await asyncio.sleep(0.02)
    c.ok("アプリに直接つなぐ", app.ws is not None and found is not None, (len(app.conns), bool(found)))
    if app.ws is None or not found:
        await app.close()
        return None, b""
    await asyncio.sleep(0.6)
    return app, found.group(1).replace(":", "").encode()


CALLS = (0x0A, 0x0B, 0x0C)


@item("R1", "直接つながったアプリとサーバーの両方から電話がかかる",
      "FW hal/hal_ws_avatar.cpp:97-125,222-234,252-259,563-571,592-600; apps/app_avatar/app_avatar.cpp:126-185",
      "アプリから着信 → 出る → 本体で切る → サーバーから着信 → 断る → アプリから着信中にサーバーからも着信 → 出る → "
      "アプリが切る → アプリからカメラ開始と停止",
      "返事はかけてきた側だけに届く。着信中に来た別の着信は画面を変えないが、返事の宛先はその相手に変わる。"
      "相手が切ったときは何も送らない。アプリからのカメラの命令には、サーバーへ文を送らない", "完全一致")
async def r_lancall(d: Remote, c: Checks):
    app, mac = await join_lan(d, c)
    if not app:
        return

    def sent(t):
        """t より後の返事。(アプリへ, サーバーへ)"""
        return [k for k, _ in app.got(t) if k in CALLS], [m[0] for x, m in d.inbox if x >= t and isinstance(m, bytes)
                                                         and m[0] in CALLS]
    try:
        async def push(area):
            await d.tel.press(area)
            await asyncio.sleep(0.5)
        t = now()
        await app.send(0x09, "Aki".encode())
        await asyncio.sleep(0.5)
        c.eq("アプリから着信", call_of(d), ("Aki", False))
        await push("accept")
        c.eq("出た返事", (call_of(d), sent(t)), (("Aki", True), ([0x0B], [])))
        t = now()
        await push("end_call")
        c.eq("切った返事", (call_of(d), sent(t)), (None, ([0x0C], [])))
        t = now()
        await d.send(0x09, "Ken")
        await asyncio.sleep(0.5)
        await push("decline")
        c.eq("サーバーへ断る返事", (call_of(d), sent(t)), (None, ([], [0x0A])))
        t = now()
        await app.send(0x09, "Mei".encode())
        await asyncio.sleep(0.5)
        await d.send(0x09, "Ken")
        await asyncio.sleep(0.5)
        c.eq("着信が重なる", call_of(d), ("Mei", False))
        await push("accept")
        c.eq("重なった後の返事", (call_of(d), sent(t)), (("Mei", True), ([], [0x0B])))
        t = now()
        await app.send(0x0C)
        await asyncio.sleep(0.5)
        c.eq("アプリが切る", (call_of(d), sent(t)), (None, ([], [])))
        t = now()
        await app.send(0x05, b"", mac)
        await asyncio.sleep(1.5)
        await app.send(0x06, b"", mac)
        await asyncio.sleep(0.5)
        c.ok("映像はアプリへ", app.pics(t, now()) >= 2, app.pics(t, now()))
        c.eq("サーバーへの文", [m for x, m in d.inbox if x >= t and isinstance(m, str)], [])
    finally:
        await app.close()


@item("R1", "直接つながったアプリから、形の崩れた命令と正しい命令が届く",
      "FW hal/utils/local_network/local_network_protocol.h:20-80; local_avatar_client.cpp:186-196; "
      "hal/hal_ws_avatar.cpp:268-300,563-571,592-600",
      "首の命令を 版2 → 長さ違い → 宛先に区切りの : 入り → テキストで → 小文字の宛先 → Ping → 名前の設定 → "
      "アプリとサーバーが名前を聞く → メッセージ",
      "崩れた4つは無視。宛先の大文字小文字は問わない。Pong と名前の返事は聞いた側だけに届く。"
      "アプリが付けた名前はサーバーからも読める。メッセージは宛先なしで出る", "角度 2.5 度")
async def r_lanframes(d: Remote, c: Checks):
    await d.neutral()
    app, mac = await join_lan(d, c)
    if not app:
        return

    def frame(kind, body, version=1, extra=0):
        return (b"SC" + bytes([version, kind, 0, 0]) + (7).to_bytes(8, "big") + (1).to_bytes(4, "big")
                + (len(body) + extra).to_bytes(2, "big") + body)

    def turn(angle):
        return json.dumps({"yawServo": {"angle": angle * 10, "speed": 900}}).encode()
    try:
        colon = b":".join(mac[i:i + 2] for i in range(0, 12, 2))
        for label, data in (("版2", frame(0x04, mac + turn(50), version=2)),
                            ("長さ違い", frame(0x04, mac + turn(50), extra=1)),
                            ("区切り入りの宛先", frame(0x04, colon + turn(50))),
                            ("テキスト", frame(0x04, mac + turn(50)).decode("latin1"))):
            await app.ws.send(data)
            await asyncio.sleep(0.6)
            c.near(label, yaw(d.tel.last), 0, 2.5)
        await app.ws.send(frame(0x04, mac.lower() + turn(30)))
        await asyncio.sleep(1)
        c.near("小文字の宛先", yaw(d.tel.last), 30, 2.5)
        t = now()
        d.keep = False
        await app.send(0x10)
        await asyncio.sleep(0.4)
        c.eq("アプリへの Pong", app.got(t, 0x11), [(0x11, b"")])
        await app.send(0x0D, "ろぼ太".encode())
        await asyncio.sleep(0.3)
        t = now()
        await app.send(0x0E)
        await asyncio.sleep(0.4)
        c.eq("アプリへの名前", (app.got(t, 0x0E), d.got(t, 0x0E)), ([(0x0E, "ろぼ太".encode())], []))
        t = now()
        await d.send(0x0E)
        await asyncio.sleep(0.4)
        c.eq("サーバーへの名前", (app.got(t, 0x0E), [m[5:] for _, m in d.got(t, 0x0E)]), ([], ["ろぼ太".encode()]))
        await app.send(0x07, {"name": "Aki", "content": "from app"})
        await asyncio.sleep(0.5)
        c.eq("メッセージ", d.tel.last["speech_text"], "Aki says: from app")
        await asyncio.sleep(6.2)
    finally:
        d.keep = True
        await app.close()


@item("R1", "サーバーは黙り、直接つながったアプリだけが命令を送る",
      "FW hal/hal_ws_avatar.cpp:166-176,202-206; apps/app_avatar/app_avatar.cpp:216-220",
      "サーバーの Ping をやめ、アプリから3秒おきに首の命令を送る (15秒) → アプリも黙る",
      "アプリの命令でも受信時刻が更新されるので、送っている間は知らせが出ない。最後の命令から10秒で"
      "「Heartbeat Timeout」が出る。首の命令はずっと効く", "9.5-12 秒、角度 2.5 度")
async def r_lanbeat(d: Remote, c: Checks):
    app, mac = await join_lan(d, c)
    if not app:
        return
    try:
        d.keep = False
        await d.tel.until_state(lambda s: not s["toast"], 14)
        t = now()
        for i in range(6):
            await app.send(0x04, {"yawServo": {"angle": 200 if i % 2 else -200, "speed": 900}}, mac)
            last = now()
            await sleep_until(t + 3 * (i + 1) if i < 5 else now())
        await asyncio.sleep(1)
        c.eq("送る間の知らせ", {s["toast"] for x, s in d.tel.states if x >= t}, set())
        c.near("最後の命令", yaw(d.tel.last), 20, 2.5)
        shown = await d.tel.until_state(lambda s: s["toast"], 14)
        c.eq("知らせ", d.tel.state["toast"], "Heartbeat Timeout")
        c.ok("知らせまでの時間", shown and 9.5 <= shown - last <= 12, shown and round(shown - last, 1))
    finally:
        d.keep = True
        await app.close()


@item("R2", "あいさつで喜んでいる間に、アプリが目と口を操作する",
      "FW stackchan/modifiers/timed.h:66-99; speaking.h:48-75; stackchan/json/json_helper.cpp:16-64; "
      "stackchan/avatar/skins/default/eyes.cpp:86-123",
      "0秒「hi」→ 0.6秒 両目の位置、回転、開き、大きさと、口の位置、大きさを送る → 2.8秒",
      "命令はすぐ効き、喜びの目を上書きする。2秒で表情が戻るとき、開きは 100、回転は 0、口の開きは 0 に戻るが、"
      "位置と大きさは送った値のまま残る", "完全一致")
async def r_hiface(d: Remote, c: Checks):
    await d.neutral()
    t0 = now()
    await d.send(0x07, {"name": "Aki", "content": "Hi !"})
    await sleep_until(t0 + 0.6)
    c.eq("喜ぶ目", (eye(d.tel.last).get("weight"), eye(d.tel.last).get("rotation")), (72, 1550))
    e = {"x": 20, "y": -10, "rotation": 300, "weight": 30, "size": 40}
    m = {"x": -15, "y": 5, "size": 25}
    await d.send(0x03, {"leftEye": e, "rightEye": {**e, "x": -20}, "mouth": m})
    await sleep_until(t0 + 1.2)
    c.eq("送った左目", eye(d.tel.last), e)
    c.eq("送った右目", eye(d.tel.last, "right_eye"), {**e, "x": -20})
    await sleep_until(t0 + 2.8)
    f = d.tel.last
    c.eq("戻った左目", eye(f), {**e, "weight": 100, "rotation": 0})
    c.eq("戻った右目", eye(f, "right_eye"), {**e, "x": -20, "weight": 100, "rotation": 0})
    c.eq("口", {k: eye(f, "mouth").get(k) for k in ("x", "y", "size", "weight")}, {**m, "weight": 0})
    c.eq("文はまだ出ている", f["speech_text"], "Aki says: Hi !")
    await sleep_until(t0 + 6.6)
    c.eq("文が消える", d.tel.last["speech_text"], "")
    await d.neutral()


@item("R2", "呼び出し中にメッセージが届き、電話に出る",
      "FW apps/app_avatar/app_avatar.cpp:126-185,188-203; stackchan/modifiers/timed.h:20-99,107-138",
      "着信 → 0.4秒後「hello there」→ その 0.8秒後に出る → さらに 1.8秒後に次のメッセージ → 相手が切る",
      "出ると吹き出しはすぐ消えるが、喜びの目は2秒続く。最初の文の6秒は止まらないので、次の文を早く消すのは"
      "最初の文から6秒の時点。切るまで次の文は出ている", "文は完全一致、時刻 0.4 秒")
async def r_ringmsg(d: Remote, c: Checks):
    await d.neutral()
    await d.send(0x09, "Aki")
    await asyncio.sleep(0.4)
    c.eq("着信", call_of(d), ("Aki", False))
    t0 = now()
    await d.send(0x07, {"name": "Ken", "content": "hello there"})
    await sleep_until(t0 + 0.8)
    await d.tel.press("accept")
    await sleep_until(t0 + 1.4)
    f = d.tel.last
    c.eq("出た後の文と目", (call_of(d), f["speech_text"], eye(f).get("rotation")), (("Aki", True), "", 1550))
    await sleep_until(t0 + 2.6)
    c.eq("2秒後の目", (eye(d.tel.last).get("rotation"), eye(d.tel.last).get("weight")), (0, 100))
    await d.send(0x07, {"name": "Ken", "content": "second"})
    await sleep_until(t0 + 5.5)
    c.eq("次の文", d.tel.last["speech_text"], "Ken says: second")
    gone = await d.tel.until(lambda f: not f["speech_text"], 3)
    c.ok("次の文が消える時刻", gone and 5.7 <= gone - t0 <= 6.5, gone and round(gone - t0, 2))
    c.eq("まだ通話中", call_of(d), ("Aki", True))
    await d.send(0x0C)
    await asyncio.sleep(0.4)
    c.eq("相手が切る", call_of(d), None)
    await sleep_until(t0 + 9.2)


@item("R2", "空の名前と、途中に 0 のバイトがある名前を付け、電源を入れ直す",
      "FW hal/hal_ws_avatar.cpp:268-291; XZ settings.cc:23-49 (c_str() で保存し、鍵がないときだけ既定値)",
      "初めての名前の取得 → 空の名前 → 取得 → 再起動 → 取得 → 「ab(0)cd」→ 取得 → 再起動 → 取得",
      "最初は StackChan。空の名前も設定した値として残り、既定値には戻らない。0 のバイトから後ろは保存されない", "完全一致")
async def r_noname(d: Remote, c: Checks):
    async def name():
        t = now()
        await d.send(0x0E)
        end = now() + 2
        while not d.got(t, 0x0E) and now() < end:
            await asyncio.sleep(0.02)
        return [m for _, m in d.got(t, 0x0E)]

    def reply(b):
        return [b"\x0e" + len(b).to_bytes(4, "big") + b]
    c.eq("最初", await name(), reply(b"StackChan"))
    await d.send(0x0D, b"")
    c.eq("空の名前", await name(), reply(b""))
    await d.reboot()
    c.eq("再起動後の空の名前", await name(), reply(b""))
    await d.send(0x0D, b"ab\0cd")
    c.eq("途中に 0", await name(), reply(b"ab"))
    await d.reboot()
    c.eq("再起動後", await name(), reply(b"ab"))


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


def dizzy(f):
    return ((f.get("avatar") or {}).get("decorations") or {}).get("dizzy") is not None


@item("A1", "話している途中で本体を振る",
      "FW stackchan/modifiers/imu.h:33-160; hal/hal.cpp:145-160 (会話中は 120 ms ごとに更新); stackchan/motion/servo.cpp:58-122; hal/board/stackchan_display.cc:321-379; "
      "stackchan/avatar/skins/default/eyes.cpp:86-123; XZ application.cc:624-656",
      "左右 40 度へ向けて話し始める → 本体を振る → 1.5 秒後に次の文と angry → 目を回し終わるまで",
      "首は正面 (左右 0 度、上下 3 度) へ戻り、約4秒目を回す。会話は切れず、次の文も出る。目を回し終わると"
      "左目は途中で届いた Angry (回転 450) になる。首は正面のまま", "角度 3 度、終わりは 3.7-4.8 秒")
async def a_shake(a: Agent, c: Checks):
    t = await a.open(c)
    c.eq("首を向ける", await a.tool("self.robot.set_head_angles", yaw=40, pitch=40, speed=800), "true")
    await a.speak("こんにちは")
    await asyncio.sleep(2.6)
    c.near("向いた左右", yaw(a.tel.last), 40, 3)
    t0 = now()
    await a.tel.send(type="shake")
    await sleep_until(t0 + 1.5)
    f = a.tel.last
    c.eq("目を回す", (dizzy(f), a.talk, f["speech_text"]), (True, "speaking", "こんにちは"))
    await a.send(type="llm", emotion="angry")
    await a.send(type="tts", state="sentence_start", text="やめてください")
    await sleep_until(t0 + 2.6)
    f = a.tel.last
    c.eq("次の文", (dizzy(f), f["speech_text"]), (True, "やめてください"))
    end = await a.tel.until(lambda f: not dizzy(f), 4)
    c.ok("終わる時刻", end and 3.7 <= end - t0 <= 4.8, end and round(end - t0, 2))
    await asyncio.sleep(0.4)
    f = a.tel.last
    c.eq("終わった後", (a.talk, eye(f).get("rotation"), f["speech_text"]), ("speaking", 450, "やめてください"))
    await asyncio.sleep(0.6)
    c.near("終わった後の左右", yaw(a.tel.last), 0, 3)
    c.near("終わった後の上下", pitch(a.tel.last), 3, 3)
    await a.send(type="tts", state="stop")
    c.ok("聞き取りに戻る", await a.reach("listening"), a.talk)
    c.eq("切断と停止", (len([x for x in a.closed if x >= t0]), a.got(t, "abort")), (0, []))


@item("A1", "会話でリマインダーを頼み、話している間と会話を終えた後に時間が来る",
      "FW hal/hal_mcp.cpp:95-121; hal/hal.cpp:187-197; apps/common/reminder/reminder.cpp:35-73; reminder_view.hpp:21-68; XZ application.cc:624-656",
      "聞き取り中に2秒「お茶」と7秒「薬」を頼む → 話し始める → 通知 → OK → tts stop → 画面を押して終える → 通知",
      "通知は話している間も音と一緒に出て、会話は続く。OK を押しても abort は送らない。会話を終えて接続が"
      "なくなっても、残りのリマインダーは動く", "通知は 1.8-2.8 秒と 6.8-7.8 秒")
async def a_reminder(a: Agent, c: Checks):
    t = await a.open(c)
    t0 = now()
    r = [await a.tool("self.robot.create_reminder", duration_seconds=s, message=m) for s, m in ((2, "お茶"), (7, "薬"))]
    c.ok("番号", all(x and str(x).isdigit() for x in r) and int(r[1]) == int(r[0]) + 1, r)
    await a.speak("二つ覚えました")

    async def notice(text, low, high):
        s = await a.tel.until(lambda f: f["reminder"] == text, high)
        c.ok(f"「{text}」の時刻", s and low <= s - t0 <= high, s and round(s - t0, 2))
        await asyncio.sleep(0.3)
        c.eq(f"「{text}」の音", [n for x, n in a.tel.sounds if s and s - 0.5 <= x], ["notification"])
    await notice("お茶", 1.8, 2.8)
    c.eq("会話は続く", (a.talk, a.tel.last["speech_text"]), ("speaking", "二つ覚えました"))
    await a.tel.send(type="dismiss_reminder")
    await asyncio.sleep(0.4)
    c.eq("OK の後", (a.tel.last["reminder"], a.talk, a.got(t, "abort")), (None, "speaking", []))
    await a.send(type="tts", state="stop")
    c.ok("聞き取りに戻る", await a.reach("listening"), a.talk)
    await a.press()
    c.ok("会話を終える", await a.reach("idle"), a.talk)
    n = len(a.conns)
    await notice("薬", 6.8, 7.8)
    c.eq("待機のまま", (a.talk, len(a.conns)), ("idle", n))
    await a.tel.send(type="dismiss_reminder")
    await asyncio.sleep(0.4)
    c.eq("最後の OK", a.tel.last["reminder"], None)


@item("A1", "tts start が2回続けて届き、tts stop も2回届く",
      "XZ application.cc:620-639,1023-1060; device_state_machine.cc:112-135 (同じ状態への変化は知らせない); audio/audio_service.cc ResetDecoder",
      "話し始める → 音声10個 → すぐに tts start → 次の文 → 1.2秒後に tts stop → 0.6秒後に tts stop",
      "2回目の start では何も起きず、届いた音声は1つも捨てずに鳴る。1回目の stop で聞き取りに戻り listen start を"
      "1回だけ送る。2回目の stop は無視する", "完全一致")
async def a_twice(a: Agent, c: Checks):
    await a.open(c)
    await a.speak("一つ目")
    t = now()
    sound = [b"twice%d" % i for i in range(10)]
    for x in sound:
        await a.ws.send(x)
    await a.send(type="tts", state="start")
    await a.send(type="tts", state="sentence_start", text="二つ目")
    await asyncio.sleep(1.2)
    c.eq("鳴らした音声", [x for ts, x, _ in a.tel.audio if ts >= t], sound)
    c.eq("音声の取り消し", [x for x in a.tel.stops if x >= t], [])
    c.eq("状態と文", (a.talk, a.tel.last["speech_text"]), ("speaking", "二つ目"))
    c.ok("口が動く", max(eye(f, "mouth").get("weight", 0) for f in a.tel.span(now() - 0.8, now())) >= 40)
    t = now()
    await a.send(type="tts", state="stop")
    await asyncio.sleep(0.6)
    want = [{"session_id": a.session, "type": "listen", "state": "start", "mode": "auto"}]
    c.eq("1回目の stop", (a.talk, a.got(t, "listen")), ("listening", want))
    await a.send(type="tts", state="stop")
    await asyncio.sleep(0.6)
    c.eq("2回目の stop", (a.talk, a.got(t, "listen"), a.got(t, "abort")), ("listening", want, []))


@item("A1", "なでられて喜んでいる間に、サーバーが首を動かす",
      "FW stackchan/modifiers/head_pet.h:45-130; hal/hal_head_touch.cpp:61-104; hal/hal_mcp.cpp:43-70; "
      "stackchan/motion/servo.cpp:58-156; hal/hal.cpp:145-160 (会話中は 120 ms ごとに 20 ms ぶん進むので、速度 200 では 0.2 度以内まで約9秒)",
      "左右 30 度、上下 40 度を向く → 頭をなでて離す → 1秒後に左右 -40 度へ動かす → 離してから 3 秒たつ",
      "道具の首の命令はすぐ効く。離して3秒たつと、なでる前の向き (30 度、40 度) と Neutral に戻り、"
      "道具で決めた向きは残らない。会話は続く", "角度 4 度")
async def a_pettool(a: Agent, c: Checks):
    await a.open(c)
    head = "self.robot.set_head_angles"
    await a.tool(head, yaw=30, pitch=40, speed=1000)
    await asyncio.sleep(2.5)
    c.near("はじめの左右", yaw(a.tel.last), 30, 3)
    t0 = await a.pet()
    await sleep_until(t0 + 1)
    c.eq("喜ぶ", eye(a.tel.last).get("rotation"), 1550)
    c.eq("道具の返事", await a.tool(head, yaw=-40, speed=1000), "true")
    await sleep_until(t0 + 2.6)
    c.near("動かした左右", yaw(a.tel.last), -40, 4)
    await sleep_until(t0 + 10.5)
    c.near("戻った左右", yaw(a.tel.last), 30, 4)
    c.near("戻った上下", pitch(a.tel.last), 40, 4)
    c.eq("戻った目", (eye(a.tel.last).get("rotation"), a.talk), (0, "listening"))


@item("A2", "サーバーの挨拶ごとに、音声の周波数の書き方が変わる",
      "XZ protocols/websocket_protocol.cc:104-138,222-256; protocols/protocol.h:88-93",
      "会話を4回: sample_rate 16000 → audio_params なし → 文字列の \"24000\" → 数値の 48000。毎回音声を2つ鳴らす",
      "音声は挨拶で知らされた周波数で鳴る。書いていない、または数値でないときは、前の会話の値を使い続ける",
      "完全一致")
async def a_rate(a: Agent, c: Checks):
    try:
        for label, params, want in (("16000", {"sample_rate": 16000}, 16000), ("なし", None, 16000),
                                    ("文字列", {"sample_rate": "24000"}, 16000), ("48000", {"sample_rate": 48000}, 48000)):
            a.hello = {"type": "hello", "transport": "websocket", "session_id": "rate"}
            if params:
                a.hello["audio_params"] = {"format": "opus", "channels": 1, "frame_duration": 60, **params}
            await a.open(c)
            await a.speak(label)
            t = now()
            for x in (b"r1", b"r2"):
                await a.ws.send(x)
            await asyncio.sleep(0.6)
            c.eq(label, [(x, rate) for ts, x, rate in a.tel.audio if ts >= t], [(b"r1", want), (b"r2", want)])
    finally:
        a.hello = None


@item("A2", "会話の途中で挨拶がもう一度届き、次の会話では挨拶が遅れる",
      "XZ protocols/websocket_protocol.cc:122-136,168-190,222-256 (挨拶の印は待つときにだけ消える); protocols/protocol.cc:66-94",
      "会話中に session_id の違う hello → 話して止める → 画面を押して終える → 挨拶を3秒遅らせて押す → 遅れた挨拶 → 話して止める",
      "途中の挨拶の session_id をその後の listen に使う。次の会話では余った印のために挨拶を待たず、前の"
      "session_id ですぐ聞き取りを始める。遅れた挨拶が届くと、そこから新しい session_id になる", "聞き取りまで 1.5 秒以内")
async def a_rehello(a: Agent, c: Checks):
    def listen(sid):
        return [{"session_id": sid, "type": "listen", "state": "start", "mode": "auto"}]
    try:
        t = await a.open(c)
        c.eq("最初の listen", a.got(t, "listen"), listen(a.session))
        await a.send(type="hello", transport="websocket", session_id="again")
        await asyncio.sleep(0.3)
        c.eq("途中の挨拶の後", a.talk, "listening")
        await a.speak("はい")
        t = now()
        await a.send(type="tts", state="stop")
        await asyncio.sleep(0.6)
        c.eq("途中の挨拶の後の listen", a.got(t, "listen"), listen("again"))
        await a.press()
        c.ok("終える", await a.reach("idle"), a.talk)
        a.hello_delay = 3
        await asyncio.sleep(2.4)
        t = now()
        await a.press()
        c.ok("待たずに聞き取る", await a.reach("listening", 1.5), a.talk)
        await asyncio.sleep(0.4)
        c.eq("挨拶の前の listen", a.got(t, "listen"), listen("again"))
        await sleep_until(t + 3.8)
        c.eq("遅れた挨拶の後", (a.talk, a.got(t, "listen")), ("listening", listen("again")))
        await a.speak("はい")
        t = now()
        await a.send(type="tts", state="stop")
        await asyncio.sleep(0.6)
        c.eq("遅れた挨拶の後の listen", a.got(t, "listen"), listen(a.session))
    finally:
        a.hello_delay = 0
        # 余った印を残さないよう、普通の会話を1回して終える
        await a.open(Checks())


@item("A2", "止めるように頼んでも、サーバーが話し続ける",
      "XZ application.cc:556-560,624-656,806-820,1176-1182; protocols/protocol.cc:66-73; FW hal/board/stackchan_display.cc:256-267",
      "話している間に画面を押す → 音声と次の文が届く → 2.3秒後にもう一度押す → tts stop → 聞き取り中に音声が届く",
      "押すと abort を送るだけで、その後の音声も鳴らし、文も出す。もう一度押すと abort をもう1回送る。"
      "聞き取りに戻った後の音声は鳴らさない", "完全一致")
async def a_ignore(a: Agent, c: Checks):
    await a.open(c)
    await a.speak("長い話の始まり")
    t = now()
    await a.press()
    await asyncio.sleep(0.4)
    stop_msg = {"session_id": a.session, "type": "abort"}
    c.eq("1回目の abort", a.got(t, "abort"), [stop_msg])
    after = now()
    for x in (b"k1", b"k2", b"k3"):
        await a.ws.send(x)
    await a.send(type="tts", state="sentence_start", text="まだ続きます")
    await asyncio.sleep(0.8)
    c.eq("その後の音声", [x for ts, x, _ in a.tel.audio if ts >= after], [b"k1", b"k2", b"k3"])
    c.eq("その後の文", (a.talk, a.tel.last["speech_text"]), ("speaking", "まだ続きます"))
    await a.press()
    await asyncio.sleep(0.4)
    c.eq("2回目の abort", (a.got(t, "abort"), a.talk), ([stop_msg] * 2, "speaking"))
    await a.send(type="tts", state="stop")
    c.ok("聞き取りに戻る", await a.reach("listening"), a.talk)
    await asyncio.sleep(0.4)
    after = now()
    await a.ws.send(b"late")
    await asyncio.sleep(0.6)
    c.eq("聞き取り中の音声", [x for ts, x, _ in a.tel.audio if ts >= after], [])


@item("A3", "接続の見出しで名乗る内容が、つなぎ直しと再起動の後も同じ",
      "XZ protocols/websocket_protocol.cc:79-108; boards/common/board.cc:14-43,106; system_info.cc:35-47; FW hal/board/stackchan.cc",
      "空白入りの認証の文字列で会話 → 終えてもう一度 → 再起動 (空白なしの認証の文字列) → 会話 → self.get_system_info",
      "空白があればそのまま、なければ Bearer を付けて送る。Client-Id は初めに作った版4の UUID で、ずっと同じ。"
      "Device-Id は小文字の MAC アドレス。どちらも self.get_system_info の値と同じ", "完全一致")
async def a_identity(a: Agent, c: Checks):
    async def info():
        m = Mcp(a.dash)
        d = json.loads(outcome(await m.rpc("tools/call", {"name": "self.get_system_info", "arguments": {}})))
        await m.http.aclose()
        return d.get("uuid"), d.get("mac_address")
    await a.open(c)
    first = await info()
    await a.press()
    await a.reach("idle")
    await a.open(c)
    a.token = "abc"
    await a.reboot()
    await a.open(c)
    c.eq("認証", [h.get("authorization") for h in a.headers], ["Basic x:y z", "Basic x:y z", "Bearer abc"])
    c.eq("版", {h.get("protocol-version") for h in a.headers}, {"1"})
    ids = {(h.get("client-id"), h.get("device-id")) for h in a.headers}
    c.eq("名乗りの種類", len(ids), 1)
    uuid, mac = next(iter(ids))
    c.ok("Client-Id の形", re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", uuid or ""), uuid)
    c.ok("Device-Id の形", re.fullmatch(r"([0-9a-f]{2}:){5}[0-9a-f]{2}", mac or ""), mac)
    c.eq("システム情報", (first, await info()), ((uuid, mac), (uuid, mac)))


# ---------- 製品版: MCP
@item("M1", "一覧をページごとに最後まで読む",
      "XZ mcp_server.cc:33-140,140-150,432-446,498-562",
      "tools/list を nextCursor がなくなるまで繰り返す (withUserTools なし、true、文字列の \"true\")",
      "1ページの結果は 8000 バイト以下。続けて読むと、どの道具も1回ずつ出る。true のときだけ使う人向けの道具が"
      "後ろに加わる。文字列の \"true\" は無視する", "名前の並びは完全一致")
async def m_pages(m: Mcp, c: Checks):
    async def walk(**extra):
        names, cursor = [], None
        for _ in range(20):
            r = (await m.rpc("tools/list", {**extra, **({"cursor": cursor} if cursor else {})})).get("result") or {}
            page = [x["name"] for x in r.get("tools", [])]
            c.ok("ページの始まり", page and cursor in (None, page[0]), (cursor, page[:1]))
            size = len(json.dumps(r, ensure_ascii=False, separators=(",", ":")).encode())
            c.ok("ページの大きさ", size <= 8000, size)
            names += page
            cursor = r.get("nextCursor")
            if not cursor:
                return names
        c.ok("終わらない", False)
        return names
    plain, full = await walk(), await walk(withUserTools=True)
    c.eq("重なり", (len(plain), len(full)), (len(set(plain)), len(set(full))))
    c.eq("共通の部分", full[:len(plain)], plain)
    users = full[len(plain):]
    c.eq("使う人向けの最初の3つ", users[:3], ["self.get_system_info", "self.reboot", "self.upgrade_firmware"])
    c.eq("使う人向けの最後", users[-1:], ["self.assets.set_download_url"])
    c.eq("最初と最後", (plain[:1], plain[-1:]), (["self.get_device_status"], ["self.robot.stop_reminder"]))
    c.eq("文字列の true", await walk(withUserTools="true"), plain)


@item("M1", "首の角度を限界の値で続けて指定する",
      "FW hal/hal_mcp.cpp:28-70; stackchan/motion/servo.cpp:145-156; hal/hal_servo.cpp; XZ mcp_server.cc:582-612",
      "左右 -200・上下 90 → 上下 -100 だけ → 左右 0・上下 -9999 → 左右 129・上下 50 → 角度を読む",
      "左右 -200 と上下 -100 は受け付けて可動範囲 (-128、87、3) で止まる。-9999 は省いたのと同じで、その軸は"
      "動かない。左右 129 は断り、上下も動かさない", "角度 2 度")
async def m_limits(m: Mcp, c: Checks):
    async def at(label, y, p):
        await asyncio.sleep(1.8)
        got = await m.angles()
        c.near(f"{label}の左右", got[0], y, 2)
        c.near(f"{label}の上下", got[1], p, 2)
    c.eq("広すぎる角度", await m.call("set_head_angles", yaw=-200, pitch=90, speed=1000), "true")
    await at("広すぎる角度", -128, 87)
    c.eq("上下だけ", await m.call("set_head_angles", pitch=-100, speed=1000), "true")
    await at("上下だけ", -128, 3)
    c.eq("-9999", await m.call("set_head_angles", yaw=0, pitch=-9999, speed=1000), "true")
    await at("-9999", 0, 3)
    r = await m.call("set_head_angles", yaw=129, pitch=50, speed=1000)
    c.eq("129", r, (-32602, "Property 'yaw': value 129 exceeds maximum 128"))
    await at("129", 0, 3)


@item("M1", "なでた直後に本体を振る",
      "FW stackchan/modifiers/head_pet.h:45-130; imu.h:44-160; stackchan/motion/motion.cpp (moveWithSpeed は固定の印を見ない)",
      "左右 50 度、上下 45 度を向く → なでて離す → 1秒後に本体を振る → 7秒後まで",
      "振ると首は正面へ戻る。離して3秒たつと、目を回している途中でもなでる前の向きへ動く。"
      "目を回し終わると Neutral で、首はなでる前の向きのまま", "角度 3 度、終わりは離してから 4.7-5.9 秒")
async def m_petshake(m: Mcp, c: Checks):
    await m.call("set_head_angles", yaw=50, pitch=45, speed=900)
    await asyncio.sleep(1.5)
    t0 = await Agent.pet(m)
    await sleep_until(t0 + 1)
    c.eq("喜ぶ", eye(m.tel.last).get("rotation"), 1550)
    await m.tel.send(type="shake")
    await sleep_until(t0 + 2.7)
    f = m.tel.last
    c.eq("目を回す", dizzy(f), True)
    c.near("正面の左右", yaw(f), 0, 3)
    c.near("正面の上下", pitch(f), 3, 3)
    await sleep_until(t0 + 4.5)
    f = m.tel.last
    c.eq("まだ目を回す", dizzy(f), True)
    c.near("戻る途中の左右", yaw(f), 50, 5)
    end = await m.tel.until(lambda f: not dizzy(f), 4)
    c.ok("終わる時刻", end and 4.7 <= end - t0 <= 5.9, end and round(end - t0, 2))
    await sleep_until(t0 + 7)
    f = m.tel.last
    c.near("最後の左右", yaw(f), 50, 3)
    c.near("最後の上下", pitch(f), 45, 3)
    c.eq("最後の目と口", (eye(f).get("rotation"), eye(f).get("weight"), eye(f, "mouth").get("weight")), (0, 100, 0))


@item("M2", "音量と明るさを 0 にし、画面の色を変えて、電源を入れ直す",
      "XZ audio/audio_codec.cc:29-47; boards/common/backlight.cc:35-70; boards/common/wifi_board.cc:299-330; "
      "FW hal/board/stackchan_display.cc:83-86,450-466; hal/board/stackchan.cc:690",
      "音量 0、明るさ 0、テーマ dark → 状態 → 再起動 → 状態 → 音量 35 → 再起動 → 状態",
      "0 はその場では有効だが、次の起動では小さすぎるとして 10 になる。音量 35 は残る。テーマは true を返すが、"
      "文字の書体が変わるだけで、状態は light のままで残りもしない", "完全一致")
async def m_zero(m: Mcp, c: Checks):
    async def tool(name, **args):
        return outcome(await m.rpc("tools/call", {"name": name, "arguments": args}))

    async def status():
        s = json.loads(await tool("self.get_device_status"))
        return s["audio_speaker"]["volume"], s["screen"]["brightness"], s["screen"]["theme"]
    c.eq("返事", [await tool("self.audio_speaker.set_volume", volume=0), await tool("self.screen.set_brightness", brightness=0),
                await tool("self.screen.set_theme", theme="dark")], ["true"] * 3)
    await asyncio.sleep(0.8)
    c.eq("0 にした後", await status(), (0, 0, "light"))
    await m.reboot()
    await asyncio.sleep(0.8)
    c.eq("再起動後", await status(), (10, 10, "light"))
    c.eq("画面の明るさ", m.tel.state["brightness"], 10)
    await tool("self.audio_speaker.set_volume", volume=35)
    await m.reboot()
    await asyncio.sleep(0.8)
    c.eq("2回目の再起動後", await status(), (35, 10, "light"))


@item("M2", "リマインダーと LED を残したまま電源を入れ直す",
      "FW apps/common/reminder/reminder.cpp:28-46,75-90 (番号も一覧もメモリだけ); hal/hal_mcp.cpp:72-148; stackchan/addons/neon_light/neon_light.cpp",
      "4秒の「薬」と60秒の繰り返しを作り、LED を青にする → 1秒後に電源を入れ直す → 一覧 → 5秒待つ → 新しく作る",
      "リマインダーは消えて、時間が来ても通知は出ない。LED は消えている。番号はまた1から始まる", "青は ±2、ほかは完全一致")
async def m_power(m: Mcp, c: Checks):
    a = await m.call("create_reminder", duration_seconds=4, message="薬")
    b = await m.call("create_reminder", duration_seconds=60, message="水", repeat=True)
    c.eq("番号", (a, b), ("1", "2"))
    await m.call("set_led_color", blue=120)
    await asyncio.sleep(1)
    c.ok("青い LED", all(r <= 2 and g <= 2 and abs(b - 120) <= 2 for r, g, b in m.tel.last["leds"]), leds(m.tel.last))
    await m.reboot()
    t = now()
    c.eq("一覧", await m.call("get_reminders"), "[]")
    await asyncio.sleep(5)
    c.eq("通知と LED", ({f["reminder"] for f in m.tel.span(t, now())}, leds(m.tel.last)), ({None}, ({(0, 0, 0)}, {(0, 0, 0)})))
    c.eq("新しい番号", await m.call("create_reminder", duration_seconds=60, message="新"), "1")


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
              "A1": Agent("a1"), "A2": Agent("a2"), "A3": Agent("a3", "Basic x:y z"),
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
        rows.append(dict(area=AREAS[i["group"][0]], name=i["name"], source=i["src"],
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
