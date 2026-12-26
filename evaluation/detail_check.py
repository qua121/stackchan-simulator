"""細かな動きの照合。公式コードとシミュレータを関数ごとに見比べて見つけた違いを確かめる。

本体側の部品を直接動かし、時間は進めたい分だけ計算で進める。期待する値は公式コードの
式から別に計算したもの、または公式コードを読んで決めたもの。
"""

import argparse
import asyncio
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from stackchan_sim.web.m5stack_remote import RemoteClient, encode
from stackchan_sim.web.simloop import SimLoop

REMOTE = "遠隔操作 (M5Stack 製品版)"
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
