"""公式ファームウェアのコードと、シミュレータの外から見える動作を照合する。

    uv run python evaluation/compat_check.py [--json artifacts/compat.json]

1項目が1つの動作で、結果は「一致」「不一致」「未対応」。点数は 一致 / 全項目で、対象ごとにも出す。
期待値は次の版の公式コードから書いた。シミュレータのコードや tests/ からは写さない。

    robo8080/AI_StackChan2 3022de6   M5Unified_AI_StackChan/src/main.cpp
    m5stack/StackChan 0ba4c6b        firmware/main
    78/xiaozhi-esp32 v2.5.2          main/mcp_server.cc
    ronron-gh/AI_StackChan_Ex 3e52c1b  firmware/src (ex_check*.py, ex_live_check*.py)

部分ごとに別のプロセスで並行に動かす。--part で一部だけ、--port で使うポートの先頭を
変えられる。項目の決まりは evaluation/規則.md を参照。
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import io
import itertools
import json
import os
import math
import statistics as st
import sys
import time
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response
from PIL import Image
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from stackchan_sim.console import print_safely
from stackchan_sim.m5stack_motion import read_head, spring_for_speed
from stackchan_sim.web.compat import create_compat_app
from stackchan_sim.web.device_memory import DeviceMemory
from stackchan_sim.web.listening import run_precisely
from stackchan_sim.web.m5stack_agent import AgentClient
from stackchan_sim.web.m5stack_remote import RemoteClient
from stackchan_sim.web.server import ConnectionManager, create_app
from stackchan_sim.web.simloop import SimLoop

PORT = 18000  # 先頭のポート。--port で変わる
RESULTS: list[dict] = []
def rec(area, name, source, ok, got=""):
    RESULTS.append(dict(area=area, name=name, source=source,
                        state={True: "一致", False: "不一致", None: "未対応"}[ok], got=str(got)[:160]))

async def item(area, name, source, coro):
    try:
        out = await coro
        ok, got = out if isinstance(out, tuple) else (out, "")
    except Exception as e:
        ok, got = False, f"{type(e).__name__}: {e}"
    rec(area, name, source, bool(ok), got)

async def start(app, port):
    s = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    s.install_signal_handlers = lambda: None
    t = asyncio.create_task(s.serve())
    while not s.started: await asyncio.sleep(.02)
    return s, t

async def until(cond, timeout=10):
    t0 = time.perf_counter()
    while not cond():
        if time.perf_counter() - t0 > timeout: return False
        await asyncio.sleep(.01)
    return True

# ---- 1. AI_StackChan2 -------------------------------------------------------
async def ai2():
    seen, mode = [], {"v": "ok"}
    async def backend(messages):
        seen.append(messages); await asyncio.sleep(.3)
        if mode["v"] == "fail": raise RuntimeError
        if mode["v"] == "garbage": return json.loads("<html>")["choices"]
        return "一行目\n二行目"
    m = ConnectionManager(); sim = SimLoop(m.broadcast)
    sim.like_device = bool(os.environ.get("CHECK_LIKE_DEVICE"))
    sim.set_role("")  # 実機は一度も役割を設定していないと答えない (scenario_check_2.py で確かめる)
    servers = [await start(create_app(sim=sim, manager=m), PORT),
               await start(create_compat_app(sim, backend), PORT + 1)]
    A = "HTTP (AI_StackChan2)"
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORT + 1}", timeout=30) as h:
        def typ(r, t): return r.headers["content-type"] == t
        async def simple(path, t, body=None, method="GET", **k):
            r = await h.request(method, path, **k)
            return r.status_code == 200 and typ(r, t) and (body is None or r.text == body), (r.status_code, r.text)
        await item(A, "/ が 200 の HTML を返す", "main.cpp:227", simple("/", "text/html"))
        async def root_text():
            r = await h.get("/"); return "hello from m5stack!" in r.text, r.text
        await item(A, "/ の本文が実機と同じ", "main.cpp:228", root_text())
        await item(A, "/inline の応答", "main.cpp:1061", simple("/inline", "text/plain", "this works as well"))
        for i, n in enumerate(["neutral", "happy", "sleepy", "doubt", "sad", "angry"]):
            async def face(i=i):
                r = await h.get("/face", params={"expression": i}); return r.text == "OK" and sim.expression == i, sim.expression
            await item(A, f"/face {i} ({n})", "main.cpp:586-593", face())
        async def oor():
            await h.get("/face?expression=4"); await h.get("/face?expression=9"); return sim.expression == 4
        await item(A, "/face の範囲外は表情を変えない", "main.cpp:585", oor())
        async def nonum():
            await h.get("/face?expression=4"); await h.get("/face?expression=abc"); return sim.expression == 0
        await item(A, "/face の数字以外は 0 扱い", "main.cpp:585", nonum())
        async def speech():
            r = await h.get("/speech", params={"say": "こんにちは", "voice": "5"})
            ok = r.text == "OK" and typ(r, "text/plain") and sim.expression == 1 and sim.speaking
            return ok, (r.text, sim.expression)
        await item(A, "/speech が OK を返し、笑顔で話す", "main.cpp:247-261", speech())
        async def after(): return await until(lambda: not sim.speaking) and sim.expression == 0
        await item(A, "話し終わると通常の顔に戻る", "main.cpp loop()", after())
        async def bubble():
            # 実機の /speech は avatar.setSpeechText を呼ばない
            await h.get("/speech", params={"say": "ふきだし"}); t = sim.speech_text
            await until(lambda: not sim.speaking); return t == "", t
        await item(A, "/speech では吹き出しを出さない", "main.cpp:247-261", bubble())
        async def voice(): return sim.voice == 5, sim.voice
        await item(A, "/speech の voice で声が変わる", "main.cpp:251-253", voice())
        async def blocks():
            await h.get("/speech", params={"say": "あ" * 10}); t = time.perf_counter()
            await h.get("/inline"); d = time.perf_counter() - t; return d > .8, f"{d:.2f}s"
        await item(A, "発話中は次の要求を待たせる", "main.cpp loop()", blocks())
        async def anym():
            r = await h.post("/face", data={"expression": "5"}); return r.text == "OK" and sim.expression == 5
        await item(A, "GET 以外の方法と本文の引数を受け付ける", "main.cpp:1067", anym())
        faces = []
        async def chat():
            task = asyncio.create_task(h.get("/chat", params={"text": "質問"}))
            await asyncio.sleep(.15); faces.append((sim.expression, sim.speech_text))
            r = await task; chat.r = r
            return r.status_code == 200 and typ(r, "text/html") and "一行目 二行目" in r.text, r.text
        await item(A, "/chat が HTML で答え、改行を空白にする", "main.cpp:348-399", chat())
        async def think(): return faces[0] == (3, "考え中…"), faces
        await item(A, "考え中の顔と文字", "main.cpp:308-309", think())
        async def head():
            return chat.r.text.startswith('\n<!DOCTYPE html>\n<html lang="ja">\n<head>\n  <meta charset="UTF-8">\n  <title>AIｽﾀｯｸﾁｬﾝ</title>\n</head><body>'), chat.r.text
        await item(A, "/chat の HTML の見出し部分が実機と同じ", "main.cpp:99-105", head())
        async def happy():
            return sim.expression == 1 and sim.speaking
        await item(A, "/chat の答えを笑顔で話す", "main.cpp loop()", happy())
        async def chatbubble(): return sim.speech_text == "", sim.speech_text
        await item(A, "/chat の答えを吹き出しに出さない", "main.cpp:1302-1309", chatbubble())
        async def rolehist():
            r = await h.get("/role_get"); return "質問" in r.text and "一行目 二行目" not in r.text, r.text[-150:]
        await item(A, "/role_get に最後の質問までの会話が入る", "main.cpp:356-378, 571", rolehist())
        async def hist():
            for i in range(6): await h.get("/chat", params={"text": f"q{i}"})
            u = [x for x in seen[-1] if x["role"] in ("user", "assistant") and x["content"]]
            # push のあと 10 件を超えたら先頭2件を消すので、送る履歴は 9 件
            return len(u) == 9 and u[-1]["content"] == "q5", len(u)
        await item(A, "会話の履歴は5往復まで", "main.cpp:36, 358-364", hist())
        async def fail():
            mode["v"] = "fail"; task = asyncio.create_task(h.get("/chat", params={"text": "x"}))
            await until(lambda: sim.expression == 4, 8); s = (sim.expression, sim.speech_text); r = await task
            mode["v"] = "ok"; return "わかりません" in r.text and s == (4, "わかりません"), s
        await item(A, "/chat の失敗時の顔と文", "main.cpp:329-337", fail())
        async def garbage():
            mode["v"] = "garbage"; task = asyncio.create_task(h.get("/chat", params={"text": "x"}))
            await until(lambda: sim.expression == 4, 8); s = (sim.expression, sim.speech_text); r = await task
            mode["v"] = "ok"; return "エラーです" in r.text and s == (4, "エラーです"), s
        await item(A, "/chat の答えを読めないときの顔と文", "main.cpp:317-329", garbage())
        async def role(body="猫です", **k):
            r = await h.post("/role_set", content=body.encode(), headers={"content-type": "text/plain"}); role.r = r
            doc = json.loads(r.text.split("<pre>")[1].split("</pre>")[0])
            want = [{"role": "user", "content": ""}] + ([{"role": "system", "content": body}] if body else [])
            return typ(r, "text/html") and doc == {"model": "gpt-4o-mini", "messages": want}, doc
        await item(A, "/role_set の応答の JSON", "main.cpp:530-568", role())
        async def cleared(): return sim.chat_history == []
        await item(A, "/role_set で履歴が消える", "main.cpp:548", cleared())
        async def rget():
            r = await h.get("/role_get"); return "猫です" in r.text and typ(r, "text/html"), r.text[:80]
        await item(A, "/role_get の応答", "main.cpp:571-581", rget())
        await item(A, "/role_set の空の本文で役割が消える", "main.cpp:544", role(""))
        await item(A, "/role の画面", "main.cpp:503", simple("/role", "text/html"))
        await item(A, "/apikey の画面", "main.cpp:466", simple("/apikey", "text/html"))
        async def keys():
            r = await h.post("/apikey_set", data={"openai": "a", "voicevox": "b", "sttapikey": "c"})
            r2 = await h.post("/apikey_set", data={"openai": "z"})
            return r.text == "OK" and sim.api_keys.get("openai") == "z" and sim.api_keys.get("voicevox") == ""
        await item(A, "/apikey_set は省いたキーを空にする", "main.cpp:471-500", keys())
        async def nf_get():
            a = await h.get("/apikey_set"); b = await h.get("/role_set"); return a.status_code == b.status_code == 404
        await item(A, "POST 専用の2つは GET で 404", "main.cpp:1071,1073", nf_get())
        async def nf():
            r = await h.get("/nai?a=1"); w = "File Not Found\n\nURI: /nai\nMethod: GET\nArguments: 1\n a: 1\n"
            return r.status_code == 404 and typ(r, "text/html") and w in r.text, r.text
        await item(A, "404 の本文", "main.cpp:231-245", nf())
        for q, attr, want in [("volume=100", "volume", 100), ("speaker=7", "volume", 180), ("volume=999", "volume", 255),
                              ("speaker=99", "speaker", 60)]:
            async def setting(q=q, attr=attr, want=want):
                r = await h.get("/setting?" + q); g = getattr(sim, attr); return r.text == "OK" and g == want, g
            await item(A, f"/setting?{q} で {attr} が {want}", "main.cpp:596-637", setting())
        for q in ("on", "off"):
            async def led(q=q):
                # 実機は値を保存するだけ。使う処理はコメントアウトされている (main.cpp:903)
                before = list(sim.leds); r = await h.get("/setting?led=" + q); return r.text == "OK" and list(sim.leds) == before
            await item(A, f"/setting?led={q} は OK を返し、見た目は変わらない", "main.cpp:618-622, 903", led())
        async def speaker():
            await h.get("/setting?speaker=7"); await h.get("/speech?say=a"); return sim.voice == 7, sim.voice
        await item(A, "/setting の speaker で次の発話の声が変わる", "main.cpp:604-612", speaker())
        async def raw():
            r = await h.get("/nai", params={"a": "<b>"}); return " a: <b>" in r.text, r.text
        await item(A, "404 の本文で引数をそのまま返す", "main.cpp:231-245", raw())
    for s, t in servers: s.should_exit = True
    await asyncio.gather(*(t for _, t in servers))
    U = "本体の機能 (AI_StackChan2)"
    with TemporaryDirectory() as d:  # 同じ保存先で起動し直す
        def boot(): return SimLoop(ConnectionManager().broadcast, memory=DeviceMemory(Path(d) / "memory.json"))
        old = boot()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(create_compat_app(old)), base_url="http://device") as h:
            await h.get("/setting?volume=90&speaker=9"); await h.post("/apikey_set", data={"openai": "k"})
            await h.post("/role_set", content="猫".encode(), headers={"Content-Type": "text/plain"})
        fresh = boot()
    for n, attr, want, src in [("音量", "volume", 90, "main.cpp:612"), ("声", "voice", 9, "main.cpp:623"),
                         ("API キー", "api_keys", {"openai": "k", "voicevox": "", "sttapikey": ""}, "main.cpp:485-491"), ("役割", "role", "猫", "main.cpp:505-520")]:
        rec(U, f"{n}が再起動後も残る", src, getattr(fresh, attr) == want, getattr(fresh, attr))
    async def idle():
        fresh.set_mode("idle"); p = []
        for _ in range(3600): f = fresh._tick(8); p.append((math.degrees(f["pan"]), math.degrees(f["tilt"])))
        w = [max(x) - min(x) for x in zip(*p[300:])]; return 20 < w[0] <= 31 and 12 < w[1] <= 21, w
    await item(U, "待機中に首を左右15度、上下10度まで動かす", "main.cpp:705-735", idle())
    await screen(U)
    async def busy():
        async def answer(_messages): return "はい"
        s = SimLoop(ConnectionManager().broadcast); s.speech_fails = True
        s.set_role("猫"); running = asyncio.create_task(s.run())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(create_compat_app(s, answer)), base_url="http://device") as h:
            async def ask():
                t = (await h.get("/chat", params={"text": "a"})).text; return t[t.index("<body>") + 6:t.index("</body>")]
            got = [await ask(), s.expression, s.speaking, await ask()]; s.speech_fails = False
            got.append(await ask()); await h.get("/speech", params={"say": "あ"})
            while s.speaking: await asyncio.sleep(.02)
            got.append(await ask())
        running.cancel(); return got == ["はい", 1, False, "busy", "busy", "はい"], got
    await item(U, "音声合成に失敗したあとの /chat は busy を返す", "main.cpp:380-388", busy())
    for n, s in [
                 ("Wi-Fi 未接続時の SmartConfig", "796-830"),
                 ("SD カードの wifi.txt と apikey.txt", "900-985"),
                 ("stack-chan.local の名前で接続", "23-25"), ("VOICEVOX の音声を実際に鳴らす", "Voicevox_tts")]:
        rec(U, n, "main.cpp:" + s, None, "コードを読んで判断。該当する実装なし")

async def screen(U):
    """画面の操作。長い待ち時間を縮めるため、20 倍の速さで動かす。"""
    topics = "あなたは誰 楽しい 怒った 可愛い 悲しい 眠い ジョークを言って 泣きたい 怒ったぞ こんにちは お疲れ様 詩を書いて 疲れた お腹空いた 嫌いだ 苦しい 俳句を作って 歌をうたって".split()
    asked = []
    async def backend(messages): asked.append((sim._t, messages[-1]["content"])); await asyncio.sleep(.3); return "はい"
    folder = TemporaryDirectory(); memory = Path(folder.name) / "memory.json"
    m = ConnectionManager(); sim = SimLoop(m.broadcast, speed=20, memory=DeviceMemory(memory))
    s, t = await start(create_app(sim=sim, manager=m, chat=backend), PORT + 4)
    async with connect(f"ws://127.0.0.1:{PORT + 4}/ws", max_queue=None) as ws:
        async def drain():
            async for _ in ws: pass
        reader = asyncio.create_task(drain())
        async def send(**k): await ws.send(json.dumps(k))
        press = lambda area: send(type="press", area=area)
        async def battery():
            await send(type="set_battery", level=42, charging=False); await press("battery"); await until(lambda: sim.last_speech); a = sim.last_speech, sim.expression
            await until(lambda: not sim.speaking); await send(type="set_battery", level=43, charging=True); await press("battery"); await until(lambda: "43" in sim.last_speech); return (a, sim.last_speech) == (("バッテリーのレベルは42％です。", 1), "充電中、バッテリーのレベルは43％です。"), (a, sim.last_speech)
        await item(U, "電池残量を話す(ボタン C)", "main.cpp:1122-1137", battery())
        async def mono():
            await press("monologue"); await until(lambda: "独り言" in sim.last_speech); on, t0 = sim.last_speech, sim._t
            await until(lambda: len(asked) > 1); a = list(asked); await asyncio.sleep(1); await press("monologue"); await until(lambda: "やめ" in sim.last_speech); n = len(asked)
            await asyncio.sleep(4); gaps = [a[0][0] - t0, a[1][0] - a[0][0]]
            return (on, sim.last_speech) == ("独り言始めます。", "独り言やめます。") and all(x in topics for _, x in a) and 18 < gaps[0] < 72 and 39 < gaps[1] < 72 and len(asked) == n, (a, gaps, len(asked) - n)
        await item(U, "独り言モード(画面の左を押す)", "main.cpp:1140-1160", mono())
        async def moved():
            p = []
            for _ in range(100): await asyncio.sleep(.01); p.append(math.degrees(sim._robot.pan))
            return max(p) - min(p), max(map(abs, p))
        async def head():
            await send(type="set_mode", mode="idle"); a = await moved(); await press("head"); await asyncio.sleep(.3); b = await moved()
            await press("head"); await asyncio.sleep(.2); c = await moved(); return a[0] > 8 and c[0] > 8 and b[1] < .5, (a, b, c)
        await item(U, "画面の中央を押して首を正面に固定", "main.cpp:1310-1316", head())
        async def listen():
            await press("listen"); await until(lambda: sim.speech_text); await asyncio.sleep(.3); a = sim.expression, sim.speech_text, (await moved())[1] < .5
            await send(type="user_utterance", text="天気は"); await until(lambda: sim.last_speech == "はい"); b = asked[-1][1]
            await until(lambda: not sim.speaking); await press("listen"); await until(lambda: "御用" in sim.speech_text)
            await send(type="user_utterance", text=""); await until(lambda: sim.expression == 4); t0 = time.perf_counter(); c = sim.speech_text; await until(lambda: sim.expression == 0)
            d = time.perf_counter() - t0; return a == (1, "御用でしょうか？", True) and b == "天気は" and c == "聞き取れませんでした" and 1.8 < d < 2.3, (a, b, c, d)
        await item(U, "画面の上を押して音声で会話", "main.cpp:1170-1215", listen())
        async def texts(area, seconds=2.6):
            """押した後の吹き出しの移り変わり。"""
            await until(lambda: not sim.speaking); last = sim.speech_text; await press(area); end = time.perf_counter() + seconds; got = []
            while time.perf_counter() < end:
                await asyncio.sleep(.02)
                if sim.speech_text != last: last = sim.speech_text; got.append(last)
            return got
        async def wake():
            before = await texts("wakeword_voice", 1); a = await texts("wakeword"); unknown = await texts("wakeword_voice", 1); off = await texts("wakeword")
            await texts("monologue", 2); new = await texts("wakeword_new", 3); fixed, mono = sim.head_fixed, sim.monologue_at; ignored = await texts("wakeword", 1.8)
            done = await texts("wakeword_voice", 4); free = sim.head_fixed; still_off = await texts("wakeword_voice", 1); await texts("wakeword"); await press("wakeword_voice"); await until(lambda: sim.listening, 3); heard = sim.speech_text
            await send(type="user_utterance", text="今日は"); await until(lambda: sim.last_speech == "はい" and sim.speaking); said = asked[-1][1]; await until(lambda: not sim.speaking)
            await press("wakeword_voice"); await until(lambda: sim.listening, 3); again = sim.listening; await send(type="user_utterance", text=""); await until(lambda: not sim.occupied)
            got = before, a, unknown, off, new, fixed, mono, ignored, done, free, still_off, heard, said, again
            return got == ([], ["ウェイクワード有効", ""], [], ["ウェイクワード無効", ""], ["ウェイクワード登録開始"], True, None, [], ["ウェイクワード登録終了", ""], False, [], "御用でしょうか？", "今日は", True), got
        await item(U, "ウェイクワードの有効化と登録", "main.cpp:1226-1262, 1330-1348; WakeWord.cpp", wake())
        async def cancelled():
            await texts("wakeword_new", 3); await press("battery"); await until(lambda: sim.speaking); await until(lambda: not sim.speaking); a = await texts("wakeword_voice", 1.5); fixed = sim.head_fixed
            await press("head"); return a == [] and fixed is True, (a, fixed)
        await item(U, "ウェイクワードの登録の途中で話すと、登録は取りやめになる", "main.cpp:1302-1323 (mode = 0)", cancelled())
        async def kept(): return DeviceMemory(memory)["wake_word"] is True, DeviceMemory(memory)["wake_word"]
        await item(U, "登録したウェイクワードは、電源を入れ直しても残る", "WakeWord.cpp wakeword_regist, wakeword_init", kept())
        reader.cancel()
    s.should_exit = True; await t

# ---- 2. M5Stack 製品版 --------------------------------------------------------
def frame(kind, payload=b""): return bytes([kind]) + len(payload).to_bytes(4, "big") + payload

async def talk(P):
    """会話サーバーの役をして、本体が送るものと、画面に出るものを見る。"""
    inbox, conns, shown = [], [], []
    async def server(ws):
        conns.append(ws)
        try:
            async for x in ws: inbox.append(x if isinstance(x, bytes) else json.loads(x))
        except Exception: pass
        inbox.append("closed")
    m = ConnectionManager()
    async def broadcast(x): shown.append(x); await m.broadcast(x)
    sim = SimLoop(broadcast, profile="m5stack"); url = f"ws://127.0.0.1:{PORT + 7}/xiaozhi/v1/"
    srv = await serve(server, "127.0.0.1", PORT + 7)
    s, t = await start(create_app(sim, m, agent=AgentClient(sim, url, "abc")), PORT + 8)
    page = await connect(f"ws://127.0.0.1:{PORT + 8}/ws", max_queue=None)
    async def drain():
        async for _ in page: pass
    reading = asyncio.create_task(drain())
    async def press(wait=.3): await page.send(json.dumps({"type": "press", "area": "face"})); await asyncio.sleep(wait)
    async def say(wait=.2, **x): await conns[-1].send(json.dumps(x)); await asyncio.sleep(wait)
    texts = lambda: [x for x in inbox if isinstance(x, dict)]
    leds = lambda: ([tuple(x) for x in sim.leds[:1]], {tuple(x) for x in sim.leds[1:]})
    lit = {}
    async def open_():
        lit["idle"] = leds(); await press(); h = {k.lower(): v for k, v in conns[0].request.headers.raw_items()}; hello = inbox[0]
        ok = (h.get("authorization"), h.get("protocol-version"), conns[0].request.path) == ("Bearer abc", "1", "/xiaozhi/v1/") and {"device-id", "client-id"} <= set(h)
        ok = ok and {k: hello.get(k) for k in ("type", "version", "transport", "audio_params")} == {"type": "hello", "version": 1, "transport": "websocket",
            "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60}} and hello["features"]["mcp"] is True
        return ok and len(inbox) == 1, (h, inbox)  # サーバーの hello までは何も送らない
    await item(P, "会話サーバー (xiaozhi) への接続", "xiaozhi websocket_protocol.cc:78-255", open_())
    async def listen():
        inbox.clear(); await say(1.2, type="hello", transport="websocket", session_id="s1", audio_params={"sample_rate": 24000, "frame_duration": 60}); a = list(inbox); lit["listening"] = leds()
        for _ in range(3): await page.send(json.dumps({"type": "mic_audio", "opus": base64.b64encode(b"voice").decode()}))
        await asyncio.sleep(.2); await say(type="stt", text="こんにちは"); n = sum(isinstance(x, bytes) for x in a)
        return a[0] == {"session_id": "s1", "type": "listen", "state": "start", "mode": "auto"} and 17 <= n <= 21 and inbox.count(b"voice") == 3 and sim.speech_text == "", (a[0], n, sim.speech_text)
    await item(P, "会話: 聞き取り中に音声を送り、文字起こしは出さない", "application.cc:1021-1062, stackchan_display.cc:381-401", listen())
    played = lambda: [base64.b64decode(x["opus"]) for x in shown if x["type"] == "audio"]
    async def voice():
        await conns[-1].send(b"early"); await say(type="tts", state="start"); lit["speaking"] = leds()
        for i in range(10): await conns[-1].send(b"p%d" % i)
        ws = []
        for _ in range(30): ws.append(sim.avatar.mouth.weight); await asyncio.sleep(.04)
        return played() == [b"p%d" % i for i in range(10)] and max(ws) >= 40 and min(ws[8:]) <= 20 and shown[-1].get("type") and all(x["sample_rate"] == 24000 for x in shown if x["type"] == "audio"), (played(), sorted(set(ws)))
    await item(P, "会話: 届いた音声を鳴らし、口を動かす", "application.cc:557-561, speaking.h", voice())
    async def emotion():
        g = []
        for e in ("happy", "laughing", "angry", "sad", "crying", "doubtful", "neutral", "happy", "surprised"): await say(.05, type="llm", emotion=e); g.append(sim.expression)
        return g == [1, 1, 5, 4, 4, 3, 0, 1, 0], g
    await item(P, "会話: サーバーの emotion による表情", "stackchan_display.cc:321-379", emotion())
    async def bubble():
        await say(type="tts", state="sentence_start", text="やあ"); a = sim.speech_text; await say(type="tts", state="sentence_start", text="元気?"); b = sim.speech_text
        await say(type="tts", state="stop"); return (a, b, sim.speech_text) == ("やあ", "元気?", "元気?"), (a, b, sim.speech_text)  # 次の文か会話の終わりまで残る
    await item(P, "会話: 答えの文の吹き出し", "stackchan_display.cc:381-401", bubble())
    async def toggles():
        await say(type="tts", state="start"); inbox.clear(); await press(); a = texts()  # 話の途中: 中止を頼むだけ
        still = sim.state_message()["conversation"]; await say(type="tts", state="stop"); inbox.clear(); await press(); early = "closed" in inbox  # 2秒以内は無視
        await asyncio.sleep(2); await press(.5); b = "closed" in inbox, sim.speech_text, sim.state_message()["conversation"]; lit["end"] = leds()
        return a == [{"session_id": "s1", "type": "abort"}] and still == "speaking" and not early and b == (True, "", "idle"), (a, still, early, b)
    await item(P, "画面を押して会話を始める、終える", "stackchan_display.cc:256-267, application.cc:775-819", toggles())
    async def led():
        off = ([(0, 0, 0)], {(0, 0, 0)}); return lit == {"idle": off, "listening": ([(0, 50, 0)], {(0, 0, 0)}), "speaking": ([(0, 0, 50)], {(0, 0, 0)}), "end": off}, lit
    await item(P, "聞き取り中と発話中の LED", "stackchan_display.cc:506-530", led())
    reading.cancel(); await page.close(); s.should_exit = True; await t; srv.close()


async def product():
    inbox, conns = [], []
    async def server(ws):
        conns.append((time.perf_counter(), ws, dict(ws.request.headers), ws.request.path))
        try:
            async for x in ws: inbox.append(x)
        except Exception: pass
    m = ConnectionManager(); shown = {}
    async def broadcast(x): shown[x["type"]] = x; await m.broadcast(x)  # 画面に送ったもの
    got = lambda kind: shown.pop(kind, None)
    sim = SimLoop(broadcast, profile="m5stack")
    srv = await serve(server, "127.0.0.1", PORT + 3)
    async def silence():
        """何も送ってこないサーバーにつないだ、別の本体。"""
        log = []; start_ = time.perf_counter()
        async def note(x):
            if x["type"] == "state" and (not log or log[-1][1] != x["toast"]): log.append((time.perf_counter() - start_, x["toast"]))
        async def mute(ws):
            async for _ in ws:
                await asyncio.sleep(2); await ws.send(frame(0x10)); break  # 最後に届いてから数える
            await ws.wait_closed()
        async with serve(mute, "127.0.0.1", PORT + 6):
            other = asyncio.create_task(RemoteClient(SimLoop(note, profile="m5stack"), f"http://127.0.0.1:{PORT + 6}").run())
            await asyncio.sleep(13); other.cancel()
        return len(log) == 1 and 11.9 < log[0][0] < 12.5 and log[0][1] == "Heartbeat Timeout", log
    remote = RemoteClient(sim, f"http://127.0.0.1:{PORT + 3}")
    s, t = await start(create_app(sim, m, remote), PORT + 2)
    quiet = asyncio.create_task(silence())  # 時間がかかるので、ほかの照合と並行に進める
    W = "遠隔操作 (M5Stack 製品版)"
    await until(lambda: len(inbox) > 0)
    async def path(): return conns[0][3] == "/stackChan/ws?deviceType=StackChan", conns[0][3]
    await item(W, "接続先の URL", "hal_ws_avatar.cpp:87", path())
    async def hello(): return inbox[0] == '{"type":"hello", "msg":"Hello from StackChan!"}', inbox[0]
    await item(W, "接続直後の挨拶", "hal_ws_avatar.cpp connect()", hello())
    async def auth(): v = {k.lower(): x for k, x in conns[0][2].items()}.get("authorization"); return v == "hi-stack-chan", v
    await item(W, "公開版の Authorization ヘッダー", "hal_ws_avatar.cpp:129, secret_logic", auth())
    async def send(b, wait=.3):
        inbox.clear(); await conns[-1][1].send(b); await asyncio.sleep(wait); return list(inbox)
    J = lambda o: json.dumps(o).encode()
    async def reply(b, want): g = await send(b); return want in g, g
    await item(W, "Ping に Pong を返す", "HeartbeatPing", reply(frame(0x10), frame(0x11)))
    await item(W, "本体の名前の初期値", "GetDeviceName", reply(frame(0x0E), frame(0x0E, b"StackChan")))
    async def name(): await send(frame(0x0D, "ねこ".encode())); return await reply(frame(0x0E), frame(0x0E, "ねこ".encode()))
    await item(W, "本体の名前を変える", "SetDeviceName", name())
    async def namekeep():
        with TemporaryDirectory() as d:  # 同じ保存先で起動し直す
            def boot(): return RemoteClient(SimLoop(m.broadcast, profile="m5stack", memory=DeviceMemory(Path(d) / "memory.json")), "http://127.0.0.1:1")
            boot().handle(frame(0x0D, "ねこ".encode())); g = boot().handle(frame(0x0E)); return g == frame(0x0E, "ねこ".encode()), g
    await item(W, "本体の名前が再起動後も残る", "SetDeviceName (Settings)", namekeep())
    await item(W, "カメラ開始の返事の文", "StartCameraStream", reply(frame(5), "camera stream started"))
    def pictures(g):
        g = [x for x in g if isinstance(x, bytes) and x[0] == 2]
        return [x[5:] for x in g if int.from_bytes(x[1:5], "big") == len(x) - 5 and Image.open(io.BytesIO(x[5:])).size == (320, 240)]
    async def jpeg(): g = pictures(await send(frame(5), 1.6)); return len(g) in (4, 5) and g[0] != g[-1], f"1.6 秒に {len(g)} 枚"
    await item(W, "カメラ開始後に映像 (JPEG) を送る", "captureAndSendFrame", jpeg())
    await item(W, "カメラ停止の返事の文", "StopCameraStream", reply(frame(6), "camera stream stopped"))
    async def video():
        b = io.BytesIO(); Image.new("RGB", (160, 120), "red").save(b, "JPEG"); await send(frame(2, b.getvalue())); g = got("video_frame"); hidden = sim.state_message()["video_shown"]
        await send(frame(2, b"broken")); return hidden is False and base64.b64decode(g["jpeg"]) == b.getvalue() and sim.video_frame == b.getvalue(), str(g)[:80]
    async def mode():
        a = sim.state_message()["video_shown"]; await send(frame(0x12)); b = got("state")["video_shown"]; await send(frame(0x13)); return (a, b, got("state")["video_shown"]) == (False, True, False), (a, b)
    async def slow():
        await send(frame(0x12)); g = pictures(await send(frame(5), 2.4)); await send(frame(6)); await send(frame(0x13)); return len(g) in (3, 4), f"2.4 秒に {len(g)} 枚"
    await item(W, "受け取った映像の表示", "Jpeg (0x02)", video())
    await item(W, "映像モードの切り替え", "VideoModeOn / Off", mode())
    await item(W, "映像モードの映像の間隔 (0.7 秒)", "hal_ws_avatar.cpp:176", slow())
    async def avatar():
        await send(frame(3, J({"leftEye": {"x": 10, "y": -20, "rotation": 300, "weight": 40, "size": 5}, "mouth": {"weight": 60}})))
        e = sim.avatar.left_eye; return (e.x, e.y, e.rotation, e.weight, e.size, sim.avatar.mouth.weight) == (10, -20, 300, 40, 5, 60), vars(e)
    await item(W, "顔の部品を動かす", "json_helper.cpp:16-46", avatar())
    deg = lambda: (-math.degrees(sim._robot.pan), math.degrees(sim._robot.tilt))
    async def motion(cmd, want, wait=2.5):
        await send(frame(4, J(cmd)), wait); g = deg(); return all(abs(a - b) < 1 for a, b in zip(g, want)), [round(x, 2) for x in g]
    await item(W, "首を速度指定で動かす", "json_helper.cpp:92-96", motion({"yawServo": {"angle": 300, "speed": 500}, "pitchServo": {"angle": 400, "speed": 500}}, (30, 40)))
    async def path_of(cmds, legs, axis=0, limit=1.5):
        """命令を送り、公式の式で別に計算した角度と、動く途中も比べる。

        本体は命令を20ミリ秒ごとに処理し (hal_ws_avatar.cpp:598-605)、首も20ミリ秒ごとに
        動かす (servo.cpp:41) ので、送った時刻から動き出すまで 0〜40 ミリ秒かかる。外からは
        分からないため、その中でいちばん合う遅れで比べる。
        """
        await asyncio.sleep(2.1); y0, t0, pts = deg()[axis], sim._t, []; times = []
        for cmd, wait in cmds:
            times.append(sim._t - t0); await conns[-1][1].send(frame(4, J(cmd))); end = sim._t + wait
            while sim._t < end: await asyncio.sleep(.01); pts.append((sim._t - t0, deg()[axis]))
        rms = math.inf
        for late in itertools.product((0, .01, .02, .03, .04), repeat=len(times)):
            ref = curve(y0, [(t + x, *leg) for t, x, leg in zip(times, late, legs)], pts[-1][0] + .1)
            rms = min(rms, math.sqrt(st.mean((y - ref[int(t / .02)]) ** 2 for t, y in pts)))
        return rms < limit, f"差の RMS {rms:.2f} 度"
    await item(W, "首をばね指定で動かす", "json_helper.cpp:99-115",
               path_of([({"yawServo": {"angle": -200, "spring": {"stiffness": 30, "damping": 6}}}, 2.5)], [(-20, 30, 6)]))
    await item(W, "首を既定のばねで動かす", "json_helper.cpp:118", motion({"pitchServo": {"angle": 200}}, (-20, 20)))
    await item(W, "遅い速度指定の動き方", "servo.cpp:120-160", path_of([({"yawServo": {"angle": 100, "speed": 100}}, 2.5)], [(10, *spring(100))]))
    await item(W, "2秒以内の次の命令は首の勢いを保つ", "app_avatar.cpp:291-303",
               path_of([({"yawServo": {"angle": -300, "speed": 300}}, .3), ({"yawServo": {"angle": 0, "speed": 300}}, 2)],
                       [(-30, *spring(300)), (0, *spring(300))]))
    for n, cmd, want in [("左", {"yawServo": {"angle": 2000, "speed": 800}}, (128, 20)), ("右", {"yawServo": {"angle": -2000, "speed": 800}}, (-128, 20)),
                         ("上", {"pitchServo": {"angle": 2000, "speed": 800}}, (-128, 87)), ("下", {"pitchServo": {"angle": -2000, "speed": 800}}, (-128, 3))]:
        await item(W, f"可動範囲の端で止まる ({n})", "hal_servo.cpp:349, servo.cpp:113", motion(cmd, want, 2.5))
    async def rotate():
        await motion({"yawServo": {"angle": 0, "speed": 800}, "pitchServo": {"angle": 200}}, (0, 20)); a = deg()[0]; await send(frame(4, J({"yawServo": {"rotate": 500}})), 1); b = deg()[0]; return abs(a - b) > 5, (a, b)
    await item(W, "左右の連続回転", "json_helper.cpp:78-82", rotate())
    async def turning():
        """1秒に回る角度。端 (128度) を越えても回る。"""
        total, last, t0 = 0, deg()[0], sim._t
        while sim._t < t0 + 1:
            await asyncio.sleep(.01); now = deg()[0]; total += (now - last + 180) % 360 - 180; last = now
        return total / (sim._t - t0)
    async def speeds():
        got = []
        for v in (500, 250, -500, 5000, 0): await send(frame(4, J({"yawServo": {"rotate": v}, "pitchServo": {"rotate": 500}}))); await asyncio.sleep(.4); got.append(await turning())
        tilt = deg()[1]; await send(frame(4, J({"yawServo": {"angle": 300, "speed": 800}}))); await asyncio.sleep(2.5); end = deg()[0]; h = got[0]
        return h > 90 and abs(got[1] / h - .5) < .1 and abs(got[2] / h + 1) < .1 and abs(got[3] / h - 2) < .2 and abs(got[4]) < 1 and abs(tilt - 20) < 1 and abs(end - 30) < 1, (got, tilt, end)
    await item(W, "連続回転の速さは値に比例し (±1000 まで)、0 で止まり、上下は回らず、角度の指定で戻る", "hal_servo.cpp ScsServo::rotate, set_angle_impl", speeds())
    async def text():
        await send(frame(7, J({"name": "Kua", "content": "Hello there"}))); a = (sim.speech_text, sim.expression, sim.avatar.talkers > 0)
        await asyncio.sleep(2.2); b = sim.expression; await asyncio.sleep(4.2)
        return a == ("Kua says: Hello there", 1, True) and b == 0 and sim.speech_text == "", (a, b)
    await item(W, "文字の表示、口の動き、喜ぶ顔と時間", "app_avatar.cpp onWsTextMessage", text())
    async def mark(): await send(frame(7, J({"name": "K", "content": "hello!"}))); return sim.expression == 0, sim.expression
    await item(W, "hello! のように記号が付くと喜ばない", "app_avatar.cpp:27-43", mark())
    async def opus(): await send(frame(1, b"xx")); return await reply(frame(0x10), frame(0x11))
    await item(W, "届いた音声 (Opus) は無視して動き続ける", "hal_ws_avatar.cpp:213-221", opus())
    async def dance():
        kf = lambda y, c, w: {"yawServo": {"angle": y, "speed": 800}, "pitchServo": {"angle": 300, "speed": 800}, "leftEye": {"weight": w},
                              "leftRgbColor": c, "rightRgbColor": "#000000", "durationMs": 1500}
        await send(frame(0x14, J([kf(200, "#0A0000", 50), kf(-200, "#000A00", 80)])), 1.2); a = (deg()[0], sim.avatar.left_eye.weight)
        await asyncio.sleep(1.6); b = deg()[0]; return abs(a[0] - 20) < 1 and a[1] == 50 and abs(b + 20) < 1, (a, b)
    await asyncio.sleep(2.2)  # 前の文の表示に伴う小さな首の動き(1〜2秒後)が終わるのを待つ
    await item(W, "ダンス(顔と首)", "dance.h", dance())
    async def zero():
        await send(frame(3, J({"rightEye": {"weight": 70}}))); await send(frame(0x14, J([{"leftEye": {"weight": 50}, "durationMs": 100}])))
        return sim.avatar.left_eye.weight == 50 and sim.avatar.right_eye.weight == 0, sim.avatar.right_eye.weight
    await item(W, "ダンスで省いた値は 0 になる", "json_helper.cpp parse_feature, animation.h", zero())
    async def fade():
        sim.set_leds((0, 0, 0), (0, 0, 0)); k = {"leftRgbColor": "#C80000", "rightRgbColor": "#C80000", "durationMs": 1000}
        inbox.clear(); await conns[-1][1].send(frame(0x14, J([k]))); await asyncio.sleep(.1); v = sim.leds[0][0]; return 0 < v < 200, v
    await item(W, "ダンスの LED が 0.3 秒かけて変わる", "dance.h / neon_light", fade())
    async def tap(area):  # ダッシュボードから本体の画面を押す
        inbox.clear()
        async with connect(f"ws://127.0.0.1:{PORT + 2}/ws") as page: await page.send(json.dumps({"type": "press", "area": area})); await asyncio.sleep(.3)
        return list(inbox)
    call = lambda: (lambda c: c and (c["caller"], c["accepted"]))(sim.state_message()["call"])
    async def ring():
        sim.speech_text = "前の文"; await send(frame(9, "くあ".encode())); a = (got("state")["call"]["caller"], call(), sim.speech_text)
        await send(frame(9, b"Other")); return a == ("くあ", ("くあ", False), "") and call() == ("くあ", False), (a, call())
    async def answer():
        no = await tap("decline"); a = call(); idle = await tap("accept"); await send(frame(9, b"Kua")); yes = await tap("accept")
        return (no, a, idle, yes, call()) == ([frame(0x0A)], None, [], [frame(0x0B)], ("Kua", True)), (no, a, idle, yes, call())
    async def hangup():
        a = await tap("end_call"), call(); await send(frame(9, b"Kua")); await send(frame(0x0C)); b = call()
        return (a, b) == (([frame(0x0C)], None), None), (a, b)
    await item(W, "着信の表示", "RequestCall (0x09)", ring())
    await item(W, "通話に出る、断る", "AcceptCall / DeclineCall", answer())
    await item(W, "通話を切る", "EndCall (0x0C)", hangup())
    async def stopdance():
        kf = lambda w: {"leftEye": {"weight": w}, "durationMs": 700}
        await send(frame(0x14, J([kf(10), kf(90)])), .3); await tap("face"); await asyncio.sleep(.8); return sim.avatar.left_eye.weight == 10, sim.avatar.left_eye.weight
    await item(W, "画面を押すとダンスが止まる", "app_avatar.cpp:249-256", stopdance())
    await item(W, "10秒何も届かないと画面に知らせる", "hal_ws_avatar.cpp:172", quiet)
    async def lan():
        got, links = [], []
        async def app(ws):
            links.append((ws, ws.request.path, ws.request.headers.get("Authorization")))
            async for x in ws: got.append(x)
        def pack(kind, p=b""): return b"SC\x01" + bytes([kind, 0, 0]) + bytes(12) + len(p).to_bytes(2, "big") + p
        jpegs = lambda box: [x for x in box if isinstance(x, bytes) and x[3 if x[:2] == b"SC" else 0] == 2]
        async with serve(app, "127.0.0.1", PORT + 10):
            await send(frame(0x1B, J({"port": PORT + 10, "path": "/ws", "ip": ["", "127.0.0.1"]})), .6); ws = links[0][0]
            await ws.send(pack(0x10)); await ws.send(pack(0x05, b"0" * 12)); await ws.send(pack(0x06, b"f" * 12)); inbox.clear(); await asyncio.sleep(1.2)
            pong = got[0]; mine, theirs = len(jpegs(got)), len(jpegs(inbox))
            await ws.send(pack(4, b"0" * 12 + J({"yawServo": {"angle": 300, "speed": 700}}))); await asyncio.sleep(1.5); yaw = deg()[0]
        inbox.clear(); await asyncio.sleep(1.2); back = len(jpegs(inbox))  # アプリが閉じている間
        async with serve(app, "127.0.0.1", PORT + 10):
            await until(lambda: len(links) > 1, 4); await links[-1][0].send(pack(0x06, b"0" * 12)); await asyncio.sleep(.3)
        text = [x for x in got if isinstance(x, str)]
        return (links[0][1:] == ("/ws", "hi-stack-chan") and len(links) == 2 and pong[:6] == b"SC\x01\x11\0\0" and pong[14:20] == b"\0\0\0\x01\0\0" and not text
                and mine >= 2 and theirs == 0 and back >= 1 and abs(yaw - 30) < 1.5), (links[0][1:], len(links), pong, mine, theirs, back, yaw)
    await item(W, "アプリの LAN の住所を受けて直接つなぐ", "hal_ws_avatar.cpp:376-411, local_network/", lan())
    async def bad(): await send(frame(4, b"{bad")); return await reply(frame(0x10), frame(0x11))
    await item(W, "壊れた JSON のあとも動く", "json_helper.cpp:131-135", bad())
    async def reconnect():
        n = len(conns); t0 = time.perf_counter(); await conns[-1][1].close(); ok = await until(lambda: len(conns) > n, 9)
        d = conns[-1][0] - t0; return ok and d < 1, f"{d:.2f}s"
    # 5秒は切断からではなく、前につなごうとした時から数える
    await item(W, "長くつながったあとに切れたら、すぐつなぎ直す", "startRemoteTask", reconnect())
    async def again():
        n = len(conns); t0 = time.perf_counter(); await conns[-1][1].close(); ok = await until(lambda: len(conns) > n, 9)
        d = conns[-1][0] - t0; return ok and 4 <= d <= 5.6, f"{d:.2f}s"
    await item(W, "つないだ直後に切れたら、5秒おきにつなぎ直す", "startRemoteTask", again())

    M = "MCP ツール (M5Stack 製品版)"
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORT + 2}", timeout=10) as h:
        async def rpc(method, params=None):
            return (await h.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})).json()
        async def call(tool, **a):
            r = await rpc("tools/call", {"name": tool, "arguments": a}); return r.get("result", r.get("error"))
        txt = lambda r: r["content"][0]["text"]
        tools = {x["name"]: x for x in (await rpc("tools/list"))["result"]["tools"]}
        I = lambda d, a=None, b=None: {k: v for k, v in dict(type="integer", default=d, minimum=a, maximum=b).items() if v is not None}
        want = {"self.robot.get_head_angles": {}, "self.robot.set_head_angles": {"yaw": I(-9999, -9999, 128), "pitch": I(-9999, -9999, 90), "speed": I(150, 100, 1000)},
                "self.robot.set_led_color": {c: I(0, 0, 168) for c in ("red", "green", "blue")},
                "self.robot.create_reminder": {"duration_seconds": I(60, 1, 86400), "message": {"type": "string", "default": "Time's up!"}, "repeat": {"type": "boolean", "default": False}},
                "self.robot.get_reminders": {}, "self.robot.stop_reminder": {"id": I(-1)}}
        for n, props in want.items():
            async def d(n=n, props=props): g = tools[n]["inputSchema"]["properties"]; return g == props, g
            await item(M, f"{n.split('.')[-1]} の引数の定義", "hal_mcp.cpp", d())
        async def heads():
            await call("self.robot.set_head_angles", yaw=25, pitch=35, speed=600); await asyncio.sleep(2)
            g = json.loads(txt(await call("self.robot.get_head_angles"))); return abs(g["yaw"] - 25) <= 1 and abs(g["pitch"] - 35) <= 1, g
        await item(M, "首を動かして角度を読む", "hal_mcp.cpp:28-71", heads())
        async def omit():
            await call("self.robot.set_head_angles", yaw=-10, speed=600); await asyncio.sleep(2); g = deg(); return abs(g[0] + 10) < 1 and abs(g[1] - 35) < 1, g
        await item(M, "省いた軸は動かない", "hal_mcp.cpp:62-67", omit())
        async def rng(): r = await call("self.robot.set_head_angles", speed=99); return r.get("code") == -32602, r
        await item(M, "範囲外の引数をエラーにする", "xiaozhi mcp_server", rng())
        async def led(): await call("self.robot.set_led_color", red=1, green=2, blue=3); await asyncio.sleep(.6); return [tuple(x) for x in sim.leds] == [(1, 2, 3)] * 12, sim.leds[0]
        await item(M, "LED の色", "hal_mcp.cpp:73-94", led())
        async def ledfade():
            await call("self.robot.set_led_color"); await asyncio.sleep(.6)
            await call("self.robot.set_led_color", red=160); await asyncio.sleep(.1); v = sim.leds[0][0]; return 0 < v < 160, v
        await item(M, "LED の色が 0.3 秒かけて変わる", "neon_light.cpp:11-39", ledfade())
        async def rem():
            i = int(txt(await call("self.robot.create_reminder", duration_seconds=1, message="お茶")))
            a = json.loads(txt(await call("self.robot.get_reminders"))); await asyncio.sleep(1.4)
            return a == [{"id": i, "duration_ms": 1000, "message": "お茶", "repeat": False}] and sim.reminders.notices == ["お茶"], a
        await item(M, "リマインダーの作成、一覧、通知", "hal_mcp.cpp:96-139", rem())
        async def stop():
            i = int(txt(await call("self.robot.create_reminder", duration_seconds=60))); await call("self.robot.stop_reminder", id=i)
            return json.loads(txt(await call("self.robot.get_reminders"))) == []
        await item(M, "リマインダーの停止", "hal_mcp.cpp:141-151", stop())
        async def repeat():
            i = int(txt(await call("self.robot.create_reminder", duration_seconds=1, message="", repeat=True))); await asyncio.sleep(2.8)
            n = sim.reminders.notices.count("Time's up!"); left = json.loads(txt(await call("self.robot.get_reminders")))
            await call("self.robot.stop_reminder", id=i); return n == 2 and [r["id"] for r in left] == [i], n
        await item(M, "リマインダーの繰り返しと、空の文の既定値", "hal_mcp.cpp:107-116", repeat())
        async def err(code, r): return r.get("error", {}).get("code") == code, r
        await item(M, "知らないツールのエラー", "mcp_server.cc:566", err(-32602, await rpc("tools/call", {"name": "x"})))
        await item(M, "引数の型違いのエラー", "mcp_server.cc:590", err(-32602, await rpc("tools/call", {"name": "self.robot.stop_reminder", "arguments": {"id": "a"}})))
        await item(M, "知らないメソッドのエラー", "mcp_server.cc:465", err(-32601, await rpc("x")))
        async def name():
            g = (await rpc("initialize"))["result"]["serverInfo"]; return g["name"] == "m5stack-stack-chan", g
        await item(M, "initialize の serverInfo.name が機種名", "mcp_server.cc:424, main/CMakeLists.txt の BOARD_NAME", name())
        async def chime():
            got = []
            async def listen():
                async with connect(f"ws://127.0.0.1:{PORT + 2}/ws", max_size=None) as w:
                    async for x in w:
                        x = json.loads(x)
                        if x["type"] == "sound": got.append((round(time.perf_counter() - t0, 1), x["name"], x["volume"]))
            t0 = time.perf_counter(); lt = asyncio.create_task(listen()); await asyncio.sleep(.3); t0 = time.perf_counter()
            await call("self.robot.create_reminder", duration_seconds=1); await asyncio.sleep(2); lt.cancel()
            return len(got) == 1 and .9 <= got[0][0] <= 1.3 and got[0][1:] == ("notification", 70), got
        await item(M, "リマインダーの通知音", "hal.cpp:196", chime())
        common = "xiaozhi v2.5.2 mcp_server.cc:40-94"
        users = {x["name"]: x for x in (await rpc("tools/list", {"withUserTools": True}))["result"]["tools"]}
        def defined(n, props, user=False):
            t = users[n]; s = t["inputSchema"]
            return s["properties"] == props and s.get("required", []) == list(props) and (n in tools) != user and t.get("annotations") == ({"audience": ["user"]} if user else None)
        async def status(): return json.loads(txt(await call("self.get_device_status")))
        async def dev():
            sim.battery_level, sim.battery_charging = 42, True; g = await status()
            return defined("self.get_device_status", {}) and list(g) == ["audio_speaker", "screen", "battery", "network"] and g["audio_speaker"] == {"volume": 70} \
                and g["screen"] == {"brightness": 75, "theme": "light"} and g["battery"] == {"level": 42, "charging": True} and set(g["network"]) == {"type", "ssid", "signal"}, g
        await item(M, "共通ツール self.get_device_status", common, dev())
        async def setting(n, key, read):
            props = {key: {"type": "integer", "minimum": 0, "maximum": 100}}
            ok = txt(await call(n, **{key: 35})); g = read(await status()); high = await call(n, **{key: 101}); none = await call(n)
            return defined(n, props) and (ok, g, high.get("code"), none.get("code")) == ("true", 35, -32602, -32602), (ok, g, high, none)
        await item(M, "共通ツール self.audio_speaker.set_volume", common, setting("self.audio_speaker.set_volume", "volume", lambda g: g["audio_speaker"]["volume"]))
        await item(M, "共通ツール self.screen.set_brightness", common, setting("self.screen.set_brightness", "brightness", lambda g: g["screen"]["brightness"]))
        async def theme():
            g = [txt(await call("self.screen.set_theme", theme=t)) for t in ("light", "dark", "blue")]
            return defined("self.screen.set_theme", {"theme": {"type": "string"}}) and g == ["true", "true", "false"], g
        await item(M, "共通ツール self.screen.set_theme", common, theme())
        # 画像を受け取る側と、画面を描くページの代わり
        web = FastAPI(); posts = []; seen = []
        png = io.BytesIO(); Image.new("RGB", (640, 320), "red").save(png, "PNG")
        @web.post("/{kind}")
        async def receive(kind: str, r: Request):
            posts.append((dict(r.headers), await r.body())); return Response('{"text":"赤"}', 500 if kind == "bad" else 200)
        @web.get("/{kind}")
        async def picture(kind: str): return Response(png.getvalue() if kind == "png" else firmware if kind == "firmware" else firmware[:-1] + b"?" if kind == "broken" else b"GIF89a")
        # ESP32-S3 の形をした、中身のないファームウェア (esptool の資料の形式)
        body = b"\x32\x54\xcd\xab" + bytes(5000); firmware = bytes([0xE9, 1]) + bytes(10) + b"\x09" + bytes(10) + b"\x01" + bytes(4) + len(body).to_bytes(4, "little") + body
        check = 0xEF
        for x in body: check ^= x
        firmware += bytes(15 - len(firmware) % 16) + bytes([check]); firmware += hashlib.sha256(firmware).digest()
        ws, wt = await start(web, PORT + 9); base = f"http://127.0.0.1:{PORT + 9}"
        async def page():
            async with connect(f"ws://127.0.0.1:{PORT + 2}/ws", max_size=None) as w:
                async for x in w:
                    x = json.loads(x)
                    if x["type"] in ("preview_image", "state"): seen.append(x)
                    if x["type"] == "take_snapshot":
                        await w.send(json.dumps({"type": "snapshot", "id": x["id"], "jpeg": base64.b64encode(b"\xff\xd8%d" % x["quality"]).decode()}))
        pt = asyncio.create_task(page()); await until(lambda: seen)
        def form(p, boundary, name): return p[0]["content-type"] == f"multipart/form-data; boundary={boundary}" and f'name="file"; filename="{name}"\r\nContent-Type: image/jpeg\r\n\r\n'.encode() + b"\xff\xd8" in p[1]
        async def photo():
            tool = "self.camera.take_photo"; none = await call(tool, question="何色")
            await rpc("initialize", {"capabilities": {"vision": {"url": base + "/ok", "token": "T"}}}); g = await call(tool, question="何色"); p = posts[-1]
            shown = seen[-1].get("preview_shown"); await rpc("initialize", {"capabilities": {"vision": {"url": base + "/bad"}}}); bad = await call(tool, question="何色")
            ok = form(p, "----ESP32_CAMERA_BOUNDARY", "camera.jpg") and 'name="question"\r\n\r\n何色\r\n'.encode() in p[1] and p[0]["authorization"] == "Bearer T" and {"device-id", "client-id"} <= set(p[0])
            return defined(tool, {"question": {"type": "string"}}) and txt(g) == '{"text":"赤"}' and ok and shown and (none["code"], bad["code"]) == (-32603, -32603), (none, g, shown, bad)
        await item(M, "共通ツール self.camera.take_photo", "mcp_server.cc:92-119, esp_video.cc:945", photo())
        user = "xiaozhi v2.5.2 mcp_server.cc:124-327"
        async def info():
            g = json.loads(txt(await call("self.get_system_info")))
            return defined("self.get_system_info", {}, True) and (g["version"], g["flash_size"], g["chip_model_name"], g["application"]["name"], g["display"], g["board"]["name"]) \
                == (2, 16777216, "esp32s3", "stack-chan", {"monochrome": False, "width": 320, "height": 240}, "m5stack-stack-chan"), g
        await item(M, "利用者向けツール self.get_system_info", user, info())
        async def size():
            g = json.loads(txt(await call("self.screen.get_info"))); return defined("self.screen.get_info", {}, True) and g == {"width": 320, "height": 240, "monochrome": False}, g
        await item(M, "利用者向けツール self.screen.get_info", user, size())
        async def url():
            g = txt(await call("self.assets.set_download_url", url="http://127.0.0.1/a.bin"))
            return defined("self.assets.set_download_url", {"url": {"type": "string"}}, True) and g == "true" and sim.memory["assets_url"] == "http://127.0.0.1/a.bin", g
        await item(M, "利用者向けツール self.assets.set_download_url", user, url())
        async def reboot():
            await call("self.robot.create_reminder", duration_seconds=600); g = txt(await call("self.reboot"))
            before = json.loads(txt(await call("self.robot.get_reminders"))); await asyncio.sleep(2.4)  # 頼まれて1秒後に切断し、その1秒後に再起動
            after = json.loads(txt(await call("self.robot.get_reminders"))); s = await status()
            return defined("self.reboot", {}, True) and g == "true" and len(before) == 1 and after == [] and s["audio_speaker"]["volume"] == 35, (g, before, after, s)
        await item(M, "利用者向けツール self.reboot", user, reboot())
        async def snap():
            tool = "self.screen.snapshot"; g = [await call(tool, url=base + "/ok"), await call(tool, url=base + "/ok", quality=30)]; p = posts[-2:]; bad = await call(tool, url=base + "/bad")
            props = {"url": {"type": "string"}, "quality": I(80, 1, 100)}; s = users[tool]["inputSchema"]
            return s["properties"] == props and s["required"] == ["url"] and tool not in tools and [txt(x) for x in g] == ["true"] * 2 and all(form(x, "----ESP32_SCREEN_SNAPSHOT_BOUNDARY", "screenshot.jpg") for x in p) \
                and [b"\xff\xd8" + q in x[1] for q, x in zip((b"80", b"30"), p)] == [True, True] and bad == {"code": -32603, "message": "Unexpected status code: 500"}, (g, bad)
        await item(M, "利用者向けツール self.screen.snapshot", user, snap())
        async def preview():
            tool = "self.screen.preview_image"; await until(lambda: not seen[-1].get("preview_shown", True), 8); g = await call(tool, url=base + "/png"); t0 = time.perf_counter()
            await until(lambda: seen[-1].get("preview_shown"), 1); image = next(x["image"] for x in reversed(seen) if x["type"] == "preview_image")
            await until(lambda: seen[-1].get("preview_shown") is False, 8); d = time.perf_counter() - t0; bad = await call(tool, url=base + "/gif")
            return defined(tool, {"url": {"type": "string"}}, True) and txt(g) == "true" and base64.b64decode(image.split(",")[1]) == png.getvalue() and abs(d - 6) < .3 and bad["code"] == -32603, (g, f"{d:.2f}s", bad)
        await item(M, "利用者向けツール self.screen.preview_image", user + ", stackchan_display.cc:417", preview())
        async def upgrade():
            tool = "self.upgrade_firmware"; p = users[tool]["inputSchema"]
            async def watch(kind, seconds):
                g = txt(await call(tool, url=f"{base}/{kind}")); t0 = time.perf_counter(); said = []
                while time.perf_counter() - t0 < seconds:
                    if not said or said[-1][1] != sim.speech_text: said.append((round(time.perf_counter() - t0, 1), sim.speech_text))
                    await asyncio.sleep(.01)
                return g, said
            await call("self.robot.create_reminder", duration_seconds=600); g, bad = await watch("broken", 7.6); kept = len(sim.reminders.active); g2, good = await watch("firmware", 6.6)
            start = ["System is upgrading...", "New version (Manual upgrade)"]; words = lambda s: [x for _, x in s if x and not x.endswith("KB/s")]
            return (tool not in tools and "url" not in p.get("required", []) and g == g2 == "true" and words(bad)[-3:] == [*start, "Upgrade failed"] and words(good)[-3:] == [*start, "Upgrade successful, rebooting..."]
                    and good[-1][1] == "" and 5.8 <= good[-1][0] <= 6.4 and kept == 1 and sim.reminders.active == []), (bad, good, kept)
        await item(M, "利用者向けツール self.upgrade_firmware", user + ", application.cc:1208, ota.cc:280", upgrade())
        pt.cancel(); ws.should_exit = True; await wt
    s.should_exit = True; await t; srv.close()

    P = "本体の画面と動き (M5Stack 製品版)"
    await talk(P)
    sim = SimLoop(ConnectionManager().broadcast, profile="m5stack")
    def run(seconds): return [sim._tick(8) for _ in range(math.ceil(seconds / .016))]
    async def blink():
        w = [f["avatar"]["left_eye"]["weight"] for f in run(12)]; n = sum(a == 100 and b == 25 for a, b in zip(w, w[1:]))
        return n == 2 and set(w) == {25, 100}, (n, sorted(set(w)))
    await item(P, "瞬き (5.2〜5.7 秒おき)", "blink.h", blink())
    async def breath():  # 待機中の表情でも口の位置が変わるので、その間は止める。それまでのずれは残るので、幅で見る
        sim.idle_paused = True; y = [f["avatar"]["mouth"]["y"] for f in run(7)]; sim.idle_paused = False; return 20 < max(y) - min(y) <= 32, (min(y), max(y))
    await item(P, "呼吸で顔が上下する", "breath.h", breath())
    async def pet():
        a = sim.head_angles()
        for z in ([3, 0, 0], [0, 3, 0], [0, 0, 3]): sim.touch(z); f = run(.1)[-1]
        m = max(max(abs(math.degrees(x["pan"]) * 10 + a[0]), abs(math.degrees(x["tilt"]) * 10 - a[1])) for x in run(1.5)); sim.touch([0, 0, 0]); e = run(4)[-1]
        return f["expression"] == 1 and f["avatar"]["decorations"]["heart"] is not None and m > 20 and e["expression"] == 0, (f["expression"], m)
    await item(P, "頭をなでると喜び、首を動かす", "head_pet.h", pet())
    async def pet_idle():
        """なで続ける間も、待機中の首の動きは続く。振っている間は止まる。"""
        sim.reset(); sim.set_mode("idle"); run(12)
        for z in ([3, 0, 0], [0, 3, 0], [0, 0, 3]): sim.touch(z); run(.1)
        run(2); goals = {(sim._motion.yaw.goal, sim._motion.pitch.goal) for _ in range(120) if run(.25)}; sim.touch([0, 0, 0]); run(6)
        sim.shake(); run(2); still = {sim.head_angles()[0] for i in range(80) if run(.25) and (i % 8 or sim.shake() is None)}; sim.set_mode("manual"); sim.reset(); return 3 <= len(goals) <= 9 and max(map(abs, still)) <= 4, (len(goals), still)
    await item(P, "なで続ける間も待機中の首の動きは続き、振っている間は続かない", "idle_motion.h:40-73, head_pet.h, imu.h:56-60", pet_idle())
    async def one_eye():
        got = []
        for name in ("happy", "angry", "sad"):
            sim.avatar.set_emotion(name); got.append((sim.avatar.left_eye.rotation, sim.avatar.right_eye.rotation))
        sim.avatar.set_emotion("neutral")
        return got == [(1550, -1550), (450, -450), (-400, 400)], got
    await item(P, "表情で両目の向きが左右対称に変わる", "eyes.cpp setRotation (止めていない値で描く), setEmotion", one_eye())
    async def shake():
        sim.shake(); f = run(.2)[-1]["avatar"]["decorations"]; e = run(4.5)[-1]["avatar"]["decorations"]; return f["dizzy"] is not None and e["dizzy"] is None, f
    await item(P, "本体を振ると目を回し、元に戻る", "imu.h", shake())
    async def idleface():
        """240秒の目と口の変化。変わった時刻の間隔は、公式の 2〜6 秒より短くならない。"""
        sim.reset(); fs = [f["avatar"] for f in run(240)]
        s = [(f["left_eye"]["x"], f["right_eye"]["x"], f["mouth"]["rotation"]) for f in fs]
        at = [i / 60 for i, (a, b) in enumerate(zip(s, s[1:])) if a != b]; gaps = [b - a for a, b in zip(at, at[1:])]
        x = [a for a, _, _ in s]; r = [c - 3600 if c > 1800 else c for _, _, c in s]
        ok = (all(a == b for a, b, _ in s) and -20 <= min(x) < -10 and 10 < max(x) <= 20 and any(r) and max(map(abs, r)) <= 30
              and (0, 0, 0) in s[60:] and min(gaps) > 1.9 and 3 < st.median(gaps) < 6)
        return ok, (min(x), max(x), min(r), max(r), round(min(gaps), 2), round(st.median(gaps), 2))
    await item(P, "待機中の表情の変化", "idle_expression.h", idleface())
    async def idlehead():
        """240秒の首の角度。止まった状態から動き出す間隔は、公式の 4〜8 秒より短くならない。"""
        sim.reset(); sim.set_mode("idle"); fs = run(240); sim.set_mode("manual")
        yaw = [-math.degrees(f["pan"]) for f in fs]; pitch = [math.degrees(f["tilt"]) for f in fs]
        moving = [max(abs(a - yaw[i]), abs(b - pitch[i])) > .7 for i, (a, b) in enumerate(zip(yaw[12:], pitch[12:]))]
        at = [i * .016 for i, (a, b) in enumerate(zip(moving, moving[1:])) if b and not a and not any(moving[max(0, i - 30):i])]
        gaps = [b - a for a, b in zip(at, at[1:])]
        ok = (-81 < min(yaw) < -20 and 20 < max(yaw) < 81 and min(pitch) > 2 and 35 < max(pitch) < 61
              and .7 < at[0] < 1.3 and min(gaps) > 3.7 and 4 < st.median(gaps) < 9)
        return ok, [round(v, 1) for v in (min(yaw), max(yaw), min(pitch), max(pitch), at[0], min(gaps), st.median(gaps))]
    await item(P, "待機中の首の動き", "idle_motion.h", idlehead())
    async def sleep():
        look = lambda f: (f["expression"], f["speech_text"], round(math.degrees(f["tilt"])))
        sim.reset(); sim.set_battery(50, False); sim.set_mode("idle"); awake = look(run(299)[-1]); f = run(8); asleep = look(f[-1]); still = {round(math.degrees(x["pan"])) for x in run(60)}
        sim.set_battery(50, True); woken = look(run(1)[-1]); run(310); charged = look(run(.1)[-1]); sim.set_battery(50, False); again = look(run(299)[-1]); sim.set_mode("manual")
        return awake[1] == again[1] == charged[1] == woken[1] == "" and asleep[:2] == (2, "Zzz…") and asleep[2] <= 3 and len(still) == 1 and woken[0] == 0, (awake, asleep, still, woken, charged, again)
    await item(P, "300秒触らないと眠る", "stackchan.cc:342-471, power_save_timer.cc, stackchan_display.cc:348", sleep())
    async def let_go():
        """止まった首を手で動かすと、放した角度に残る。次の動きは、そこから始まる。"""
        at = lambda: read_head(*sim.head_pose()); near = lambda a, b: all(abs(x - y) <= 4 for x, y in zip(a, b)); hold = lambda y, p: sim.hold_head(-math.radians(y), math.radians(p))
        sim.reset(); sim.move_head(200, 300, (170, 26)); run(3); start = at(); hold(-40, 60); run(.5); held = at(); sim.hold_head(None, None); run(2); left = at()
        sim.move_head(-400, 200, (170, 26)); f = run(3); jump = max(abs(math.degrees(b["pan"] - a["pan"])) for a, b in zip(f, f[1:])); return near(start, (200, 300)) and near(held, (-400, 600)) and near(left, (-400, 600)) and near(at(), (-400, 200)) and jump < .5, (start, held, left, at(), jump)
    await item(P, "止まったあとに首の力を抜く", "servo.cpp:58-67, servo.h setAutoAngleSyncEnabled", let_go())
    async def protect():
        """上下を押さえると約 0.1〜0.2 秒であきらめ、その先へは動かなくなる。左右は放すと続ける。"""
        at = lambda: read_head(*sim.head_pose()); go = lambda y, p, s=3: (sim.move_head(y, p, (170, 26)), run(s), at())[2]
        sim.reset(); go(0, 200); sim.move_head(300, 700, (170, 26)); run(.1); sim.hold_head(*sim.head_pose()); run(.4); y, p = at(); sim.hold_head(None, None); run(2); after = at()
        up = go(0, 800); down = go(0, 100); up2 = go(0, 800); sim.set_mode("idle"); high = max(math.degrees(f["tilt"]) for f in run(60)) * 10; sim.set_mode("manual")
        sim.reset(); fresh = go(0, 800); ok = 200 < p < 500 and abs(after[1] - p) <= 4 and abs(after[0] - 300) <= 4 and abs(up[1] - p) <= 4 and abs(down[1] - 100) <= 4 and abs(up2[1] - p) <= 4 and high < p + 10 and abs(fresh[1] - 800) <= 4
        return ok, (y, p, after, up, down, up2, round(high), fresh)
    await item(P, "首が押さえられたときの保護", "hal_servo.cpp update_stall_protection, handle_stall", protect())
    async def brief():
        """すぐ放したとき、目標のすぐ近くで押さえたときは、あきらめない。"""
        at = lambda: read_head(*sim.head_pose()); sim.reset(); sim.move_head(0, 200, (170, 26)); run(3); sim.move_head(0, 700, (170, 26)); run(.1); sim.hold_head(None, sim.head_pose()[1]); run(.05); sim.hold_head(None, None); run(3); a = at()
        sim.move_head(0, 200, (170, 26)); run(3); sim.move_head(0, 220, (170, 26)); sim.hold_head(None, math.radians(20)); run(1); sim.hold_head(None, None); sim.move_head(0, 700, (170, 26)); run(3); return abs(a[1] - 700) <= 4 and abs(at()[1] - 700) <= 4, (a, at())
    await item(P, "短い間だけ押さえたときと、目標の近くで押さえたときは、首の保護が働かない", "hal_servo.cpp kStallConfirmSamples, kStallMinTargetDeltaRaw", brief())
    rec(P, "MCP は会話画面、遠隔操作は AVATAR 画面だけで動く", "app_ai_agent.cpp, app_avatar.cpp", False, "同時に両方使える")

# ---- 3. 首の動きの数値とばらつき ------------------------------------------------
def spring(speed):
    """servo.cpp map_speed_to_spring_options の (stiffness, damping)。"""
    k = 10 + (min(max(speed, 0), 1000) / 1000) ** 2 * 640
    return k, 2 * math.sqrt(k)


def curve(start, legs, dur):
    """公式のばねの式を 0.1 ms 刻みで積分した角度 (度、20 ms ごと)。

    ``legs`` は (始まる時刻, 目標, stiffness, damping) の並び。途中の命令では速度を保つ。
    実機は目標が変わるとき、動き始めからの時間をもう一度足してから切り替える
    (animate_value.cpp の move が value() を呼び、更新を固定の刻みで進めた分と二重になる)。
    """
    x, v, dt, out, legs = start, 0.0, 1e-4, [], list(legs)
    begin, goal, k, c = legs.pop(0)
    first = begin
    for i in range(int(dur / dt)):
        if legs and i * dt >= legs[0][0]:
            for _ in range(int((i * dt - begin) / dt)):
                v += (-k * (x - goal) - c * v) * dt
                x += v * dt
            begin, goal, k, c = legs.pop(0)
        if i % 200 == 0:
            out.append(x)
        if i * dt >= first:
            v += (-k * (x - goal) - c * v) * dt
            x += v * dt
    return out


async def motion_error():
    """首の動きと公式の式との差。

    実機と同じく指令は 20 ms ごとに変わり、命令がその間のどこに来るかで差が変わる。
    そのため、命令の時刻を 2 ms ずつずらした 10 通りで測る。
    """
    result = {}
    for speed in (150, 500, 1000):
        ref, errors = curve(0, [(0, 30, *spring(speed))], 3), []
        for lead in range(10):
            sim = SimLoop(ConnectionManager().broadcast, profile="m5stack")
            for _ in range(150 + lead):
                sim._tick(1)
            t0, squares = sim._t, []
            sim.move_head(300, None, spring_for_speed(speed))
            while (t := sim._t - t0) < 2.9:
                i, part = int(t / 0.02), t / 0.02 % 1
                goal = ref[i] * (1 - part) + ref[i + 1] * part
                squares.append((-math.degrees(sim._robot.pan) - goal) ** 2)
                sim._tick(1)
            errors.append(math.sqrt(st.mean(squares)))
        result[f"速度{speed}で30度動かしたときの、公式の式との差の RMS (度)"] = errors
    return result


async def pace():
    """実時間に対する、シミュレータの時間の進み方 (5回)。"""
    values = []
    for _ in range(5):
        sim = SimLoop(ConnectionManager().broadcast, profile="m5stack")
        task = asyncio.create_task(sim.run())
        await asyncio.sleep(0.3)
        t0, real0 = sim._t, time.perf_counter()
        await asyncio.sleep(5)
        values.append((sim._t - t0) / (time.perf_counter() - real0))
        sim.stop()
        await task
    return {"実時間に対する時間の進み方": values}


async def scenario(script="scenario_check.py"):
    """続けた操作の照合。シミュレータを何台も起動するので別のファイルに分けてある。"""
    with TemporaryDirectory() as d:
        out = Path(d) / "scenario.json"
        process = await asyncio.create_subprocess_exec(
            sys.executable, Path(__file__).with_name(script), "--json", out,
            stdout=asyncio.subprocess.DEVNULL,
        )
        if await process.wait():
            raise SystemExit("続けた操作の照合が途中で止まりました")
        RESULTS.extend(json.loads(out.read_text(encoding="utf-8")))


PARTS = {"ai2": ai2, "product": product, "motion": motion_error, "pace": pace, 
         "scenario": scenario, "scenario2": lambda: scenario("scenario_check_2.py"),
         "scenario3": lambda: scenario("scenario_check_3.py"),
         "scenario4": lambda: scenario("scenario_check_4.py"),
         "scenario5": lambda: scenario("scenario_check_5.py"),
         "detail": lambda: scenario("detail_check.py"), "ex": lambda: scenario("ex_check.py"),
         "ex2": lambda: scenario("ex_check_2.py"), "live": lambda: scenario("ex_live_check.py"),
         "live2": lambda: scenario("ex_live_check_2.py"), "apps": lambda: scenario("apps_check.py"),
         "apps2": lambda: scenario("apps_check_2.py"),
         "setup": lambda: scenario("setup_check.py"), "setup2": lambda: scenario("setup_check_2.py")}
ALONE = ("apps", "apps2", "ex", "ex2", "live", "live2", "scenario", "scenario2", "scenario3", "scenario4", "scenario5",
         "setup", "setup2")  # 重いので、ほかの部分が終わってから1つずつ動かす


async def run_part(name, port):
    """別のプロセスで1つの部分を動かし、結果を受け取る。"""
    process = await asyncio.create_subprocess_exec(
        sys.executable, __file__, "--worker", name, "--port", str(port),
        stdout=asyncio.subprocess.PIPE,
    )
    out, _ = await process.communicate()
    if process.returncode:
        raise SystemExit(f"{name} の照合が途中で止まりました")
    return json.loads(out.decode().splitlines()[-1])


async def run_all(names, port):
    together = [n for n in names if n not in ALONE]
    parts = await asyncio.gather(*(run_part(n, port + 10 * i) for i, n in enumerate(together)))
    for name in ALONE:
        if name in names:
            parts.append(await run_part(name, port))
    return {
        "items": [r for p in parts for r in p["items"]],
        "numbers": {k: v for p in parts for k, v in p["numbers"].items()},
    }


def target(area):
    """点数を分けて出す対象。"""
    if "無線アプリ" in area:
        return "M5Stack 製品版の無線アプリ"
    if "初期設定" in area:
        return "M5Stack 製品版の Wi-Fi の設定"
    if "既定ビルド" in area:
        return "AI_StackChan_Ex 既定ビルド"
    return "AI_StackChan_Ex" if "AI_StackChan_Ex" in area else "AI_StackChan2 と M5Stack 製品版"


def report(result):
    areas = {}
    for r in result["items"]:
        areas.setdefault(r["area"], Counter())[r["state"]] += 1
    total = Counter(r["state"] for r in result["items"])
    for area, count in [*areas.items(), ("合計", total)]:
        n = sum(count.values())
        print(f"{area}: 一致 {count['一致']} / 不一致 {count['不一致']} / 未対応 {count['未対応']} / 計 {n}")
    for name in sorted({target(r["area"]) for r in result["items"]}):
        states = [r["state"] for r in result["items"] if target(r["area"]) == name]
        n = states.count("一致")
        print(f"点数 ({name}): {n} / {len(states)} ({100 * n / len(states):.1f}%)")
    for state in ("不一致", "未対応"):
        for r in result["items"]:
            if r["state"] == state:
                print(f"  {state}: [{r['area']}] {r['name']} | {r['got']}")
    for name, values in result["numbers"].items():
        print(f"{name}: {st.mean(values):.4f} ± {st.stdev(values):.4f}")


def main():
    global PORT
    print_safely()
    os.environ["PYTHONUTF8"] = "1"  # 部分ごとの別のプロセスも、日本語を出せるようにする
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--part", action="append", choices=PARTS, help="この部分だけ照合する")
    ap.add_argument("--port", type=int, default=18000, help="使うポートの先頭 (50個使う)")
    ap.add_argument("--json", type=Path, help="結果を保存するファイル")
    ap.add_argument("--like-device", action="store_true",
                    help="--like-device を付けて起動したシミュレータを測る (点数の記録には使わない)")
    ap.add_argument("--worker", choices=PARTS, help=argparse.SUPPRESS)
    args = ap.parse_args()
    PORT = args.port
    if args.like_device:
        os.environ["CHECK_LIKE_DEVICE"] = "1"  # 部分ごとの別のプロセスにも伝わる
    if args.worker:
        nums = run_precisely(PARTS[args.worker]()) or {}
        print(json.dumps({"items": RESULTS, "numbers": nums}))
        return
    result = run_precisely(run_all(args.part or list(PARTS), args.port))
    report(result)
    if args.json:
        args.json.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
