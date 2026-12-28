"""細かな動きの照合。公式コードとシミュレータを関数ごとに見比べて見つけた違いを確かめる。

本体側の部品を直接動かし、時間は進めたい分だけ計算で進める。期待する値は公式コードの
式から別に計算したもの、または公式コードを読んで決めたもの。
"""

import argparse
import asyncio
import base64
import json
import math
import re
import socket
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from websockets.asyncio.server import serve
from websockets.sync.client import connect

from stackchan_sim.emulator import Emulator
from stackchan_sim.web.listening import run_precisely
from stackchan_sim.web.m5stack_agent import AgentClient
from stackchan_sim.web.m5stack_control import Control
from stackchan_sim.web.m5stack_remote import RemoteClient, encode
from stackchan_sim.web.simloop import SimLoop

AI2 = "HTTP API (AI_StackChan2)"
REMOTE = "遠隔操作 (M5Stack 製品版)"
TALK = "会話 (M5Stack 製品版)"
MCP = "MCP ツール (M5Stack 製品版)"
ITEMS = []


def item(area, name, source):
    def add(fn):
        ITEMS.append((area, name, source, fn))
        return fn
    return add


async def ignore(message):
    pass


class Remote:
    """遠隔操作の本体。サーバーにはつながず、届いた命令として直接渡す。"""

    def __init__(self):
        self.sim = SimLoop(ignore, profile="m5stack")
        self.sim.agent_screen = False
        self.client = RemoteClient(self.sim, "http://127.0.0.1:1")

    def send(self, kind, payload):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload).encode()
        self.client.handle(encode(kind, payload))

    def run(self, seconds):
        for _ in range(round(seconds / 0.002)):
            self.sim._tick(1)

    @property
    def yaw(self):
        return -math.degrees(self.sim._robot.pan)


def strong_spring(t, start, goal, k, c, velocity=0.0):
    """行き過ぎないばねの t 秒後の角度と速さ。spring.cpp の init、calc_position、calc_velocity_analytical の
    Overdamped の式のまま。正しい物理の式より割り算が1回多く (_velocity_c1)、実機もそう動く。"""
    delta = goal - start
    undamped = math.sqrt(k)
    ratio = c / (2 * undamped)
    assert ratio > 1
    damped = undamped * math.sqrt(ratio * ratio - 1)
    c1, c2 = (-velocity + ratio * undamped * delta) / damped, damped * delta
    envelope = math.exp(-ratio * undamped * t)
    sinh, cosh = math.sinh(damped * t), math.cosh(damped * t)
    part = c1 * sinh + c2 * cosh
    speed = envelope * (ratio * undamped * part / damped - (c1 * cosh + c2 * sinh))
    return goal - envelope * part / damped, speed


def slow_move(seconds, change=None):
    """0 度から 60 度へ、SLOW のばねで動いた後の角度。change 秒後に、目標が 60.1 度に変わる。
    そのとき、時間は2回数えられる (animate_value.cpp move)。"""
    if change is None:
        return strong_spring(seconds, 0, 60, 20, 9)[0]
    angle, speed = strong_spring(2 * change, 0, 60, 20, 9)
    return strong_spring(seconds - change, angle, 60.1, 20, 9, speed)[0]



class Device(Emulator):
    """AI_StackChan2 互換の本体。HTTP の要求は、送るバイト列をそのまま書く。"""

    def ask(self, line, *headers, body=b"", timeout=8, stay=False):
        """答えを受け取る。curl などと同じく、答えの終わりで切る。stay なら本体が切るまで待つ。"""
        host, port = self.api_url.removeprefix("http://").split(":")
        text = "\r\n".join([f"{line} HTTP/1.1", "Host: x", *headers, "", ""]).encode()
        with socket.create_connection((host, int(port)), timeout=timeout) as sock:
            sock.sendall(text + body)
            answer = b""
            try:
                while part := sock.recv(4096):
                    answer += part
                    head, blank, content = answer.partition(b"\r\n\r\n")
                    length = re.search(rb"(?i)\r\ncontent-length: *(\d+)", head)
                    if not stay and blank and length and len(content) >= int(length[1]):
                        break
            except TimeoutError:
                pass
            return answer.decode()

    def post(self, path, kind, body, method="POST"):
        body = body.encode()
        return self.ask(f"{method} {path}", f"Content-Type: {kind}", f"Content-Length: {len(body)}",
                        "Connection: close", body=body)

    def get(self, path):
        return self.ask(f"GET {path}", "Connection: close")

    @property
    def said(self):
        return self.status().last_speech


def form(*parts, boundary="b"):
    lines = []
    for name, value in parts:
        lines += [f"--{boundary}", f'Content-Disposition: form-data; name="{name}"', "", value]
    return "\r\n".join([*lines, f"--{boundary}--", ""])


def shown_args(answer):
    """404 のページに出る、引数の数と中身。"""
    return answer.partition("Arguments: ")[2].partition("</body>")[0]


@item(AI2, "URL に日本語をそのまま書いた要求を受ける", "Parsing.cpp _parseRequest")
async def raw_url():
    with Device(speed=20) as d:
        answer = d.get("/speech?say=こんにちは")
        return "200 OK" in answer and d.said == "こんにちは", (answer[:20], d.said)


@item(AI2, "%26 と %3D も引数の区切りになる", "Parsing.cpp _parseRequest (urlDecode の後に分ける)")
async def decoded_first():
    with Device(speed=20) as d:
        got = shown_args(d.get("/none?a=1%26b%3D2"))
        return got == "2\n a: 1\n b: 2\n", got


@item(AI2, "= のない引数は数えない", "Parsing.cpp _parseArguments")
async def no_equals():
    with Device(speed=20) as d:
        got = shown_args(d.get("/none?a&b=&c=3"))
        return got == "2\n b: \n c: 3\n", got


@item(AI2, "本文のない POST は、前の要求の引数を使う", "Parsing.cpp _parseRequest (contentLength が 0)")
async def old_args():
    with Device(speed=20) as d:
        d.get("/none?a=1")
        got = shown_args(d.post("/none?b=2", "text/plain", ""))
        return got == "1\n a: 1\n", got


