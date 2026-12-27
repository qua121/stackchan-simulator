"""公式ファームウェアのコードと、続けた操作への動作を照合する。compat_check.py が動かす。

    uv run python evaluation/scenario_check.py [--json 結果.json]

シミュレータを自分で起動し、ネットワーク越しにだけ操作する。期待値は公式コードだけから
決めた (各項目の src に行番号)。
  AI2  = AI_StackChan2/M5Unified_AI_StackChan/src/main.cpp
  FW   = StackChan/firmware/main
  XZ   = xiaozhi-esp32/main/mcp_server.cc
角度の観測: /ws の telemetry。製品版では pan = -yaw (左がプラス: FW stackchan/motion/motion.h)。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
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
MEMORY = tempfile.TemporaryDirectory()  # 電源を切っても残る値
AREAS = {"E": "続けた操作 (AI_StackChan2)", "S": "続けた操作 (遠隔操作)", "M": "続けた操作 (MCP)"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def base_env() -> dict:
    env = {k: v for k, v in os.environ.items()
           if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")
           and not k.startswith("STACKCHAN_")}
    env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
    return env


def memory(port: int) -> tuple[str, Path]:
    """1台ごとの保存先。既定のファイルは共有なので、並行に動かすと上書きし合う。"""
    return "--memory-file", Path(MEMORY.name) / f"{port}.json"


def launch(script: str, *args, env=None) -> subprocess.Popen:
    p = subprocess.Popen(
        [sys.executable, str(ROOT / "scripts" / script), *map(str, args), "--no-browser"],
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
    def __init__(self, port: int):
        self.port, self.frames, self.task = port, [], None

    async def start(self):
        end = now() + 45
        while True:
            try:
                ws = await connect(f"ws://127.0.0.1:{self.port}/ws", max_size=None, proxy=None)
                break
            except (OSError, Exception):
                if now() > end:
                    raise RuntimeError("シミュレータが起動しません")
                await asyncio.sleep(0.3)
        self.task = asyncio.create_task(self._run(ws))
        while not self.frames:
            await asyncio.sleep(0.05)
            if now() > end:
                raise RuntimeError("telemetry が届きません")

    async def _run(self, ws):
        try:
            async for raw in ws:
                m = json.loads(raw)
                if m.get("type") == "telemetry":
                    self.frames.append((now(), m))
        except ConnectionClosed:
            pass

    @property
    def last(self) -> dict:
        return self.frames[-1][1]

    def at(self, t: float) -> dict:
        best = self.frames[0][1]
        for ft, f in reversed(self.frames):
            if ft <= t:
                return f
        return best

    def span(self, a: float, b: float) -> list:
        return [f for ft, f in self.frames if a <= ft <= b]

    async def until(self, pred, timeout: float) -> float | None:
        """今より後で pred を満たす最初の時刻。"""
        i, end = max(0, len(self.frames) - 1), now() + timeout
        while now() < end:
            while i < len(self.frames):
                if pred(self.frames[i][1]):
                    return self.frames[i][0]
                i += 1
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
    """/chat/completions の代わり。reply(messages) -> (status, body文字列, 遅延秒)"""

    def __init__(self):
        self.port, self.payloads = free_port(), []
        self.reply = lambda m: self.good("はい")

    @staticmethod
    def good(text, delay=0.0):
        return 200, json.dumps({"id": "x", "object": "chat.completion", "choices": [
            {"index": 0, "finish_reason": "stop",
             "message": {"role": "assistant", "content": text}}]}), delay

    async def start(self):
        await asyncio.start_server(self._client, "127.0.0.1", self.port)

    async def _client(self, r, w):
        try:
            head = (await r.readuntil(b"\r\n\r\n")).decode("latin1")
            m = re.search(r"content-length:\s*(\d+)", head, re.I)
            body = await r.readexactly(int(m.group(1))) if m else b""
            msgs = json.loads(body or b"{}").get("messages", [])
            self.payloads.append(msgs)
            status, text, delay = self.reply(msgs)
            await asyncio.sleep(delay)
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
    def __init__(self):
        self.api, self.dash, self.llm = free_port(), free_port(), FakeLLM()
        self.proc = None
        self.http = httpx.AsyncClient(base_url=f"http://127.0.0.1:{self.api}",
                                      timeout=40, trust_env=False)

    async def start(self, *extra):
        if not self.llm.payloads and self.proc is None:
            await self.llm.start()
        env = base_env()
        env.update(STACKCHAN_LLM_BASE_URL=f"http://127.0.0.1:{self.llm.port}",
                   STACKCHAN_LLM_API_KEY="dummy", STACKCHAN_LLM_MODEL="gpt-4o-mini")
        self.proc = launch("run_device_emulator.py", "--port", self.api,
                           "--dashboard-port", self.dash, *memory(self.dash), *extra, *LIKE_DEVICE, env=env)
        self.tel = Telemetry(self.dash)
        await self.tel.start()
        for _ in range(100):
            try:
                await self.http.get("/inline")
                break
            except httpx.TransportError:
                await asyncio.sleep(0.1)

    async def get(self, path, **params):
        r = await self.http.get(path, params=params)
        return r, now()

    async def quiet(self):
        await self.tel.until(lambda f: not f["speaking"], 20)
        await self.get("/face", expression="0")
        await asyncio.sleep(0.15)

    async def face(self):
        await asyncio.sleep(0.2)
        return self.tel.last["expression"]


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


@item("E1", "発話の直後に表情変更、続けてもう一度発話し、最後に設定変更",
      "AI2:247-261, 581-595, 597-632, 1302-1326",
      "/speech(長文) → 発話中に /face?expression=5 → 応答後に /speech(短文) → 終了後 /setting",
      "/speech は再生開始で OK を返す。/face の応答は発話終了後。発話中は Happy、"
      "/face 後は Angry、次の発話中は Happy、終了後は Neutral (Angry に戻らない)。設定で顔は不変",
      "順序は 0.2 秒、表情は遷移後 0.2 秒以内")
async def e_queue(e: Emu, c: Checks):
    await e.quiet()
    r, t1 = await e.get("/speech", say="おはようございます。今日はとてもよい天気ですね。散歩に行きましょう。")
    c.eq("speech応答", (r.status_code, r.text), (200, "OK"))
    await asyncio.sleep(0.3)
    c.eq("応答時は発話中", e.tel.last["speaking"], True)
    c.eq("発話中の表情", e.tel.last["expression"], 1)
    face = asyncio.create_task(e.get("/face", expression="5"))
    end = await e.tel.until(lambda f: not f["speaking"], 25)
    r, t2 = await face
    c.eq("face応答", (r.status_code, r.text), (200, "OK"))
    c.ok("faceの応答は発話終了後", end is not None and t2 >= end - 0.2, end and t2 - end)
    c.eq("発話中ずっとHappy", {f["expression"] for f in e.tel.span(t1 + 0.2, (end or t2) - 0.1)}, {1})
    c.eq("face後", await e.face(), 5)
    await e.get("/speech", say="はい、わかりました。")
    await asyncio.sleep(0.25)
    c.eq("2回目の発話中", e.tel.last["expression"], 1)
    await e.tel.until(lambda f: not f["speaking"], 20)
    c.eq("2回目の終了後", await e.face(), 0)
    r, _ = await e.get("/setting", volume="300", speaker="99", led="on")
    c.eq("setting応答", (r.status_code, r.text), (200, "OK"))
    c.eq("setting後の顔", await e.face(), 0)


@item("E1", "表情の指定に不正な値が混ざる連続操作", "AI2:581-595",
      "/face に 4, 9, -1, 2abc, 5.9, ' 3', abc, 1, 空, 1, 引数なし を順に送る",
      "toInt() の規則: 範囲外は変化なし、先頭の数字だけ読む、数字なしは 0。応答は常に 200 OK",
      "完全一致")
async def e_badface(e: Emu, c: Checks):
    await e.quiet()
    for val, want in [("4", 4), ("9", 4), ("-1", 4), ("2abc", 2), ("5.9", 5), (" 3", 3),
                      ("abc", 0), ("1", 1), ("", 0), ("1", 1), (None, 0)]:
        r, _ = await e.get("/face", **({} if val is None else {"expression": val}))
        c.eq(f"応答 {val!r}", (r.status_code, r.text), (200, "OK"))
        c.eq(f"表情 {val!r}", await e.face(), want)


@item("E1", "誤ったメソッドと存在しないパスが混ざる操作", "AI2:231-245, 1059-1075",
      "GET /apikey_set?openai=abc → GET /role_set → GET /nothing → POST /face (フォーム) → POST /inline",
      "POST 専用の経路への GET は handleNotFound の 404 ページ (URI, Method, Arguments, 引数)。"
      "見出しは共通の HEAD。/face と /inline はメソッド指定なしの登録なので POST でも動く", "本文は部分一致")
async def e_methods(e: Emu, c: Checks):
    await e.quiet()
    r, _ = await e.get("/apikey_set", openai="abc")
    c.eq("状態1", r.status_code, 404)
    c.ok("本文1", "File Not Found\n\nURI: /apikey_set\nMethod: GET\nArguments: 1\n openai: abc\n"
         in r.text.replace("\r\n", "\n"), r.text[:300])
    r, _ = await e.get("/role_set")
    c.eq("状態2", r.status_code, 404)
    r, _ = await e.get("/nothing")
    c.eq("状態3", r.status_code, 404)
    c.ok("本文3", "<body>File Not Found\n\nURI: /nothing\nMethod: GET\nArguments: 0\n</body>"
         in r.text.replace("\r\n", "\n"), r.text[:300])
    c.ok("本文3の見出し", "<title>AIｽﾀｯｸﾁｬﾝ</title>" in r.text, r.text[:120])
    r = await e.http.post("/face", data={"expression": "4"})
    c.eq("POST /face", (r.status_code, r.text), (200, "OK"))
    c.eq("POST後の顔", await e.face(), 4)
    r = await e.http.post("/inline")
    c.eq("POST /inline", (r.status_code, r.text), (200, "this works as well"))


@item("E1", "考えている最中に表情を変える要求が来る会話", "AI2:308-343, 347-409, 1302-1326",
      "/chat (LLM は1.5秒、返答に改行) → 0.5秒後に /face?expression=2",
      "待つ間は Doubt と「考え中…」。返答の改行は空白になる。/face は返答の発話が終わってから"
      "処理され、最後は Sleepy。発話中は Happy。応答の見出しは共通の HEAD", "順序は 0.2 秒")
async def e_thinking(e: Emu, c: Checks):
    await e.quiet()
    await e.http.post("/role_set", content=b"")  # 一度は設定しないと、実機は答えない
    e.llm.reply = lambda m: e.llm.good("一行目です。\n二行目です。", 1.5)
    t0 = now()
    chat = asyncio.create_task(e.get("/chat", text="元気ですか"))
    await sleep_until(t0 + 0.5)
    face = asyncio.create_task(e.get("/face", expression="2"))
    await sleep_until(t0 + 1.2)
    c.eq("考え中の表情", e.tel.last["expression"], 3)
    c.eq("考え中の文", e.tel.last["speech_text"], "考え中…")
    r, tc = await chat
    c.eq("状態", r.status_code, 200)
    c.ok("本文", "<body>一行目です。 二行目です。</body>" in r.text, r.text[-120:])
    c.ok("本文の見出し", "<title>AIｽﾀｯｸﾁｬﾝ</title>" in r.text, r.text[:120])
    s = await e.tel.until(lambda f: f["speaking"], 2)
    c.ok("返答を発話", s is not None)
    end = await e.tel.until(lambda f: not f["speaking"], 20)
    r, tf = await face
    c.ok("faceの応答は発話終了後", end is not None and tf >= end - 0.2, end and tf - end)
    if s and end:
        c.eq("発話中の表情", {f["expression"] for f in e.tel.span(s + 0.1, end - 0.1)}, {1})
    c.eq("最後の表情", await e.face(), 2)


@item("E2", "役割を決めて6回続けて会話", "AI2:36-40, 347-390, 530-566",
      "/role_set → 返答を待たずに /chat を6回続けて呼ぶ",
      "前の返答の発話が終わってから次を処理 (busy にならない)。LLM に渡す履歴は system の後に"
      "質問と返答が交互。6回目は最初の質問と返答の組が捨てられ、2回目の質問から始まる", "完全一致")
async def e_history(e: Emu, c: Checks):
    await e.quiet()
    e.llm.reply = lambda m: e.llm.good("答" + m[-1]["content"][-1])
    await e.http.post("/role_set", content="あなたは猫です".encode(),
                      headers={"Content-Type": "text/plain"})
    e.llm.payloads.clear()
    for i in range(1, 7):
        r, _ = await e.get("/chat", text=f"問{i}")
        c.ok(f"返答{i}", f"<body>答{i}</body>" in r.text, r.text[-60:])

    def tail(msgs):
        i = max((k for k, m in enumerate(msgs) if m["role"] == "system"), default=-1)
        return msgs[i + 1:]
    c.eq("LLM呼び出し回数", len(e.llm.payloads), 6)
    if len(e.llm.payloads) == 6:
        p = e.llm.payloads
        c.ok("systemの内容", {"role": "system", "content": "あなたは猫です"} in p[0], p[0])
        c.eq("2回目の履歴", tail(p[1]), [U("問1"), A("答1"), U("問2")])
        want = []
        for i in range(2, 6):
            want += [U(f"問{i}"), A(f"答{i}")]
        c.eq("6回目の履歴", tail(p[5]), want + [U("問6")])


@item("E2", "役割の設定、会話、確認、消去", "AI2:203-218, 347-390, 530-579",
      "引用符と改行と<>を含む /role_set → /role_get → /chat 2回 → /role_get → 空の /role_set → /role_get",
      "文書は先頭に空の user、次に system。会話後の /role_get は最後に LLM へ送った全文"
      "(質問まで、最後の返答は含まない) を示し、見出しは共通の HEAD。空の設定で初期状態に戻る", "JSON として完全一致")
async def e_role(e: Emu, c: Checks):
    await e.quiet()
    e.llm.reply = lambda m: e.llm.good("にゃ")
    role = 'あなたは"猫"です。\n語尾は<にゃ>にします。'
    hdr = {"Content-Type": "text/plain;charset=UTF-8"}
    base = [BASE_USER, {"role": "system", "content": role}]
    r = await e.http.post("/role_set", content=role.encode(), headers=hdr)
    want = {"model": "gpt-4o-mini", "messages": base}
    c.eq("role_setの応答", pre_json(r.text), want)
    r, _ = await e.get("/role_get")
    c.eq("role_get 1", pre_json(r.text), want)
    c.ok("role_getの見出し", "<title>AIｽﾀｯｸﾁｬﾝ</title>" in r.text, r.text[:120])
    await e.get("/chat", text="名前は")
    await e.get("/chat", text="年は")
    r, _ = await e.get("/role_get")
    c.eq("会話後のrole_get", pre_json(r.text),
         {"model": "gpt-4o-mini", "messages": base + [U("名前は"), A("にゃ"), U("年は")]})
    r = await e.http.post("/role_set", content=b"", headers=hdr)
    empty = {"model": "gpt-4o-mini", "messages": [BASE_USER]}
    c.eq("空の設定", pre_json(r.text), empty)
    r, _ = await e.get("/role_get")
    c.eq("最後のrole_get", pre_json(r.text), empty)


@item("E3", "LLM の障害が続いたあとの復旧", "AI2:263-343, 347-409",
      "/chat ×3。LLM は1回目 500、2回目は 200 で JSON でない本文、3回目は正常",
      "1回目「わかりません」、2回目「エラーです」。それぞれ Sad で約1秒吹き出しに出してから応答し、"
      "同じ文を発話する。3回目の LLM 入力には両方の文が返答として残る", "表示時間 0.8-1.5 秒")
async def e_failure(e: Emu, c: Checks):
    await e.quiet()
    await e.http.post("/role_set", content="簡潔に".encode(), headers={"Content-Type": "text/plain"})
    e.llm.payloads.clear()
    seq = iter([(500, '{"error":{"message":"x"}}', 0.1), (200, "<html>busy</html>", 0.1)])
    e.llm.reply = lambda m: next(seq, None) or e.llm.good("直りました")
    for q, want in (("一", "わかりません"), ("二", "エラーです")):
        await e.tel.until(lambda f: not f["speaking"], 15)
        await asyncio.sleep(0.3)
        t0 = now()
        r, t1 = await e.get("/chat", text=q)
        c.ok(f"{want}: 本文", f"<body>{want}</body>" in r.text, r.text[-80:])
        sad = [t for t, f in e.tel.frames if t0 <= t <= t1 + 0.05
               and f["expression"] == 4 and f["speech_text"] == want]
        dur = sad[-1] - sad[0] if sad else 0
        c.ok(f"{want}: Sadで約1秒表示", 0.8 <= dur <= 1.5, round(dur, 2))
        s = await e.tel.until(lambda f: f["speaking"], 1.5)
        c.ok(f"{want}: 発話する", s is not None)
        await asyncio.sleep(0.15)
        c.eq(f"{want}: 発話中の表情", e.tel.last["expression"], 1)
    r, _ = await e.get("/chat", text="三")
    c.ok("復旧後の本文", "<body>直りました</body>" in r.text, r.text[-80:])
    c.eq("復旧時の履歴", [m for m in e.llm.payloads[-1] if m["role"] != "system" and m["content"]],
         [U("一"), A("わかりません"), U("二"), A("エラーです"), U("三")])


@item("E3", "首を動かしながらの長い発話", "AI2:705-741, 743-760, 1302-1326",
      "待機動作のまま3秒観察 → /speech(長文) → 発話が終わるまで観察",
      "発話中も servo タスクは止まらず首が動く。左右は中心±15度、上下は幅20度以内。"
      "setSpeedForAllServos(30) と 2次の加減速なので最高速度は約60度/秒",
      "角度 1.5 度、速度 20%")
async def e_idle(e: Emu, c: Checks):
    await e.quiet()
    t0 = now()
    await asyncio.sleep(3)
    await e.get("/speech", say="むかしむかし、あるところに、おじいさんとおばあさんが住んでいました。"
                               "おじいさんは山へしばかりに、おばあさんは川へせんたくに行きました。")
    s = await e.tel.until(lambda f: f["speaking"], 2) or now()
    end = await e.tel.until(lambda f: not f["speaking"], 30) or now()
    talk, full = e.tel.span(s + 0.1, end - 0.1), e.tel.span(t0, end)
    pans = [math.degrees(f["pan"]) for f in full]
    tilts = [pitch(f) for f in full]
    c.ok("左右は±15度以内", max(map(abs, pans)) <= 16.5, max(map(abs, pans)))
    c.ok("上下は幅20度以内", max(tilts) - min(tilts) <= 21.5, max(tilts) - min(tilts))
    move = max((max(v) - min(v) for v in ([math.degrees(f["pan"]) for f in talk],
                                          [pitch(f) for f in talk]) if v), default=0)
    c.ok("発話中も動く", move >= 2, move)
    vmax = max(max(abs(math.degrees(f["pan_vel"])), abs(math.degrees(f["tilt_vel"]))) for f in full)
    c.ok("最高速度は約60度/秒以下", vmax <= 72, vmax)


@item("E4", "役割を設定して電源を入れ直す", "AI2:507-527, 551-556, 1077-1098",
      "/role_set → /role_get → 再起動 → /role_get → /chat",
      "役割は SPIFFS の /data.json に残り、再起動後の /role_get と LLM への system に現れる",
      "完全一致")
async def e_reboot(e: Emu, c: Checks):
    role = "あなたは宇宙飛行士です"
    r = await e.http.post("/role_set", content=role.encode(), headers={"Content-Type": "text/plain"})
    want = [{"role": "system", "content": role}]

    def systems(d):
        return [m for m in (d or {}).get("messages", []) if m["role"] == "system"]
    c.eq("再起動前", systems(pre_json((await e.get("/role_get"))[0].text)), want)
    await asyncio.sleep(0.5)
    await asyncio.to_thread(stop, e.proc)
    await e.start()
    c.eq("再起動後", systems(pre_json((await e.get("/role_get"))[0].text)), want)
    await e.get("/chat", text="こんにちは")
    c.ok("LLMのsystem", want[0] in (e.llm.payloads or [[]])[-1], (e.llm.payloads or [[]])[-1])


# ------------------------------------------------------------------ M5Stack 遠隔操作
class Remote:
    """遠隔操作サーバー役。本体 (シミュレータ) が接続してくる。"""

    def __init__(self):
        self.port, self.dash = free_port(), free_port()
        self.ws, self.conns, self.inbox = None, [], []

    async def start(self):
        async def handler(ws):
            self.ws = ws
            self.conns.append((now(), ws.request.path, ws.request.headers.get("Authorization")))
            try:
                async for m in ws:
                    self.inbox.append((now(), m))
            except Exception:
                pass
        await serve(handler, "127.0.0.1", self.port)
        launch("run_web_dashboard.py", "--port", self.dash, "--profile", "m5stack",
               *memory(self.dash), "--server-url", f"http://127.0.0.1:{self.port}")
        self.tel = Telemetry(self.dash)
        await self.tel.start()
        end = now() + 15
        while not self.conns and now() < end:
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.5)

    async def send(self, kind, body=b"", length=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode()
        n = len(body) if length is None else length
        await self.ws.send(bytes([kind]) + n.to_bytes(4, "big") + body)

    async def text(self, name, content):
        await self.send(0x07, {"name": name, "content": content})

    async def receive(self, since, pred, timeout=2.0):
        end = now() + timeout
        while now() < end:
            for t, m in self.inbox:
                if t >= since and pred(m):
                    return m
            await asyncio.sleep(0.02)
        return None

    async def neutral(self):
        eye = {"x": 0, "y": 0, "rotation": 0, "weight": 100, "size": 0}
        await self.send(0x03, {"leftEye": eye, "rightEye": eye, "mouth": {**eye, "weight": 0}})
        await asyncio.sleep(0.3)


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


@item("S1", "表示中のメッセージに次のメッセージが重なる",
      "FW apps/app_avatar/app_avatar.cpp:27-41,188-203; stackchan/modifiers/timed.h:20-128; speaking.h:48-75; hal/hal_ws_avatar.cpp:372-396",
      "0秒 Aki「Hello, everyone」→ 1.5秒 壊れた JSON → 3秒 Ken「well hello there」",
      "「名前 says: 内容」を表示。「Hello,」は単語が一致せず喜ばない。壊れた JSON は無視。"
      "3秒で次の文に変わり Happy の目。最初のメッセージの6秒タイマーが次の文も消す", "0.4 秒")
async def r_overlap(d: Remote, c: Checks):
    await d.neutral()
    t0 = now()
    await d.text("Aki", "Hello, everyone")
    await sleep_until(t0 + 1.0)
    c.eq("1秒の文", d.tel.last["speech_text"], "Aki says: Hello, everyone")
    c.eq("1秒の目", eye(d.tel.last).get("weight"), 100)
    await sleep_until(t0 + 1.5)
    await d.send(0x07, '{"name": "X", "content": ')
    await sleep_until(t0 + 2.6)
    c.eq("壊れたJSONの後", d.tel.last["speech_text"], "Aki says: Hello, everyone")
    c.eq("2.6秒の口", eye(d.tel.last, "mouth").get("weight"), 0)
    await sleep_until(t0 + 3)
    await d.text("Ken", "well hello there")
    await sleep_until(t0 + 4)
    c.eq("4秒の文", d.tel.last["speech_text"], "Ken says: well hello there")
    c.eq("4秒の目", eye(d.tel.last).get("weight"), 72)
    await sleep_until(t0 + 5.5)
    c.eq("5.5秒の文", d.tel.last["speech_text"], "Ken says: well hello there")
    c.eq("5.5秒の目", eye(d.tel.last).get("weight"), 100)
    m = [eye(f, "mouth").get("weight", 0) for f in d.tel.span(t0 + 3.1, t0 + 4.9)]
    c.ok("話す間の口 40-80 と 0-20", m and max(m) >= 40 and max(m) <= 80 and min(m) <= 20, (min(m), max(m)))
    await sleep_until(t0 + 6.5)
    c.eq("6.5秒の文", d.tel.last["speech_text"], "")


@item("S1", "欠けた項目、型違い、範囲外が混ざる顔の操作",
      "FW stackchan/json/json_helper.cpp:16-64; avatar/avatar/elements/element.h:27-50, feature.h:20-42; hal/hal_ws_avatar.cpp:311-319",
      "左目を設定 → 壊れた JSON → 一部だけ、文字列、範囲外の値 → 小数 → 長さ欄が0の正しい JSON",
      "x と y は両方そろったときだけ有効。整数でない値は無視。値は範囲に丸める"
      "(位置±100、開き0-100、大きさ±100)。長さ欄は使わない", "完全一致")
async def r_avatar(d: Remote, c: Checks):
    await d.neutral()
    await d.send(0x03, {"leftEye": {"x": 40, "y": -30, "rotation": 100, "weight": 60, "size": 20}})
    await d.send(0x03, '{"leftEye": {"weight": 5')
    await asyncio.sleep(0.4)
    c.eq("左目", eye(d.tel.last), {"x": 40, "y": -30, "rotation": 100, "weight": 60, "size": 20})
    await d.send(0x03, {"leftEye": {"x": 90},
                        "rightEye": {"x": 10, "y": 500, "weight": "55", "size": 250},
                        "mouth": {"weight": 150}})
    await d.send(0x03, '{"leftEye": {"weight": 30.5}}')
    await asyncio.sleep(0.4)
    f = d.tel.last
    c.eq("左目は不変", eye(f), {"x": 40, "y": -30, "rotation": 100, "weight": 60, "size": 20})
    c.eq("右目", eye(f, "right_eye"), {"x": 10, "y": 500, "rotation": 0, "weight": 100, "size": 100})
    m = eye(f, "mouth")
    c.eq("口", m.get("weight"), 100)
    await d.send(0x03, {"mouth": {"weight": 35}}, length=0)
    await asyncio.sleep(0.4)
    c.eq("長さ欄0", eye(d.tel.last, "mouth").get("weight"), 35)


@item("S1", "続けて2回あいさつする",
      "FW stackchan/modifiers/timed.h:66-99; apps/app_avatar/app_avatar.cpp:197-202",
      "0秒「hello」→ 1秒「hi」",
      "1回目は2秒後に元の Neutral、2回目は開始時の表情 (Happy) を覚えているので、"
      "3秒後に Happy に戻り、そのまま残る", "0.4 秒")
async def r_hello2(d: Remote, c: Checks):
    await d.neutral()
    t0 = now()
    await d.text("Aki", "hello")
    await sleep_until(t0 + 1)
    c.eq("0.9秒の目", eye(d.tel.last).get("weight"), 72)
    await d.text("Aki", "Hi again")
    await sleep_until(t0 + 1.6)
    c.eq("1.6秒の目", eye(d.tel.last).get("weight"), 72)
    await sleep_until(t0 + 2.5)
    c.eq("2.5秒の目", eye(d.tel.last).get("weight"), 100)
    await sleep_until(t0 + 3.5)
    c.eq("3.5秒の目", eye(d.tel.last).get("weight"), 72)
    await sleep_until(t0 + 5)
    c.eq("5秒の目", eye(d.tel.last).get("weight"), 72)


def kf(ms, y, p, left, right, eyes=100, mouth=0, speed=600):
    e = {"x": 0, "y": 0, "rotation": 0, "weight": eyes, "size": 0}
    return {"leftEye": e, "rightEye": e, "mouth": {**e, "weight": mouth},
            "yawServo": {"angle": y * 10, "speed": speed}, "pitchServo": {"angle": p * 10, "speed": speed},
            "leftRgbColor": left, "rightRgbColor": right, "durationMs": ms}


@item("S2", "ダンスの途中に壊れたダンス命令が届く",
      "FW stackchan/json/json_helper.cpp:178-230; apps/app_avatar/app_avatar.cpp:205-214; stackchan/animation/animation.cpp:12-93",
      "3場面のダンス → 0.5秒 途中で切れた JSON → 0.6秒 配列でない JSON → 0.7秒 空の配列",
      "3つとも無視され、元のダンスが最後まで進む。終わった後は最後の顔、LED、角度が残る",
      "角度 2.5 度、LED ±2、時刻 0.4 秒")
async def r_dance_bad(d: Remote, c: Checks):
    await d.neutral()
    t0 = now()
    await d.send(0x14, [kf(1200, 20, 40, "#FF0000", "#0000FF", 80, 20),
                        kf(1300, -20, 20, "#00FF00", "#102030", 50, 60),
                        kf(700, 0, 30, "#646464", "#FF8000", 90, 0)])
    await sleep_until(t0 + 0.5)
    await d.send(0x14, '[{"leftRgbColor": "#FFFFFF", "durationMs"')
    await sleep_until(t0 + 0.6)
    await d.send(0x14, kf(100, 60, 60, "#FFFFFF", "#FFFFFF"))
    await sleep_until(t0 + 0.7)
    await d.send(0x14, [])
    for t, y, p, l, r, e in ((1.05, 20, 40, "#FF0000", "#0000FF", 80),
                             (2.3, -20, 20, "#00FF00", "#102030", 50),
                             (4.2, 0, 30, "#646464", "#FF8000", 90)):
        await sleep_until(t0 + t)
        f = d.tel.last
        led_eq(c, f"{t}秒のLED", f, l, r)
        c.near(f"{t}秒の左右", yaw(f), y, 2.5)
        c.near(f"{t}秒の上下", pitch(f), p, 2.5)
        c.eq(f"{t}秒の目", eye(f).get("weight"), e)


@item("S2", "ダンスの途中で、項目を省いた別のダンスに替える",
      "FW apps/app_avatar/app_avatar.cpp:208-213; stackchan/animation/animation.h:21-76; json_helper.cpp:145-230; motion/servo.cpp:140-150; hal/hal_servo.cpp:349",
      "3場面のダンス(1.2秒ずつ) → 0.8秒 LED と左右の首だけを書いた1場面のダンス(0.5秒)",
      "前のダンスは止まり再開しない。省いた顔の部品は 0 (目は閉じる)、省いた首は角度0速度0で"
      "下限の3度へゆっくり動く", "角度 2.5 度、LED ±2")
async def r_dance_swap(d: Remote, c: Checks):
    await d.neutral()
    t0 = now()
    await d.send(0x14, [kf(1200, 25, 45, "#FF0000", "#FF0000", 100, 50),
                        kf(1200, 40, 50, "#00FF00", "#00FF00", 100, 50),
                        kf(1200, 45, 50, "#0000FF", "#0000FF", 100, 50)])
    await sleep_until(t0 + 0.8)
    t1 = now()
    await d.send(0x14, [{"yawServo": {"angle": -300, "speed": 600},
                         "leftRgbColor": "#643200", "rightRgbColor": "#003264", "durationMs": 500}])
    await sleep_until(t1 + 0.4)
    f = d.tel.last
    c.eq("替えた直後の目と口", (eye(f).get("weight"), eye(f, "right_eye").get("weight"),
                               eye(f, "mouth").get("weight")), (0, 0, 0))
    c.ok("上下はまだ動いている途中", 8 < pitch(f) < 44, pitch(f))
    await sleep_until(t1 + 3.6)
    f = d.tel.last
    led_eq(c, "3.6秒後のLED", f, "#643200", "#003264")
    c.near("3.6秒後の左右", yaw(f), -30, 2.5)
    c.near("3.6秒後の上下", pitch(f), 3, 2.5)
    c.eq("3.6秒後の目", eye(f).get("weight"), 0)


@item("S2", "ダンス中に「hello」が届く",
      "FW stackchan/modifiers/timed.h:66-99; speaking.h:48-75; animation/animation.cpp:12-40; avatar/skins/default/eyes.cpp:84-123",
      "目40・口60 の長い1場面(5秒) → 0.8秒「hello」",
      "2秒間は Happy の目 (開き72、左目の回転1550)。終わると Neutral の目 (100, 0) と口 0 に"
      "なり、ダンスの場面の値 (40, 60) には戻らない。LED はダンスのまま", "0.4 秒")
async def r_dance_hello(d: Remote, c: Checks):
    await d.neutral()
    t0 = now()
    await d.send(0x14, [kf(5000, 10, 30, "#280050", "#280050", 40, 60)])
    await sleep_until(t0 + 0.7)
    c.eq("場面の目と口", (eye(d.tel.last).get("weight"), eye(d.tel.last, "mouth").get("weight")), (40, 60))
    await sleep_until(t0 + 0.8)
    await d.text("Aki", "hello")
    await sleep_until(t0 + 1.8)
    f = d.tel.last
    c.eq("喜ぶ目", (eye(f).get("weight"), eye(f).get("rotation")), (72, 1550))
    c.eq("文", f["speech_text"], "Aki says: hello")
    for t in (3.3, 4.6):
        await sleep_until(t0 + t)
        f = d.tel.last
        c.eq(f"{t}秒の目", (eye(f).get("weight"), eye(f).get("rotation")), (100, 0))
        c.eq(f"{t}秒の口", eye(f, "mouth").get("weight"), 0)
        led_eq(c, f"{t}秒のLED", f, "#280050", "#280050")


@item("S3", "同じ目標を細かく送り続ける操縦",
      "FW apps/app_avatar/app_avatar.cpp:119-123,291-303; stackchan/motion/servo.cpp:93-156",
      "正面で静止 → 左60度、速度150 を 0.1秒ごとに10回 (間に顔の操作を挟む)",
      "2秒以内に続く命令では速度を引き継ぐので、1回だけ送ったときと同じ動き"
      " (臨界減衰、ω=√24.4): 1.0秒で約57度、最後は60度", "1.0秒で 48-62 度、最後 ±2.5 度")
async def r_stream(d: Remote, c: Checks):
    await d.neutral()
    await d.send(0x04, {"yawServo": {"angle": 0, "speed": 700}, "pitchServo": {"angle": 400, "speed": 700}})
    await asyncio.sleep(2.4)
    c.near("開始の左右", yaw(d.tel.last), 0, 2)
    t0 = now()
    for i in range(10):
        await sleep_until(t0 + i * 0.1)
        await d.send(0x04, {"yawServo": {"angle": 600, "speed": 150}})
        await d.send(0x03, {"mouth": {"weight": i * 10}})
    await sleep_until(t0 + 1.0)
    y = yaw(d.tel.last)
    c.ok("1.0秒で48-62度", 48 <= y <= 62, y)
    half = yaw(d.tel.at(t0 + 0.34))
    c.ok("0.34秒で15-42度", 15 <= half <= 42, half)
    await sleep_until(t0 + 2.6)
    c.near("最後の左右", yaw(d.tel.last), 60, 2.5)
    c.near("上下は不変", pitch(d.tel.last), 40, 2.5)
    c.eq("口", eye(d.tel.last, "mouth").get("weight"), 90)


@item("S3", "名前の設定、確認、カメラ、切断と再接続",
      "FW hal/hal_ws_avatar.cpp:110-112,151-190,268-300,336-371,527-550,564-596",
      "名前の設定 → 未知の種類、短すぎる命令、テキスト → 名前の取得 → Ping → カメラ開始と停止 → "
      "5秒以上つないだ後にサーバーが切断 → 再接続後に名前の取得",
      "0x0E に名前、0x11 は本文なし、カメラは決まった文を返す。前回の接続から5秒たっているので"
      "切断後すぐ (0.25秒間隔の確認) つなぎ直し、hello を送る。名前は残る", "再接続は 1.5 秒以内")
async def r_session(d: Remote, c: Checks):
    path, auth = d.conns[0][1:]
    c.eq("接続先", path, "/stackChan/ws?deviceType=StackChan")
    c.eq("認証", auth, "hi-stack-chan")

    def is_hello(m):
        try:
            return isinstance(m, str) and json.loads(m) == {"type": "hello", "msg": "Hello from StackChan!"}
        except ValueError:
            return False
    c.ok("最初の hello", d.inbox and is_hello(d.inbox[0][1]), d.inbox[:1])
    name = "はなこ1号"
    want = b"\x0e" + len(name.encode()).to_bytes(4, "big") + name.encode()
    y0 = yaw(d.tel.last)
    await d.send(0x0D, name)
    await d.send(0x55, b"???")
    await d.ws.send(b"\x04\x00\x00")
    await d.send(0x04)
    await d.ws.send("hello device")
    t = now()
    await d.send(0x0E)
    c.eq("名前", await d.receive(t, lambda m: m[:1] == b"\x0e"), want)
    t = now()
    await d.send(0x10)
    c.eq("Pong", await d.receive(t, lambda m: m[:1] == b"\x11"), b"\x11\0\0\0\0")
    t = now()
    await d.send(0x05)
    c.eq("カメラ開始", await d.receive(t, lambda m: isinstance(m, str)), "camera stream started")
    t = now()
    await d.send(0x06)
    c.eq("カメラ停止", await d.receive(t, lambda m: isinstance(m, str)), "camera stream stopped")
    c.near("首は不変", yaw(d.tel.last), y0, 1.5)
    await sleep_until(d.conns[-1][0] + 6)
    n, t = len(d.conns), now()
    await d.ws.close()
    while len(d.conns) == n and now() < t + 9:
        await asyncio.sleep(0.02)
    dt = d.conns[-1][0] - t if len(d.conns) > n else None
    c.ok("1.5秒以内に再接続", dt is not None and dt <= 1.5, dt)
    if dt is not None:
        c.ok("再接続後の hello", await d.receive(t, is_hello) is not None)
        t = now()
        await d.send(0x0E)
        c.eq("再接続後の名前", await d.receive(t, lambda m: m[:1] == b"\x0e"), want)


@item("S3", "ダンス、メッセージ、ダンスの順に送る",
      "FW apps/app_avatar/app_avatar.cpp:205-214; stackchan/utils/object_pool.h (create/destroy の番号再利用)",
      "短いダンス → 終了後にメッセージ → 1秒後に短いダンス → メッセージから8秒まで観察",
      "終わったダンスの番号を消さずに覚えていて、その番号を吹き出しのタイマーが再利用する。次の"
      "ダンスがそれを取り除くので、吹き出しは6秒を過ぎても消えない。LED は次のダンスの色", "完全一致")
async def r_pool(d: Remote, c: Checks):
    await d.neutral()
    await d.send(0x14, [kf(300, 0, 30, "#FF0000", "#FF0000")])
    await asyncio.sleep(1.0)
    t0 = now()
    await d.text("Ken", "see you")
    await sleep_until(t0 + 1)
    c.eq("1秒の文", d.tel.last["speech_text"], "Ken says: see you")
    await d.send(0x14, [kf(300, 0, 30, "#003200", "#003200")])
    await sleep_until(t0 + 5)
    c.eq("5秒の文", d.tel.last["speech_text"], "Ken says: see you")
    led_eq(c, "5秒のLED", d.tel.last, "#003200", "#003200")
    await sleep_until(t0 + 8)
    c.eq("8秒の文", d.tel.last["speech_text"], "Ken says: see you")


# ------------------------------------------------------------------ M5Stack MCP
class Mcp:
    def __init__(self):
        self.dash, self.n, self.session = free_port(), 0, None
        self.http = httpx.AsyncClient(timeout=15, trust_env=False)

    async def start(self):
        launch("run_web_dashboard.py", "--port", self.dash, "--profile", "m5stack",
               *memory(self.dash))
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


@item("M", "首を動かしながら角度を読み、LED を変える",
      "FW hal/hal_mcp.cpp:28-93; stackchan/motion/servo.cpp:93-109,158-196; hal/hal_servo.cpp:98-113",
      "左60度へ速度150 → 0.35秒で角度を読む → LED 青 → 到着後に読む → 上下だけ → 右へ",
      "set は待たずに true。途中の角度 (約31度) が読める。省いた軸は動かず、LED は動きを妨げない",
      "途中 12-50 度、到着 ±1 度")
async def m_move(m: Mcp, c: Checks):
    c.eq("準備", await m.call("set_head_angles", yaw=0, pitch=20, speed=800), "true")
    await asyncio.sleep(1.5)
    t0 = now()
    c.eq("移動", await m.call("set_head_angles", yaw=60), "true")
    c.ok("待たずに返る", now() - t0 < 0.3, now() - t0)
    await sleep_until(t0 + 0.35)
    y, _ = await m.angles()
    c.ok("途中の角度", y is not None and 12 <= y <= 50, y)
    c.eq("LED", await m.call("set_led_color", blue=168), "true")
    await sleep_until(t0 + 2.6)
    y, p = await m.angles()
    c.near("到着の左右", y, 60, 1)
    c.near("到着の上下", p, 20, 1)
    c.eq("LEDの色", leds(m.tel.last), ({(0, 0, 168)}, {(0, 0, 168)}))
    await m.call("set_head_angles", pitch=45, speed=500)
    await asyncio.sleep(1.3)
    y, p = await m.angles()
    c.near("上下だけ: 左右", y, 60, 1)
    c.near("上下だけ: 上下", p, 45, 1)
    await m.call("set_head_angles", yaw=-30, pitch=0, speed=500)
    await asyncio.sleep(1.5)
    y, p = await m.angles()
    c.near("右へ", y, -30, 1)
    c.near("上下の下限は3度", p, 3, 1)


@item("M", "移動中に誤った引数の呼び出しが続く",
      "XZ:565-627; xiaozhi-esp32/main/mcp_server.h (Property::Validate); FW hal/hal_mcp.cpp:43-93",
      "移動開始 → 範囲外、文字列、null、遅すぎる速度、LED の範囲外、存在しないツール → 到着を確認 → "
      "小数の角度 → LED 赤の後に緑だけ指定",
      "すべて -32602 と決まった文で断り、片方の軸が正しくても動かさない。元の移動は続く。"
      "小数は切り捨て。省いた色は 0", "角度 ±1 度、文は完全一致")
async def m_errors(m: Mcp, c: Checks):
    await m.call("set_led_color")
    await m.call("set_head_angles", yaw=0, pitch=20, speed=800)
    await asyncio.sleep(1.2)
    t0 = now()
    await m.call("set_head_angles", yaw=50, pitch=30, speed=150)
    for tool, args, msg in (
        ("set_head_angles", dict(yaw=-20, pitch=95), "Property 'pitch': value 95 exceeds maximum 90"),
        ("set_head_angles", dict(yaw="10"), "Invalid type for argument: yaw"),
        ("set_head_angles", dict(yaw=-10, pitch=None), "Invalid type for argument: pitch"),
        ("set_head_angles", dict(yaw=-10, speed=50), "Property 'speed': value 50 is below minimum 100"),
        ("set_led_color", dict(green=10, red=200), "Property 'red': value 200 exceeds maximum 168"),
        ("dance", {}, "Unknown tool: self.robot.dance"),
    ):
        c.eq(f"{tool} {args}", await m.call(tool, **args), (-32602, msg))
    await sleep_until(t0 + 2.6)
    y, p = await m.angles()
    c.near("到着の左右", y, 50, 1)
    c.near("到着の上下", p, 30, 1)
    c.eq("LEDは不変", leds(m.tel.last), ({(0, 0, 0)}, {(0, 0, 0)}))
    c.eq("小数の指定", await m.call("set_head_angles", yaw=20.9, speed=700), "true")
    await m.call("set_led_color", red=168)
    await asyncio.sleep(0.5)
    await m.call("set_led_color", green=50)
    await asyncio.sleep(0.8)
    c.near("小数の後", (await m.angles())[0], 20, 1)
    c.eq("緑だけ", leds(m.tel.last), ({(0, 50, 0)}, {(0, 50, 0)}))


@item("M", "リマインダーを並べて作り、時間切れと停止を確認",
      "FW hal/hal_mcp.cpp:95-147; apps/common/reminder/reminder.cpp:33-93",
      "2秒 (空の文) → 1秒の繰り返し (引用符入り) → 既定値 → 不正な時間 → 一覧 → 2.8秒後に一覧 → 停止",
      "番号は1ずつ増える。空の文は Time's up!。一覧は作成順で duration_ms、引用符はそのまま。"
      "繰り返しは残り、2秒のものは消える。無い番号の停止も true", "文字列の完全一致")
async def m_reminder(m: Mcp, c: Checks):
    t0 = now()
    a = await m.call("create_reminder", duration_seconds=2, message="")
    try:
        a = int(a)
    except (TypeError, ValueError):
        c.ok("番号", False, a)
        return
    c.eq("番号2", await m.call("create_reminder", duration_seconds=1, message='say "hi"', repeat=True), str(a + 1))
    c.eq("時間0", await m.call("create_reminder", duration_seconds=0),
         (-32602, "Property 'duration_seconds': value 0 is below minimum 1"))
    c.eq("番号3", await m.call("create_reminder"), str(a + 2))

    def row(i, ms, msg, rep):
        return f'{{"id": {i}, "duration_ms": {ms}, "message": "{msg}", "repeat": {rep}}}'
    r1, r2, r3 = (row(a, 2000, "Time's up!", "false"), row(a + 1, 1000, 'say "hi"', "true"),
                  row(a + 2, 60000, "Time's up!", "false"))
    c.eq("一覧1", await m.call("get_reminders"), f"[{r1}, {r2}, {r3}]")
    await sleep_until(t0 + 2.8)
    c.eq("一覧2", await m.call("get_reminders"), f"[{r2}, {r3}]")
    c.eq("停止", await m.call("stop_reminder", id=a + 1), "true")
    c.eq("無い番号", await m.call("stop_reminder", id=9999), "true")
    c.eq("番号なし", await m.call("stop_reminder"), "true")
    c.eq("一覧3", await m.call("get_reminders"), f"[{r3}]")
    await m.call("stop_reminder", id=a + 2)
    c.eq("一覧4", await m.call("get_reminders"), "[]")


@item("M", "ツール一覧の途中取得と、形の崩れた要求",
      "XZ:382-469, 498-563",
      "initialize → cursor 付き tools/list → 無い cursor → 未知の method → params なし、name なし、"
      "arguments が配列の tools/call → 正しい呼び出し",
      "版は常に 2024-11-05。cursor のツールから始まる。誤りは -32603 / -32601 / -32602 と決まった文",
      "完全一致")
async def m_protocol(m: Mcp, c: Checks):
    c.eq("版", (m.init.get("result") or {}).get("protocolVersion"), "2024-11-05")
    r = await m.rpc("tools/list", {"cursor": "self.robot.set_led_color"})
    names = [t["name"] for t in (r.get("result") or {}).get("tools", [])]
    c.eq("cursorからの一覧", names[:2], ["self.robot.set_led_color", "self.robot.create_reminder"])
    c.eq("無いcursor", outcome(await m.rpc("tools/list", {"cursor": "self.none"})),
         (-32603, "Failed to add tool  because of payload size limit"))
    c.eq("未知のmethod", outcome(await m.rpc("robot/dance", {})), (-32601, "Method not implemented: robot/dance"))
    c.eq("paramsなし", outcome(await m.rpc("tools/call")), (-32602, "Missing params"))
    c.eq("nameなし", outcome(await m.rpc("tools/call", {"arguments": {}})), (-32602, "Missing tool name"))
    c.eq("argumentsが配列", outcome(await m.rpc(
        "tools/call", {"name": "self.robot.get_head_angles", "arguments": []})),
        (-32602, "Invalid arguments: expected object"))
    r = outcome(await m.rpc("tools/call", {"name": "self.robot.get_head_angles"}))
    c.ok("argumentsなしの正しい呼び出し", isinstance(r, str) and re.fullmatch(
        r'\{"yaw": -?\d+, "pitch": -?\d+\}', r), r)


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
            await asyncio.wait_for(i["fn"](target, c), 60)
        except Exception as ex:
            c.bad.append(f"実行中の例外 {type(ex).__name__}: {ex}")
        i["result"] = c.bad


async def main():
    ready, go = asyncio.Semaphore(0), asyncio.Event()
    groups = {"E1": Emu(), "E2": Emu(), "E3": Emu(), "E4": Emu(),
              "S1": Remote(), "S2": Remote(), "S3": Remote(), "M": Mcp()}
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
    rows = results()
    for row in rows:
        print(f"{row['state']}: {row['name']} | {row['got']}")
    print(f"合計 {sum(row['state'] == '一致' for row in rows)}/{len(rows)}")
    if args.json:
        args.json.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
