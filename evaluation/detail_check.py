"""細かな動きの照合。公式コードとシミュレータを関数ごとに見比べて見つけた違いを確かめる。

本体側の部品を直接動かし、時間は進めたい分だけ計算で進める。期待する値は公式コードの
式から別に計算したもの、または公式コードを読んで決めたもの。
"""

import argparse
import asyncio
import json
import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from websockets.asyncio.server import serve

from stackchan_sim.web.m5stack_agent import AgentClient
from stackchan_sim.web.m5stack_remote import RemoteClient, encode
from stackchan_sim.web.simloop import SimLoop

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


def spring_at(t, start, goal, k, c):
    """静止から始めたばねの角度。刻みを細かくして積分する。"""
    x, v = start, 0.0
    for _ in range(round(t / 1e-4)):
        v += (-k * (x - goal) - c * v) * 1e-4
        x += v * 1e-4
    return x


SLOW = {"stiffness": 20, "damping": 9}


@item(REMOTE, "動いている途中で同じ目標を受けても、ばねを変えない", "animate_value.cpp move, servo.cpp")
async def same_goal():
    r = Remote()
    r.send(4, {"yawServo": {"angle": 600, "spring": SLOW}})
    r.run(0.3)
    r.send(4, {"yawServo": {"angle": 600, "speed": 1000}})
    r.run(0.4)
    want = spring_at(0.7, 0, 60, 20, 9)
    return abs(r.yaw - want) < 3, (round(r.yaw, 1), round(want, 1))


@item(REMOTE, "途中で目標が変わると、首が経過時間の分だけ先へ進む", "animate_value.cpp move → value, animate.cpp update")
async def jump():
    r = Remote()
    r.send(4, {"yawServo": {"angle": 600, "spring": SLOW}})
    r.run(0.3)
    before = r.yaw
    r.send(4, {"yawServo": {"angle": 601, "spring": SLOW}})
    r.run(0.1)
    want = spring_at(0.7, 0, 60, 20, 9)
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
    r.client._last_motion -= 3  # 3秒前の命令だったことにする
    r.run(0.3)
    r.send(4, b"{")
    r.send(4, {"yawServo": {"angle": 601, "spring": SLOW}})
    r.run(0.1)
    want = spring_at(0.7, 0, 60, 20, 9)
    return abs(r.yaw - want) < 4, (round(r.yaw, 1), round(want, 1))

# ------------------------------------------------------------------ 会話
class Talk:
    """会話サーバーと、つながった本体。"""

    async def __aenter__(self):
        self.audio, self.sent, self.links = [], [], asyncio.Queue()

        async def broadcast(message):
            if message["type"] in ("audio", "stop_audio", "sound"):
                self.audio.append(message.get("name") or message["type"])

        async def server(ws):
            self.links.put_nowait(ws)
            async for message in ws:
                if isinstance(message, str):
                    self.sent.append(json.loads(message))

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


@item(TALK, "self.reboot は返事を返さず、1秒後に切断し、その1秒後に再起動する", "mcp_server.cc self.reboot, application.cc:1192-1206")
async def reboot_tool():
    async with Talk() as t:
        await t.connect()
        t.sim.create_reminder(600, "x", False)
        start = time.monotonic()
        await t.call("self.reboot")
        await asyncio.wait_for(t.ws.wait_closed(), 5)
        closed = time.monotonic() - start
        while t.sim.reminders.active:
            await asyncio.sleep(0.01)
        restarted = time.monotonic() - start
        got = t.replies(), round(closed, 1), round(restarted, 1)
        return got[0] == [] and 0.9 < closed < 1.3 and 1.9 < restarted < 2.4, got


@item(TALK, "system の reboot は、すぐ切断して1秒後に再起動する", "application.cc:684-692, 1192-1206")
async def reboot_message():
    async with Talk() as t:
        await t.connect()
        t.sim.create_reminder(600, "x", False)
        start = time.monotonic()
        await t.ws.send('{"type":"system","command":"reboot"}')
        await asyncio.wait_for(t.ws.wait_closed(), 5)
        closed, kept = time.monotonic() - start, len(t.sim.reminders.active)
        while t.sim.reminders.active:
            await asyncio.sleep(0.01)
        restarted = time.monotonic() - start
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
        t.client._server_url = "ws://127.0.0.1:1"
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
        start = time.monotonic()
        await t.call("self.upgrade_firmware", url="http://127.0.0.1:1/x")
        texts = []
        while t.sim.conversation != "idle" and time.monotonic() - start < 12:
            if t.sim.speech_text not in texts[-1:]:
                texts.append(t.sim.speech_text)
            await asyncio.sleep(0.01)
        took = time.monotonic() - start
        got = texts[-1], t.sim.speech_text, t.replies(), round(took, 1)
        return got[:3] == ("Upgrade failed", "", []) and 6.8 < took < 7.6, got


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
    rows = asyncio.run(main())
    for row in rows:
        print(f"{row['state']}: {row['name']} | {row['got']}")
    print(f"合計 {sum(row['state'] == '一致' for row in rows)}/{len(rows)}")
    if args.json:
        args.json.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