@item(AI2, "長さを書かずに分けて送った本文は読まない", "Parsing.cpp _parseRequest (Content-Length だけを見る)")
async def chunked():
    with Device(speed=20) as d:
        d.post("/role_set", "text/plain", "猫")
        d.get("/role")
        d.ask("POST /role_set", "Content-Type: text/plain", "Transfer-Encoding: chunked", "Connection: close",
              body=b"3\r\ndog\r\n0\r\n\r\n")
        got = d.get("/role_get")
        return "dog" not in got and "猫" not in got, got[-120:]


@item(AI2, "404 のページのパスは %20 などを戻さず、GET 以外は POST と出す", "main.cpp handleNotFound")
async def raw_path():
    with Device(speed=20) as d:
        got = [d.ask(f"{m} /a%20b", "Connection: close").partition("URI: ")[2][:20] for m in ("GET", "OPTIONS")]
        return got == ["/a%20b\nMethod: GET\nA", "/a%20b\nMethod: POST\n"], got


@item(AI2, "フォームの引数は URL の引数より先で、改行は LF になる", "Parsing.cpp _parseForm")
async def form_first():
    with Device(speed=20) as d:
        got = shown_args(d.post("/none?a=url", "multipart/form-data; boundary=b",
                                form(("a", "\r\n一\r\n\r\n二"), ("b", "x"))))
        return got == "3\n a: 一\n\n二\n b: x\n a: url\n", got


@item(AI2, "区切りの文字列を引用符で囲んだフォームには答えない", "Parsing.cpp _parseForm")
async def quoted():
    with Device(speed=20) as d:
        got = d.post("/speech", 'multipart/form-data; boundary="b"', form(("say", "x")))
        return got == "" and d.said == "", (got, d.said)


@item(AI2, "待つ間に相手が諦めた要求も、後で処理する", "main.cpp loop, WiFiClient (受信待ちに残る)")
async def gave_up():
    with Device() as d:
        d.get("/speech?say=長めの話をしています")
        d.ask("GET /speech?say=next", timeout=0.2)
        d.wait_until(lambda s: s.last_speech == "next", timeout=5)
        return True, d.said


@item(AI2, "1つの接続で1つの要求に答えて切る", "ESP32WebServer.cpp _prepareHeader, handleClient (相手が切るのを2秒待つ)")
async def one_each():
    with Device(speed=20) as d:
        start = time.perf_counter()
        got = d.ask("GET /inline", timeout=3, stay=True)
        took = time.perf_counter() - start
        return "connection: close" in got.lower() and 1.9 < took < 2.5, round(took, 2)


@item(AI2, "応答のヘッダーは3つだけで、順番と大文字小文字も実機と同じ", "ESP32WebServer.cpp:255-282 _prepareHeader")
async def headers():
    with Device(speed=20) as d:
        got = d.ask("GET /inline").partition("\r\n\r\n")[0].split("\r\n")
        return got == ["HTTP/1.1 200 OK", "Content-Type: text/plain", "Content-Length: 18", "Connection: close"], got


@item(AI2, "話している間は、黙っている接続も、答えの後に切らない接続も切らない", "main.cpp:1312-1328 (mp3 の間は handleClient を呼ばない)")
async def timers_wait():
    with Device() as d:
        host, port = d.api_url.removeprefix("http://").split(":")
        start = time.perf_counter()
        with socket.create_connection((host, int(port)), timeout=9) as stays:
            stays.sendall("GET /speech?say={} HTTP/1.1\r\nHost: x\r\n\r\n".format("あ" * 25).encode())  # 3 秒
            while (part := stays.recv(4096)) and not part.endswith(b"OK"):
                pass
            stays.recv(1)
            closed = time.perf_counter() - start
        d.get("/speech?say=" + "い" * 25)
        with socket.create_connection((host, int(port)), timeout=9) as late:
            time.sleep(1.7)
            late.sendall(b"GET /inline HTTP/1.1\r\nHost: x\r\n\r\n")
            answer = b""
            while part := late.recv(4096):  # 本文は後から別に届くことがある
                answer += part
        return 2.9 < closed < 3.7 and answer.endswith(b"well"), (round(closed, 2), answer[-10:])


@item(AI2, "長い文も終わりまで話し、文が倍なら時間も長い", "main.cpp Voicevox_tts, 1312-1328 (mp3 が終わるまで)")
async def long_speech():
    with Device(speed=20) as d:
        took = []
        for length in (80, 160):
            start = d.status().t
            await asyncio.to_thread(d.get, "/speech?say=" + "あ" * length)
            took.append(await asyncio.to_thread(lambda: d.wait_until(lambda s: not s.speaking, 10).t - start))
        return took[1] > 1.5 * took[0], took


@item(AI2, "話し終わってから次の要求まで 0.2 秒あく", "main.cpp:1314-1327 delay(200)")
async def pause():
    with Device() as d:
        d.get("/speech?say=a")
        d.wait_until(lambda s: not s.speaking)
        start = time.perf_counter()
        d.get("/face?expression=5")
        took = time.perf_counter() - start
        return 0.12 < took < 0.35, round(took, 2)


@item(AI2, "設定のページの題名、入力欄、今の役割を出さないこと", "main.cpp APIKEY_HTML, ROLE_HTML")
async def pages():
    with Device(speed=20) as d:
        d.post("/role_set", "text/plain", "ひみつの役割")
        key, role = d.get("/apikey"), d.get("/role")
        want = {"<title>APIキー設定</title>": key, 'id="openai"': key, 'id="voicevox"': key, 'id="sttapikey"': key,
                "送信する": key, "<title>ロール設定</title>": role, 'id="textarea"': role}
        missing = [text for text, page in want.items() if text not in page]
        return not missing and "ひみつ" not in role, missing


