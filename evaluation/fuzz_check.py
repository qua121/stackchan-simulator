"""外からの入口に、でたらめな値と境目の値を送り、止まる所と記録に残る例外を探す。

    uv run python evaluation/fuzz_check.py [--seed N] [--count N] [--part 名前]

照合とは別の点検で、点数には入れない。同じ --seed なら同じ入力になる。外のサービスにはつながない。
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import copy
import json
import logging
import math
import random
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "evaluation")]

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from stackchan_sim.emulator import Emulator
from stackchan_sim.web import contract, m5stack_mcp, m5stack_radio
from stackchan_sim.web.m5stack_remote import DataType, RemoteClient, encode
from stackchan_sim.web.simloop import SimLoop

HUGE = float("inf")  # 送るときは 1e999
VALUES = [
    None, True, False, "", "a", "\ud800", "\0", "１２", "-1", "nan", "あ" * 300, "x" * 3000, "99999999999999999999",
    "http://127.0.0.1:99999/", "#GGGGGG", 0, -1, 1, 1.5, -0.0, 2**31, -(2**31), 2**63, 10**400, 1e308, -1e308, 5e-324,
    HUGE, -HUGE, math.nan, [], {}, [[]], [None], {"": None}, [1] * 2000,
]


def mutate(rng, value):
    """``value`` の写しの、どこか1〜2か所を変える。"""
    value = copy.deepcopy(value)
    for _ in range(rng.choice((1, 1, 2))):
        places = []

        def walk(node, places=places):
            items = node.items() if isinstance(node, dict) else enumerate(node)
            for key, child in list(items):
                places.append((node, key))
                if isinstance(child, (dict, list)):
                    walk(child)

        if not isinstance(value, (dict, list)) or not value or rng.random() < 0.03:
            return copy.deepcopy(rng.choice(VALUES))
        walk(value)
        node, key = rng.choice(places)
        if rng.random() < 0.15:
            del node[key]
        else:
            node[key] = copy.deepcopy(rng.choice(VALUES))
    return value


def text_of(rng, value):
    try:
        text = json.dumps(value)
    except ValueError:  # 大きすぎる整数
        text = "[" * 5000
    text = text.replace("Infinity", "1e999")
    if rng.random() < 0.01:
        text = json.dumps({"x": "y" * 70000})
    if rng.random() < 0.05:
        cut = rng.randrange(len(text) + 1)
        text = text[:cut] + rng.choice(("", "\0", "}", "[" * 3000, "\ufeff")) + text[cut:]
    return text


class Errors(logging.Handler):
    """記録に残ったエラー。"""

    def __init__(self):
        super().__init__(logging.ERROR)
        self.found = []

    def emit(self, record):
        error = record.exc_info and record.exc_info[1]
        self.found.append(f"{record.name}: {record.getMessage()[:80]} | {type(error).__name__}: {str(error)[:120]}")

    def take(self):
        found, self.found = self.found, []
        return found


ERRORS = Errors()
PROBLEMS = {}  # 問題 -> [回数, 最初の入力]


def report(part, problem, sent):
    entry = PROBLEMS.setdefault((part, problem), [0, ascii(sent)[:300]])
    entry[0] += 1


class Page:
    """開いたままのダッシュボード。配信が続いているかを見る。"""

    def __init__(self, robot):
        self.received = 0
        self.ws = connect(robot.dashboard_url.replace("http", "ws") + "/ws", max_size=None)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        with contextlib.suppress(WebSocketException):
            for _ in self.ws:
                self.received += 1


def finite(value):
    if isinstance(value, dict):
        return all(map(finite, value.values()))
    if isinstance(value, list):
        return all(map(finite, value))
    return not isinstance(value, float) or math.isfinite(value)


class Health:
    """本体が動き続けているかを確かめる。"""

    def __init__(self, part, robot):
        self.part, self.robot, self.page = part, robot, Page(robot)

    def check(self, sent):
        for error in ERRORS.take():
            report(self.part, error, sent)
        before = self.page.received
        end = time.perf_counter() + 5
        try:
            status = self._status()
            if not finite(status):
                report(self.part, "状態が数でなくなった", sent)
                return False
            while time.perf_counter() < end:
                if self._status()["t"] != status["t"] and self.page.received > before:
                    return True
                time.sleep(0.002)
            report(self.part, "時間か配信が止まった", sent)
        except (OSError, ValueError) as ex:
            report(self.part, f"状態を読めない {type(ex).__name__}", sent)
        return False

    def _status(self):
        with urllib.request.urlopen(self.robot.dashboard_url + "/api/status.json", timeout=5) as answer:
            return json.loads(answer.read())


def http(part, method, url, body=None, headers=None):
    """答えの本文。5xx と、答えないことを問題とする。"""
    request = urllib.request.Request(url, body, headers or {}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            return answer.read()
    except urllib.error.HTTPError as ex:
        if ex.code >= 500 and ex.code != 503:
            report(part, f"HTTP {ex.code}", (method, url, body))
    except (OSError, ValueError) as ex:
        if "timed out" in str(ex):
            report(part, "答えない", (method, url, body))
    except Exception as ex:  # 途中で切れた答えなど
        report(part, type(ex).__name__, (method, url, body))
    return b""


def quoted(rng, text):
    return urllib.parse.quote(text.encode(errors="surrogatepass")) if rng.random() < 0.9 else "%zz%"


def strings(rng):
    value = rng.choice(VALUES)
    try:
        return value if isinstance(value, str) else json.dumps(value)[:5000]
    except ValueError:
        return "9" * 401


PATHS = {
    contract.FIRMWARE_AI2: {
        "/speech": ("say", "expression", "voice"), "/chat": ("text", "voice"), "/face": ("expression",),
        "/setting": ("volume", "speaker", "led", "voicetext"), "/role_set": (), "/role_get": (), "/apikey_set": (
            "openai", "voicetext", "speech_to_text"), "/": (), "/apikey": (), "/role": ()},
    contract.FIRMWARE_EX: {
        "/speech": ("say", "expression", "voice"), "/chat": ("text", "voice"), "/face": ("expression",),
        "/role_set": (), "/role_get": (), "/memory_get": (), "/memory_clear": (), "/config": (), "/": ()},
}


def device_api(firmware):
    def run(rng, count):
        part = firmware
        with Emulator(firmware=firmware, speed=50) as robot:
            if firmware == contract.FIRMWARE_EX:
                time.sleep(1)
            health = Health(part, robot)
            config = {}
            with contextlib.suppress(ValueError):
                config = json.loads(http(part, "GET", robot.api_url + "/config") or b"{}")
            for _ in range(count):
                path = rng.choice(list(PATHS[firmware]))
                names = PATHS[firmware][path]
                query = "&".join(f"{n}={quoted(rng, strings(rng))}" for n in names if rng.random() < 0.7)
                method = rng.choice(("GET", "POST"))
                body = None
                if method == "POST":
                    if path == "/config" and config:
                        body = text_of(rng, mutate(rng, config)).encode(errors="surrogatepass")
                    else:
                        body = rng.choice((query, strings(rng))).encode(errors="surrogatepass")
                url = robot.api_url + path + (f"?{query}" if query and method == "GET" else "")
                http(part, method, url, body)
                if not health.check((method, url, body)):
                    return
    return run


MESSAGES = [
    {"type": contract.MSG_SET_MODE, "mode": "gaze"},
    {"type": contract.MSG_SET_TARGET, "pan": 0.1, "tilt": 0.2, "speed": 100},
    {"type": contract.MSG_SET_GAZE, "x": 0.1, "y": 0.2, "z": 0.3},
    {"type": contract.MSG_SET_SERVO, "servo": "SCS0009"}, {"type": contract.MSG_SET_PROFILE, "profile": "m5stack"},
    {"type": contract.MSG_SET_GAINS, "kp": 5.0, "kv": 0.1}, {"type": contract.MSG_RESET},
    {"type": contract.MSG_REC_START}, {"type": contract.MSG_REC_STOP}, {"type": contract.MSG_PLAY},
    {"type": contract.MSG_PAUSE}, {"type": contract.MSG_SEEK, "index": 1},
    {"type": contract.MSG_TOUCH, "intensity": [1, 0, 0]}, {"type": contract.MSG_SHAKE},
    {"type": contract.MSG_HOLD_HEAD, "pan": 0.1, "tilt": 0.1},
    {"type": contract.MSG_SET_BATTERY, "level": 50, "charging": True}, {"type": contract.MSG_DISMISS_REMINDER},
    {"type": contract.MSG_USER_UTTERANCE, "text": "あ"}, {"type": contract.MSG_PRESS, "area": "listen"},
    {"type": contract.MSG_MIC_PCM, "pcm": "AAAA"}, {"type": contract.MSG_MIC_AUDIO, "opus": "AAAA"},
    {"type": contract.MSG_SNAPSHOT, "id": 1, "jpeg": "AAAA"}, {"type": contract.MSG_RECORDED},
]


def dashboard(rng, count):
    part = "dashboard"
    with Emulator(speed=20) as robot:
        health = Health(part, robot)
        url = robot.dashboard_url.replace("http", "ws") + "/ws"
        for i in range(count):
            sent = MESSAGES[i % len(MESSAGES)] if i % 5 == 0 else mutate(rng, rng.choice(MESSAGES))
            text = text_of(rng, sent)
            with contextlib.suppress(WebSocketException), connect(url, max_size=None) as ws:
                ws.send(text)
                time.sleep(0.005)
            if not health.check(text):
                return


def mcp(rng, count):
    part = "mcp"
    # 画面の写しはページの答えを待ち、更新と再起動は長くかかる。
    skipped = ("self.screen.snapshot", "self.upgrade_firmware", "self.reboot")
    calls = []
    for name, (_, _, properties) in m5stack_mcp._TOOLS.items():
        kinds = {"integer": 1, "boolean": True, "string": "http://127.0.0.1:1/"}
        if name not in skipped:
            calls.append({"name": name, "arguments": {k: kinds[v["type"]] for k, v in properties.items()}})
    with Emulator(profile="m5stack", speed=20) as robot:
        health = Health(part, robot)
        for _ in range(count):
            method, params = rng.choice((
                ("tools/call", rng.choice(calls)), ("tools/call", rng.choice(calls)), ("tools/list", {"cursor": ""}),
                ("initialize", {"capabilities": {"vision": {"url": "http://127.0.0.1:1/", "token": "x"}}})))
            sent = mutate(rng, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            if isinstance(sent, dict) and isinstance(sent.get("params"), dict) and \
                    sent["params"].get("name") in skipped:
                continue
            body = text_of(rng, sent).encode(errors="surrogatepass")
            http(part, "POST", robot.dashboard_url + m5stack_mcp.PATH, body,
                 {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
            if not health.check(body):
                return


SERVO = {"angle": 100, "speed": 200, "rotate": 10, "spring": {"stiffness": 100.0, "damping": 10.0}}
FEATURE = {"x": 1, "y": 2, "rotation": 3, "weight": 50, "size": 4}
MOVE = {"yawServo": SERVO, "pitchServo": SERVO}
FACE = {"leftEye": FEATURE, "rightEye": FEATURE, "mouth": FEATURE}
LIGHT = {"leftRgbColor": "#102030", "rightRgbColor": "#102030", "leftRgbDuration": 0.3, "rightRgbDuration": 1}


def fix_rotate(rng, value):
    """「回し続ける」命令は、ほかの値を隠すので、ときどきだけ残す。"""
    value = copy.deepcopy(value)
    if "yawServo" in value and rng.random() < 0.8:
        value["yawServo"].pop("rotate")
    return value


def ble(app):
    def run(rng, count):
        part = f"ble-{app}"
        names = [m5stack_radio.MOTION, m5stack_radio.AVATAR, m5stack_radio.RGB, m5stack_radio.CONFIG]
        contents = dict(zip(names, (MOVE, FACE, LIGHT, {"cmd": "setWifi", "data": {
            "ssid": "a", "password": "b", "frequency": 2412}})))
        with Emulator(profile="m5stack", product_app=app, speed=20) as robot:
            health = Health(part, robot)
            url = robot.dashboard_url.replace("http", "ws") + contract.BLE_PATH
            for _ in range(count):
                name = rng.choice(names)
                data = text_of(rng, mutate(rng, fix_rotate(rng, contents[name]))).encode(errors="surrogatepass")
                data = data[:65535]  # 長さは2バイトで送る
                parts = m5stack_radio.Fragments.split(data, 400) if rng.random() < 0.9 else [rng.randbytes(20)]
                with contextlib.suppress(WebSocketException), connect(url, max_size=None) as ws:
                    for chunk in parts:
                        request = {"op": "write", "characteristic": name, "value": base64.b64encode(chunk).decode()}
                        if rng.random() < 0.05:
                            request = mutate(rng, request)
                        ws.send(text_of(rng, request))
                        ws.recv(timeout=5)
                if not health.check((name, data)):
                    return
    return run


def espnow(rng, count):
    part = "espnow"
    with Emulator(profile="m5stack", product_app=contract.APP_ESPNOW, speed=20) as robot:
        health = Health(part, robot)
        with connect(robot.dashboard_url.replace("http", "ws") + contract.ESPNOW_PATH) as ws:
            for _ in range(count):
                data = bytes([rng.choice((0, 1, 255))]) + rng.randbytes(rng.choice((0, 5, 6, 7, 8, 9, 10, 20, 250, 300)))
                ws.send(data)
                time.sleep(0.005)
                if not health.check(data):
                    return


def remote(rng, count):
    """遠隔操作の本体に、届いた命令として直接渡す。"""
    async def main():
        async def broadcast(message):
            json.dumps(message, allow_nan=False).encode()

        sim = SimLoop(broadcast, profile="m5stack")
        client = RemoteClient(sim, "http://127.0.0.1:1")
        running = asyncio.create_task(sim.run())
        contents = {DataType.CONTROL_AVATAR: FACE, DataType.CONTROL_MOTION: MOVE,
                    DataType.TEXT_MESSAGE: {"name": "a", "content": "b"},
                    DataType.DANCE: [{**FACE, **MOVE, **LIGHT, "durationMs": 100}] * 2}
        kinds = [*contents] * 4 + [kind for kind in DataType if kind not in contents]
        for _ in range(count):
            kind = rng.choice(kinds)
            if kind in contents:
                payload = text_of(rng, mutate(rng, fix_rotate(rng, contents[kind]) if kind == DataType.CONTROL_MOTION
                                                  else contents[kind])).encode(errors="surrogatepass")
            else:
                payload = rng.randbytes(rng.choice((0, 1, 6, 20)))
            message = encode(kind, payload)
            if rng.random() < 0.05:
                message = message[:rng.randrange(1, len(message) + 1)]
            try:
                client.handle(message)
            except Exception as ex:
                report("remote", f"{type(ex).__name__}: {str(ex)[:120]}", message)
            t = sim.t
            await asyncio.sleep(0.03)
            for error in ERRORS.take():
                report("remote", error, message)
            if running.done() or sim.t == t:
                report("remote", f"時間が止まった {running.exception() if running.done() else ''!r}", message)
                return
        running.cancel()
    asyncio.run(main())


def talk(rng, count):
    """会話サーバーから本体へ。"""
    from detail_check import Talk

    templates = [
        {"type": "tts", "state": "start"}, {"type": "tts", "state": "stop"},
        {"type": "tts", "state": "sentence_start", "text": "あ"}, {"type": "llm", "emotion": "happy"},
        {"type": "stt", "text": "a"}, {"type": "alert", "status": "a", "message": "b", "emotion": "sad"},
        {"type": "mcp", "payload": {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "self.robot.set_head_angles", "arguments": {"yaw": 1, "pitch": 2, "speed": 300}}}},
        {"type": "hello", "transport": "websocket", "session_id": "s", "audio_params": {
            "sample_rate": 24000, "frame_duration": 60}},
    ]

    async def main():
        async with Talk() as t:
            await t.connect()
            for _ in range(count):
                text = text_of(rng, mutate(rng, rng.choice(templates)))
                await t.ws.send(text if rng.random() < 0.97 else rng.randbytes(30))
                before = t.sim.t
                await asyncio.sleep(0.04)
                for error in ERRORS.take():
                    report("talk", error, text)
                if t.tasks[1].done() or t.sim.t == before:
                    report("talk", "時間が止まった", text)
                    return
                if t.sim.conversation not in ("listening", "speaking"):
                    report("talk", f"会話が終わった ({t.sim.conversation})", text)
                    return
    asyncio.run(main())


PARTS = {
    "ai2": device_api(contract.FIRMWARE_AI2), "ex": device_api(contract.FIRMWARE_EX), "dashboard": dashboard,
    "mcp": mcp, "dance": ble(contract.APP_DANCE), "setup": ble(contract.APP_SETUP), "espnow": espnow,
    "remote": remote, "talk": talk,
}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--count", type=int, default=400, help="入口ごとの入力の数")
    ap.add_argument("--part", choices=PARTS, action="append", help="調べる入口 (繰り返せる。既定はすべて)")
    args = ap.parse_args()
    logging.getLogger().addHandler(ERRORS)
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).addHandler(ERRORS)
    for name in args.part or PARTS:
        known = len(PROBLEMS)
        start = time.perf_counter()
        PARTS[name](random.Random(f"{args.seed}-{name}"), args.count)
        print(f"{name}: {time.perf_counter() - start:.0f} 秒、問題 {len(PROBLEMS) - known} 種類", flush=True)
    for (part, problem), (times, sent) in PROBLEMS.items():
        print(f"問題 [{part}] {problem} ({times} 回)\n    {sent}")
    print(f"見つけた問題: {len(PROBLEMS)} 種類")
    return bool(PROBLEMS)


if __name__ == "__main__":
    sys.exit(main())