@item(AI2, "画面の右を押すと、音が鳴り終わる0.5秒後に表情が変わり、1秒後に話す", "main.cpp sw_tone, report_batt_level")
async def beep():
    with Device() as d, connect(d.dashboard_url.replace("http", "ws") + "/ws") as ws:
        start = time.perf_counter()
        ws.send(json.dumps({"type": "press", "area": "battery"}))
        d.wait_until(lambda s: s.expression == "happy", timeout=5)
        face = time.perf_counter() - start
        d.wait_until(lambda s: s.speaking, timeout=5)
        speech = time.perf_counter() - start
        return 0.45 < face < 0.75 and 1.45 < speech < 1.8, (round(face, 2), round(speech, 2))


@item(AI2, "押した場所に合わせて音が鳴る。音量は /setting の値", "main.cpp:1165-1171 sw_tone, 1246-1250, 1285")
async def beep_sounds():
    with Device() as d, connect(d.dashboard_url.replace("http", "ws") + "/ws") as ws:
        d.get("/setting?volume=255")
        for area in ("head", "wakeword", "wakeword_new"):
            ws.send(json.dumps({"type": "press", "area": area}))
            time.sleep(2.5)
        got = []
        ws.send(json.dumps({"type": "press", "area": "head"}))
        while len(got) < 5:
            message = json.loads(ws.recv(timeout=3))
            if message["type"] == "sound":
                got.append((message["name"], message["volume"]))
        want = ["beep", "beep", "beep", "low_beep", "beep"]
        return got == [(name, 100) for name in want], got


@item(AI2, "録音が終わると「わかりました」と出る", "main.cpp SpeechToText")
async def understood():
    with Device() as d, connect(d.dashboard_url.replace("http", "ws") + "/ws") as ws:
        ws.send(json.dumps({"type": "press", "area": "listen"}))
        d.wait_until(lambda s: s.speech_text == "御用でしょうか？", timeout=5)
        ws.send(json.dumps({"type": "recorded"}))
        s = d.wait_until(lambda s: s.speech_text != "御用でしょうか？", timeout=5)
        return (s.speech_text, s.expression) == ("わかりました", "happy"), s.speech_text


@item(AI2, "答えに片方だけのサロゲートがあっても、返事をして話す", "main.cpp chatGpt, ArduinoJson")
async def surrogate():
    async def backend(messages):
        return "はい\ud83d"

    with Device(speed=20, chat_backend=backend) as d:
        got = d.get("/chat?text=x")
        return "200 OK" in got and "<body>はい" in got and d.said.startswith("はい"), got[:20]


SLOW = {"stiffness": 20, "damping": 9}


@item(REMOTE, "動いている途中で同じ目標を受けても、ばねを変えない", "animate_value.cpp move, servo.cpp")
async def same_goal():
    r = Remote()
    r.send(4, {"yawServo": {"angle": 600, "spring": SLOW}})
    r.run(0.3)
    r.send(4, {"yawServo": {"angle": 600, "speed": 1000}})
    r.run(0.4)
    want = slow_move(0.7)
    return abs(r.yaw - want) < 3, (round(r.yaw, 1), round(want, 1))


@item(REMOTE, "途中で目標が変わると、首が経過時間の分だけ先へ進む", "animate_value.cpp move → value, animate.cpp update")
async def jump():
    r = Remote()
    r.send(4, {"yawServo": {"angle": 600, "spring": SLOW}})
    r.run(0.3)
    before = r.yaw
    r.send(4, {"yawServo": {"angle": 601, "spring": SLOW}})
    r.run(0.1)
    want = slow_move(0.4, change=0.3)
    return abs(r.yaw - want) < 4, (round(before, 1), round(r.yaw, 1), round(want, 1))


@item(REMOTE, "LED の変わらない色の成分は、途中で命令が来ても続きから変わる", "neon_light.cpp, color.hpp AnimateRgb_t")
async def fade_goes_on():
    r = Remote()
    r.sim.set_leds((200, 0, 0), (0, 0, 0))
    r.run(0.2)
    r.sim.set_leds((200, 90, 0), (0, 0, 0))
    r.run(0.13)
    red, green, _ = r.sim.leds[0]
    return red == 200 and 20 < green < 60, r.sim.leds[0]


@item(REMOTE, "LED は左右が別々に変わる", "neon_light.h LeftNeonLight / RightNeonLight")
async def sides():
    r = Remote()
    r.sim.set_leds((200, 0, 0), (0, 0, 0))
    r.run(0.2)
    r.sim.set_leds((200, 0, 0), (0, 200, 0))
    r.run(0.13)
    left, right = r.sim.leds[0], r.sim.leds[11]
    return left == (200, 0, 0) and 50 < right[1] < 130, (left, right)


@item(REMOTE, "通話中に画面を押しても、ダンスは止まらない", "ws_call.cpp, app_avatar.cpp:247-254")
async def press_in_call():
    r = Remote()
    keys = [{"yawServo": {"angle": a, "speed": 900}, "durationMs": 200} for a in (100, 200, 300)]
    r.send(0x14, keys)
    r.send(9, b"Kua")
    await r.client.press("accept")
    await r.client.press("face")
    await asyncio.sleep(0.5)
    r.run(1.5)
    return abs(r.yaw - 30) < 1, round(r.yaw, 1)


@item(REMOTE, "本体で電話を切ると、吹き出しは残る。相手が切ると消える", "app_avatar.cpp:159-183 onWsCallEnd (Local は何もしない)")
async def end_call():
    left = []
    for by_device in (True, False):
        r = Remote()
        r.send(9, b"Aki")
        await r.client.press("accept")
        r.send(7, {"name": "Ken", "content": "x"})
        await asyncio.sleep(0.1)
        r.run(0.2)
        if by_device:
            await r.client.press("end_call")
        else:
            r.send(12, b"")
        r.run(0.2)
        left.append((r.sim.speech_text, r.sim.caller))
    return left == [("Ken says: x", None), ("", None)], left


@item(REMOTE, "JSON の後ろに余分なバイトがあっても読む", "json_helper.cpp deserializeJson")
async def trailing():
    r, got = Remote(), []
    for angle, tail in ((100, b"\0"), (200, b" xyz"), (300, b"\0\xff\xfe")):
        r.send(4, b'{"yawServo":{"angle":%d,"speed":900}}' % angle + tail)
        r.run(1.5)
        got.append(round(r.yaw))
    return got == [10, 20, 30], got


@item(REMOTE, "通話の終わりの直後に次の着信が来ても表示する", "app_avatar.cpp onWsCallEnd")
async def next_call():
    r = Remote()
    r.send(9, b"Ann")
    r.send(0x0C, b"")
    r.send(9, b"Bob")
    await asyncio.sleep(0.05)
    return r.sim.caller == "Bob", r.sim.caller


@item(REMOTE, "通話の終わりは、長さの欄がない1バイトの命令でも効く", "hal_ws_avatar.cpp handleMessage EndCall")
async def short_end():
    r = Remote()
    r.send(9, b"Ann")
    r.client.handle(b"\x0c")
    await asyncio.sleep(0.05)
    return r.sim.caller is None, r.sim.caller


@item(REMOTE, "喜ぶ言葉は半角の空白だけで区切る", "app_avatar.cpp contains_word")
async def words():
    r, got = Remote(), []
    for text in ("ねえ\u3000hello", "ねえ hello"):
        r.send(7, {"name": "K", "content": text})
        await asyncio.sleep(0.05)
        got.append(r.sim.expression)
    return got == [0, 1], got


@item(REMOTE, "色の途中に読めない文字があると、その前までを数として使う", "color.cpp hex_to_rgb (strtoul)")
async def partial_color():
    r = Remote()
    r.send(0x14, [{"leftRgbColor": "#12GG34", "rightRgbColor": "#ZZ0000", "durationMs": 500}])
    await asyncio.sleep(0.05)
    r.run(0.5)
    got = r.sim.leds[0], r.sim.leds[11]
    return got == ((0, 0, 0x12), (0, 0, 0)), got


@item(REMOTE, "読めない首の命令も、2秒の間隔の判定に数える", "app_avatar.cpp onWsMotionData, check_auto_angle_sync_mode")
async def broken_counts():
    r = Remote()
    r.send(4, {"yawServo": {"angle": 600, "spring": SLOW}})
    r.client._control._last_motion -= 3  # 3秒前の命令だったことにする
    r.run(0.3)
    r.send(4, b"{")
    r.send(4, {"yawServo": {"angle": 601, "spring": SLOW}})
    r.run(0.1)
    want = slow_move(0.4, change=0.3)
    return abs(r.yaw - want) < 4, (round(r.yaw, 1), round(want, 1))

class Linked:
    """サーバーにつながった遠隔操作の本体。"""

    async def __aenter__(self):
        links = asyncio.Queue()

        async def server(ws):
            links.put_nowait(ws)
            await ws.wait_closed()

        self.sim = SimLoop(ignore, profile="m5stack")
        self.server = await serve(server, "127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        self.client = RemoteClient(self.sim, f"http://127.0.0.1:{port}")
        self.task = asyncio.create_task(self.client.run())
        self.ws = await asyncio.wait_for(links.get(), 5)
        await self.ws.recv()  # 挨拶
        return self

    async def __aexit__(self, *_):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.server.close()

    async def names_after(self, *messages):
        """続けて送ったあとの本体の名前。20ミリ秒の境目に当たることがあるので、5回試す。"""
        names = []
        for _ in range(5):
            for message in messages:
                await self.ws.send(message)
            await asyncio.sleep(0.1)
            names.append(self.sim.memory["device_name"])
        return names


@item(REMOTE, "続けて届いた命令は、16個までしかためない", "hal_ws_avatar.cpp:491-498, 598-605")
async def queue_count():
    async with Linked() as r:
        names = await r.names_after(*(encode(13, b"n%d" % i) for i in range(1, 31)))
        return "n16" in names, names


@item(REMOTE, "続けて届いた命令は、合わせて 256 KB までしかためない", "hal_ws_avatar.cpp:491-498")
async def queue_bytes():
    async with Linked() as r:
        big = encode(24, b"x" * 200_000)  # 24 は何もしない命令
        names = await r.names_after(encode(13, b"a"), big, encode(13, b"b" + bytes(80_000)))
        fits = await r.names_after(encode(13, b"a"), big, encode(13, b"b" + bytes(50_000)))
        return "a" in names and set(fits) == {"b"}, (names, fits)


@item(REMOTE, "Heartbeat Timeout の文は、押すと消える", "toast.cpp:76, hal_ws_avatar.cpp:172-175")
async def close_toast():
    async with Linked() as r:
        await asyncio.sleep(10.3)
        shown = r.sim.toast
        await r.client.press("toast")
        return (shown, r.sim.toast) == ("Heartbeat Timeout", ""), (shown, r.sim.toast)


# ------------------------------------------------------------------ 会話
class Talk:
    """会話サーバーと、つながった本体。"""

    async def __aenter__(self):
        self.audio, self.sent, self.links = [], [], asyncio.Queue()
        self.heard, self.broken = [], []  # 音と、JSON でない文

        async def broadcast(message):
            if message["type"] in ("audio", "stop_audio", "sound"):
                self.audio.append(message.get("name") or message["type"])

        async def server(ws):
            self.links.put_nowait(ws)
            async for message in ws:
                if not isinstance(message, str):
                    self.heard.append(message)
                    continue
                try:
                    self.sent.append(json.loads(message))
                except ValueError:
                    self.broken.append(message)

        self.sim = SimLoop(broadcast, profile="m5stack")
        self.server = await serve(server, "127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        self.client = AgentClient(self.sim, f"ws://127.0.0.1:{port}")
        self.tasks = [asyncio.create_task(self.client.run()), asyncio.create_task(self.sim.run())]
        return self

    async def __aexit__(self, *_):
        self.sim.stop()
        self.tasks[0].cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.server.close()

    async def press(self):
        self.client._last_press = -math.inf  # 続けて押すときの2秒の待ちを省く
        await self.client.press()

    async def connect(self, hello=True):
        await self.press()
        self.ws = await asyncio.wait_for(self.links.get(), 5)
        if hello:
            await self.say(type="hello", transport="websocket", session_id="s")

    async def say(self, wait=0.08, **message):
        await self.ws.send(json.dumps(message))
        await asyncio.sleep(wait)

    async def call(self, tool, wait=0.08, **arguments):
        await self.say(wait, type="mcp", payload={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                  "params": {"name": tool, "arguments": arguments}})

    def replies(self):
        return [m["payload"] for m in self.sent if m["type"] == "mcp"]


class Vision:
    """答えるまでに時間のかかる、写真の説明サービス。"""

    def __init__(self, seconds):
        self.seconds = seconds

    async def __aenter__(self):
        async def answer(reader, writer):
            await reader.readuntil(b"0\r\n\r\n")
            await asyncio.sleep(self.seconds)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")
            await writer.drain()
            writer.close()

        self.server = await asyncio.start_server(answer, "127.0.0.1", 0)
        return f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}/"

    async def __aexit__(self, *_):
        self.server.close()


@item(TALK, "挨拶の直後に届いた発話の開始を、聞き取りを始めてから処理する", "application.cc Schedule, ContinueOpenAudioChannel")
async def early_speech():
    async with Talk() as t:
        await t.connect(hello=False)
        for m in ({"type": "hello", "transport": "websocket"}, {"type": "tts", "state": "start"}):
            await t.ws.send(json.dumps(m))
        await asyncio.sleep(0.3)
        kinds = [m["type"] for m in t.sent]
        return (t.sim.conversation, kinds) == ("speaking", ["hello", "listen"]), (t.sim.conversation, kinds)


@item(TALK, "ツールの間にたまったマイクの音は、古いものから捨てる", "audio_service.cc:495-500 audio_send_queue_.pop_front")
async def oldest_sound():
    async with Talk() as t, Vision(0.8) as url:
        await t.connect()
        t.sim.vision_service = (url, "")
        await t.call("self.camera.take_photo", question="?")
        for i in range(100):
            await t.client.hear(b"n%03d" % i)
        await asyncio.sleep(1.2)
        got = [m for m in t.heard if m.startswith(b"n")]
        return len(got) >= 35 and got[-1] == b"n099" and got[0] >= b"n055", (len(got), got[:1], got[-1:])


@item(TALK, "ツールの誤りの文は、引用符もそのまま送る", "mcp_server.cc:488-498 ReplyError, protocol.cc:102")
async def raw_error():
    async with Talk() as t:
        await t.connect()
        await t.call('a"b')
        got = t.broken[-1:]
        return len(got) == 1 and got[0].endswith('"message":"Unknown tool: a"b"}}}'), got


@item(TALK, "写真を撮る間、発話の開始と画面を押す操作を待たせる", "application.cc Run, mcp_server.cc DoToolCall")
async def tool_blocks():
    async with Talk() as t, Vision(0.6) as url:
        await t.connect()
        t.sim.vision_service = (url, "")
        await t.call("self.camera.take_photo", question="?")
        await t.say(type="tts", state="start")
        before = t.sim.conversation
        await asyncio.sleep(0.8)
        after = t.sim.conversation
        await t.call("self.camera.take_photo", question="?")
        await t.press()
        await asyncio.sleep(0.2)
        early = [m["type"] for m in t.sent].count("abort")
        await asyncio.sleep(0.8)
        late = [m["type"] for m in t.sent].count("abort")
        got = before, after, early, late
        return got == ("listening", "speaking", 0, 1), got


@item(TALK, "写真を撮る間に発話が始まって終わると、表示は最後の状態だけに従う", "application.cc Run, HandleStateChangedEvent")
async def merged_states():
    async with Talk() as t, Vision(0.6) as url:
        await t.connect()
        t.sim.vision_service = (url, "")
        await t.call("self.camera.take_photo", question="?")
        for message in ({"type": "tts", "state": "start"}, {"type": "llm", "emotion": "happy"},
                        {"type": "tts", "state": "stop"}):
            await t.say(0, **message)
        t.audio.clear()
        await asyncio.sleep(0.9)
        listens = sum(m["type"] == "listen" for m in t.sent)
        got = t.sim.conversation, listens, t.audio, t.sim.expression
        return got == ("listening", 1, [], 0), got


@item(TALK, "alert の題名が状態の名前なら、LED、口、待機中の動きが変わる", "application.cc Alert, stackchan_display.cc:490-568 SetStatus")
async def alert_status():
    async with Talk() as t:
        await t.connect()
        got = []
        for status in ("Speaking...", "Standby", "Listening...", "Speaking..", "Speaking...", "Hi"):
            await t.say(0.4, type="alert", status=status, message="m", emotion="neutral")
            sim = t.sim
            got.append((sim.leds[0], sim.avatar.talkers, sim.idle_paused, sim.speech_text))
        want = [((0, 0, 50), 1, True, "m"), ((0, 0, 0), 0, False, "m"), ((0, 50, 0), 0, True, "m"),
                ((0, 50, 0), 0, True, "m"), ((0, 0, 50), 1, True, "m"), ((0, 0, 50), 1, True, "m")]
        return got == want, got


@item(TALK, "self.reboot は返事を返さず、1秒後に切断し、その1秒後に再起動する", "mcp_server.cc self.reboot, application.cc:1192-1206")
async def reboot_tool():
    async with Talk() as t:
        await t.connect()
        t.sim.create_reminder(600, "x", False)
        start = time.perf_counter()
        await t.call("self.reboot")
        await asyncio.wait_for(t.ws.wait_closed(), 5)
        closed = time.perf_counter() - start
        while t.sim.reminders.active:
            await asyncio.sleep(0.01)
        restarted = time.perf_counter() - start
        got = t.replies(), round(closed, 1), round(restarted, 1)
        return got[0] == [] and 0.9 < closed < 1.3 and 1.9 < restarted < 2.4, got


@item(TALK, "system の reboot は、すぐ切断して1秒後に再起動する", "application.cc:684-692, 1192-1206")
async def reboot_message():
    async with Talk() as t:
        await t.connect()
        t.sim.create_reminder(600, "x", False)
        start = time.perf_counter()
        await t.ws.send('{"type":"system","command":"reboot"}')
        await asyncio.wait_for(t.ws.wait_closed(), 5)
        closed, kept = time.perf_counter() - start, len(t.sim.reminders.active)
        while t.sim.reminders.active:
            await asyncio.sleep(0.01)
        restarted = time.perf_counter() - start
        return closed < 0.3 and kept == 1 and 0.9 < restarted < 1.4, (round(closed, 1), kept, round(restarted, 1))


@item(TALK, "鳴らし終えていない声は約22個まで覚え、あとは捨てる", "audio_service.h:42-43, audio_service.cc PushPacketToDecodeQueue")
async def speech_limit():
    async with Talk() as t:
        await t.connect()
        await t.say(type="tts", state="start")
        t.audio.clear()
        for _ in range(60):
            await t.ws.send(b"x")
        await asyncio.sleep(0.2)
        n = t.audio.count("audio")
        return 20 <= n <= 28, n


@item(TALK, "次の発話が始まると、前の声の残りを捨てる", "application.cc:1050-1060 ResetDecoder")
async def next_speech():
    async with Talk() as t:
        await t.connect()
        await t.say(type="tts", state="start")
        for _ in range(10):
            await t.ws.send(b"x")
        await t.say(type="tts", state="stop")
        t.audio.clear()
        await t.say(type="tts", state="start")
        return t.audio == ["stop_audio"], t.audio


@item(TALK, "10秒を過ぎて届いた挨拶の後も、接続は残り、話し始められる", "websocket_protocol.cc OpenAudioChannel, device_state_machine.cc")
async def late_hello():
    async with Talk() as t:
        await t.connect(hello=False)
        await asyncio.sleep(10.4)
        shown = t.sim.conversation, t.sim.speech_text
        await t.say(type="hello", transport="websocket", session_id="s")
        await t.say(type="tts", state="start")
        got = shown, t.sim.conversation
        return got == (("idle", "Waiting for response timeout"), "speaking"), got


@item(TALK, "警告とエラーの音を鳴らす", "application.cc:176-190, 716-720")
async def sounds():
    async with Talk() as t:
        await t.connect()
        t.audio.clear()
        await t.say(type="alert", status="x", message="y", emotion="sad")
        alert = [*t.audio]
        await t.ws.close()
        await asyncio.sleep(0.1)
        t.client._settings["url"] = "ws://127.0.0.1:1"
        t.audio.clear()
        await t.press()
        await asyncio.sleep(0.3)
        got = alert, t.audio
        return got == (["alert"], ["error"]), got


@item(TALK, "リマインダーの通知が出ている間は、画面を押しても会話を始めない", "hal.cpp:188 on_reminder_triggered")
async def press_on_notice():
    async with Talk() as t:
        t.sim.create_reminder(1, "x", False)
        await asyncio.sleep(1.2)
        await t.press()
        await asyncio.sleep(0.1)
        covered = t.sim.conversation
        t.sim.reminders.dismiss()
        await t.press()
        await asyncio.sleep(0.1)
        return (covered, t.sim.conversation) == ("idle", "connecting"), (covered, t.sim.conversation)


@item(REMOTE, "口を傾けてから開くと、傾けた時の口の中心で回る", "mouth.cpp setRotation, setWeight; json_helper.cpp update_feature")
async def turned_mouth():
    sim = SimLoop(ignore, profile="m5stack")
    sim.agent_screen = False
    control, got = Control(sim, lambda: None), []
    # 傾きと開き方を同時に送ると、傾けるのが先なので、中心は前に描いた口で決まる
    for values in ({"rotation": 300}, {"weight": 100}, {"rotation": 400, "weight": 50}):
        control.move_face({"mouth": values})
        mouth = sim._tick(8)["avatar"]["mouth"]
        got.append((mouth["weight"], mouth.get("pivot")))
    return got == [(0, 0), (100, 0), (50, 100)], got


@item(TALK, "目を回している間に来たまばたきは、治るとすぐにする", "blink.h _update; imu.h setModifyLock")
async def late_blink():
    sim = SimLoop(ignore, profile="m5stack")
    frame = lambda: sim._tick(8)["avatar"]
    for _ in range(180):  # 3秒。まばたきの時刻 (5.2秒) は目を回している4秒の間に来る
        frame()
    sim.shake()
    while frame()["decorations"]["dizzy"] is None:
        pass
    while frame()["decorations"]["dizzy"] is not None:
        pass
    weights = [frame()["left_eye"]["weight"] for _ in range(30)]
    return weights[0] == 25 and weights[-1] == 100, (weights[0], weights[-1])


@item(TALK, "眠ったあと充電で起きても、首の速さは普段のまま", "stackchan_display.cc SetEmotion, is_xiaozhi_idle")
async def awake_speed():
    sim = SimLoop(ignore, profile="m5stack")
    sim.set_battery(50, False)
    sim.set_mode("idle")
    while not sim._asleep:
        sim._tick(8)
    sim.set_battery(50, True)
    for _ in range(200):
        sim._tick(8)
    sim.turn_head(600, None, (170.0, 26.0))
    for _ in range(50):
        sim._tick(8)
    yaw = -math.degrees(sim._robot.pan)
    return yaw > 45, round(yaw, 1)


@item(MCP, "params が null の要求と、数字でない id の要求には答えない", "mcp_server.cc:404-415")
async def silent():
    async with Talk() as t:
        await t.connect()
        for extra in ({"id": 1, "params": None}, {"id": "a"}, {"id": 2.7}):
            await t.say(type="mcp", payload={"jsonrpc": "2.0", "method": "tools/list", **extra})
        got = [r["id"] for r in t.replies()]
        return got == [2], got


@item(MCP, "名前の大文字と小文字を区別しない", "mcp_server.cc (cJSON_GetObjectItem)")
async def any_case():
    async with Talk() as t:
        await t.connect()
        await t.say(type="mcp", payload={"JsonRPC": "2.0", "ID": 4, "method": "tools/call", "params": {
            "Name": "self.audio_speaker.set_volume", "arguments": {"Volume": 41}}})
        got = t.sim.output_volume, [r["id"] for r in t.replies()]
        return got == (41, [4]), got


@item(MCP, "会話中の更新が失敗すると、3秒後に待機へ戻る", "application.cc UpgradeFirmware, OnAudioChannelClosed")
async def upgrade_in_talk():
    async with Talk() as t:
        await t.connect()
        start = time.perf_counter()
        await t.call("self.upgrade_firmware", url="http://127.0.0.1:1/x")
        texts = []
        while t.sim.conversation != "idle" and time.perf_counter() - start < 12:
            if t.sim.speech_text not in texts[-1:]:
                texts.append(t.sim.speech_text)
            await asyncio.sleep(0.01)
        took = time.perf_counter() - start
        got = texts[-1], t.sim.speech_text, t.replies(), round(took, 1)
        return got[:3] == ("Upgrade failed", "", []) and 6.8 < took < 7.6, got


class Config:
    """設定サーバー。``answers`` を順に返し、最後の答えは繰り返す。(状態の番号, 本文)"""

    def __init__(self, *answers, activate=(200,)):
        self.answers, self.activate = list(answers), list(activate)
        self.asked = []  # (時刻, 経路, 見出し, 本文)

    async def __aenter__(self):
        async def answer(reader, writer):
            head = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
            headers = {k.lower(): v for k, v in (line.split(": ", 1) for line in head[1:] if line)}
            body = await reader.readexactly(int(headers.get("content-length", 0)))
            path = head[0].split()[1]
            self.asked.append((time.perf_counter(), path, headers, body.decode()))
            if path.endswith("/activate"):
                status, reply = (self.activate.pop(0) if len(self.activate) > 1 else self.activate[0]), {}
            else:
                status, reply = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
            data = json.dumps(reply).encode()
            writer.write(b"HTTP/1.1 %d X\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % (status, len(data)) + data)
            await writer.drain()
            writer.close()

        self.server = await asyncio.start_server(answer, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_):
        self.server.close()


class Booted:
    """設定サーバーに接続先を聞く本体と、その接続先になる会話サーバー。"""

    def __init__(self, config):
        self.config = config

    async def __aenter__(self):
        self.links, self.heard = asyncio.Queue(), []

        async def server(ws):
            self.links.put_nowait(ws)
            async for message in ws:
                self.heard.append(message)

        self.server = await serve(server, "127.0.0.1", 0)
        self.url = f"ws://127.0.0.1:{self.server.sockets[0].getsockname()[1]}/talk"
        for _, reply in self.config.answers:
            if "url" in reply.get("websocket", {}):
                reply["websocket"]["url"] = self.url
        self.audio, self.sounds = [], []

        async def broadcast(message):
            if message["type"] == "audio":
                self.audio.append(message)
            elif message["type"] == "sound":
                self.sounds.append(message["name"])

        self.sim = SimLoop(broadcast, profile="m5stack")
        self.client = AgentClient(self.sim, config_url=f"http://127.0.0.1:{self.config.port}/ota/")
        self.tasks = [asyncio.create_task(self.client.run()), asyncio.create_task(self.sim.run())]
        return self

    async def __aexit__(self, *_):
        self.sim.stop()
        self.tasks[0].cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.server.close()

    async def wait(self, condition, seconds):
        end = time.perf_counter() + seconds
        while not condition() and time.perf_counter() < end:
            await asyncio.sleep(0.01)
        return condition()

    async def ready(self):
        assert await self.wait(lambda: self.sim.conversation == "idle", 5), self.sim.conversation

    async def press(self):
        self.client._last_press = -math.inf
        await self.client.press()


def websocket(**values):
    return 200, {"websocket": {"url": "", **values}}


@item(TALK, "起動時に本体の情報を設定サーバーへ送り、返った接続先と認証の文字列でつなぐ", "ota.cc SetupHttp, CheckVersion, board.cc GetSystemInfoJson")
async def ask_config():
    async with Config(websocket(token="abc")) as config, Booted(config) as device:
        first = device.sim.conversation
        await device.ready()
        await device.press()
        ws = await asyncio.wait_for(device.links.get(), 5)
        _, path, headers, body = config.asked[0]
        body = json.loads(body)
        got = (first, len(config.asked), path, headers["activation-version"], headers["device-id"] == body["mac_address"],
               headers["client-id"] == body["uuid"], headers["user-agent"].split("/")[0], headers["accept-language"],
               body["version"], body["board"]["type"], ws.request.path, ws.request.headers["Authorization"],
               ws.request.headers["Protocol-Version"])
        return got == ("activating", 1, "/ota/", "1", True, True, "m5stack-stack-chan", "en-US", 2,
                       "m5stack-stack-chan", "/talk", "Bearer abc", "1"), got


@item(TALK, "設定サーバーが版を 2 か 3 にすると、音の前後に見出しが付く", "websocket_protocol.cc SendAudio, OpenAudioChannel, protocol.h:19-33")
async def sound_versions():
    got = []
    for version, header in ((2, "!HHIII"), (3, "!BBH")):
        async with Config(websocket(version=version)) as config, Booted(config) as device:
            await device.ready()
            await device.press()
            ws = await asyncio.wait_for(device.links.get(), 5)
            await ws.send(json.dumps({"type": "hello", "transport": "websocket"}))
            await device.wait(lambda: any(isinstance(m, bytes) for m in device.heard), 5)
            sound = next(m for m in device.heard if isinstance(m, bytes))
            fields = struct.unpack_from(header, sound)
            await ws.send(json.dumps({"type": "tts", "state": "start"}))
            await asyncio.sleep(0.1)
            values = (version, 0, 0, 0, 4) if version == 2 else (0, 0, 4)
            await ws.send(struct.pack(header, *values) + b"opus")
            await device.wait(lambda: device.audio, 2)
            hello = json.loads(device.heard[0])["version"]
            got.append((hello, ws.request.headers["Protocol-Version"], fields[:-1],
                        fields[-1] == len(sound) - struct.calcsize(header),
                        [base64.b64decode(m["opus"]) for m in device.audio]))
    return got == [(2, "2", (2, 0, 0, 0), True, [b"opus"]), (3, "3", (0, 0), True, [b"opus"])], got


@item(TALK, "設定サーバーの失敗は10秒後、次は20秒後に聞き直す。その間は顔を押しても何も起きない", "application.cc CheckNewVersion, stackchan_display.cc:256-267, 509-510")
async def config_retry():
    async with Config((500, {}), (500, {}), websocket()) as config, Booted(config) as device:
        await device.wait(lambda: "10 seconds" in device.sim.speech_text, 5)
        await device.wait(lambda: len(config.asked) == 2, 15)
        await device.wait(lambda: "20 seconds" in device.sim.speech_text, 5)
        text = device.sim.speech_text
        await device.press()
        await asyncio.sleep(0.5)
        state = device.sim.conversation
        await device.wait(lambda: len(config.asked) == 3, 25)
        await device.ready()
        times = [entry[0] for entry in config.asked]
        waits = [round(b - a, 1) for a, b in zip(times, times[1:])]
        return "20 seconds" in text and len(waits) == 2 and 9.9 < waits[0] < 10.8 and 19.9 < waits[1] < 20.8 and \
            state == "activating" and not device.sim.idle_paused, (text, waits, state)


@item(TALK, "問いが返ると /activate に {} を送り、202 なら3秒後にやり直し、200 なら設定を聞き直す", "ota.cc Activate, GetActivationPayload, application.cc CheckNewVersion")
async def config_challenge():
    asks = 200, {"activation": {"challenge": "x"}}
    async with Config(asks, websocket(), activate=(202, 200)) as config, Booted(config) as device:
        await device.wait(lambda: len(config.asked) == 4, 10)
        await device.ready()
        got = [(path, body if path.endswith("activate") else "") for _, path, _, body in config.asked]
        wait = config.asked[2][0] - config.asked[1][0] if len(config.asked) > 2 else 0
        return got == [("/ota/", ""), ("/ota/activate", "{}"), ("/ota/activate", "{}"), ("/ota/", "")] and \
            2.9 < wait < 3.6, (got, round(wait, 1))


@item(TALK, "登録の番号が返ると会話を始めず、/activate にも送らない", "patches/xiaozhi-esp32.patch RequiresAppBinding")
async def config_binding():
    asks = 200, {"activation": {"code": "123456", "challenge": "x"}, "websocket": {"url": ""}}
    async with Config(asks) as config, Booted(config) as device:
        await device.ready()
        await device.press()
        await asyncio.sleep(0.5)
        got = {path for _, path, _, _ in config.asked}, device.links.qsize()
        return got == ({"/ota/"}, 0), got


@item(TALK, "接続先が返らないと、押したときに見つからないと出す", "application.cc InitializeProtocol, mqtt_protocol.cc:75-91")
async def config_without_server():
    async with Config((200, {})) as config, Booted(config) as device:
        await device.ready()
        before = device.sim.speech_text
        await device.press()
        await device.wait(lambda: device.sim.speech_text, 3)
        got = before, device.sim.speech_text, device.sim.conversation, len(config.asked)
        return got == ("", "Looking for available service", "idle", 1), got


@item(TALK, "読めない答えも失敗として聞き直す (組になっていないサロゲート)", "ota.cc CheckVersion, application.cc CheckNewVersion")
async def config_bad_text():
    bad = 200, {"websocket": {"url": ""}, "x": "\ud800"}
    async with Config(bad, websocket()) as config, Booted(config) as device:
        await device.wait(lambda: "10 seconds" in device.sim.speech_text, 5)
        text = device.sim.speech_text
        await device.wait(lambda: len(config.asked) == 2, 15)
        await device.ready()
        return "10 seconds" in text, text


@item(TALK, "websocket に url がないときの文は、websocket がないときと違う。接続先が決まると成功の音が鳴る", "application.cc:358-363, websocket_protocol.cc:166-174")
async def config_without_url():
    async with Config((200, {"websocket": {"token": "t"}})) as config, Booted(config) as device:
        await device.ready()
        await device.wait(lambda: device.sounds, 2)
        sounds = [*device.sounds]
        await device.press()
        await device.wait(lambda: device.sim.speech_text, 3)
        got = sounds, device.sim.speech_text
        return got == (["success"], "Unable to connect to service, please try again later"), got


@item(TALK, "設定サーバーが決めた音の形式の版は、再起動すると 1 に戻る", "websocket_protocol.h:27, websocket_protocol.cc:83-86")
async def config_version_restart():
    async with Config(websocket(version=3), websocket(version=0)) as config, Booted(config) as device:
        got = []
        for _ in range(2):
            await device.ready()
            await device.press()
            ws = await asyncio.wait_for(device.links.get(), 5)
            got.append(ws.request.headers["Protocol-Version"])
            device.sim.reset()
        return got == ["3", "1"], got


@item(TALK, "写真の送り先の番号 (ポート) がありえない値でも、失敗の文を返して会話を続ける", "patches/xiaozhi-esp32.patch EspVideo::Explain")
async def odd_port():
    async with Talk() as t:
        await t.connect()
        t.sim.vision_service = ("http://127.0.0.1:99999/x", "")
        await t.call("self.camera.take_photo", 1.0, question="?")
        got = [r.get("error", {}).get("message") for r in t.replies()], t.sim.conversation
        return got == (["Failed to connect to explain URL"], "listening"), got


async def main():
    rows = []
    for area, name, source, fn in ITEMS:
        try:
            ok, got = await fn()
        except Exception as ex:
            ok, got = False, f"{type(ex).__name__}: {ex}"
        rows.append(dict(area=area, name=name, source=source,
                         state="一致" if ok else "不一致", got=str(got)[:160]))
    return rows


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", type=Path, help="結果を保存するファイル")
    args = ap.parse_args()
    rows = run_precisely(main())
    for row in rows:
        print(f"{row['state']}: {row['name']} | {row['got']}")
    print(f"合計 {sum(row['state'] == '一致' for row in rows)}/{len(rows)}")
    if args.json:
        args.json.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
