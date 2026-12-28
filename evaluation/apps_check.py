"""M5Stack 製品版 (m5stack/StackChan 0ba4c6b) の無線を使う2つのアプリとの照合。

ESPNOW.REMOTE と DANCE。電波の代わりに、ダッシュボードの WebSocket を使う。期待する値は公式コードから書いた。
"""

import base64
import json
import math
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from detail_check import Device
from ex_check import main

ESPNOW = "ESP-NOW の遠隔操作アプリ (製品版の無線アプリ)"
DANCE = "BLE のダンスアプリ (製品版の無線アプリ)"
ITEMS = []
UUID = "e2e5e5e{}-1234-5678-1234-56789abcdef0"
SERVICE, MOTION, AVATAR, CONFIG, RGB = map(UUID.format, range(5))
START = (0, 450)  # シミュレータが動き始めるときの首の角度
BATTERY = "00002a19-0000-1000-8000-00805f9b34fb"


def item(area, name, source):
    def add(fn):
        ITEMS.append((area, name, source, fn))
        return fn
    return add


def packet(target, yaw, pitch, speed=600, laser=0):
    return bytes([target]) + b"".join(v.to_bytes(2, "little", signed=True) for v in (yaw, pitch, speed)) + bytes([laser])


class Page:
    """ダッシュボードの1ページ。最後に届いた状態と、届いた顔をすべて覚える。"""

    def __init__(self, d):
        self.state, self.frames = {}, []
        self.ws = connect(d.dashboard_url.replace("http", "ws") + "/ws")
        threading.Thread(target=self.read, daemon=True).start()
        until(lambda: self.state and self.frames)

    def read(self):
        for text in self.ws:
            message = json.loads(text)
            if message["type"] == "state":
                self.state = message
            elif message["type"] == "telemetry":
                self.frames.append(message)

    @property
    def face(self):
        return self.frames[-1]["avatar"]

    def touch(self):
        for value in ([3, 0, 0], [0, 3, 0], [0, 0, 3], [0, 0, 0]):
            self.ws.send(json.dumps({"type": "touch", "intensity": value}))
            time.sleep(.1)


def until(ready, timeout=5.0):
    end = time.perf_counter() + timeout
    while not ready():
        if time.perf_counter() > end:
            raise TimeoutError
        time.sleep(.01)


@contextmanager
def app(name, speed=1, **options):
    with Device(speed=speed, profile="m5stack", product_app=name, **options) as d:
        page = Page(d)
        try:
            yield d, page
        finally:
            page.ws.close()


def air(d, channel=1):
    return connect(d.dashboard_url.replace("http", "ws") + f"/radio/espnow?channel={channel}")


def head(d):
    """公式の単位 (0.1度、左がプラス) の首の角度。"""
    s = d.status()
    return round(-s.pan_deg * 10), round(s.tilt_deg * 10)


def near(got, want, error=8):
    return all(abs(a - b) <= error for a, b in zip(got, want, strict=True))


def after(d, message, seconds=1.5, **options):
    """電波で送り、首が落ち着いたあとの角度。"""
    with air(d, **options) as ws:
        ws.send(message)
        time.sleep(seconds)
        return head(d)


class Central:
    """スマートフォンの代わりの BLE の相手。"""

    def __init__(self, d):
        self.ws = connect(d.dashboard_url.replace("http", "ws") + "/radio/ble")
        self.advertisement = json.loads(self.ws.recv(timeout=2))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.ws.close()

    def ask(self, **message):
        self.ws.send(json.dumps(message))
        return json.loads(self.ws.recv(timeout=2))

    def write(self, uuid, data):
        if not isinstance(data, (bytes, str)):
            data = json.dumps(data)
        data = data.encode() if isinstance(data, str) else data
        return self.ask(op="write", characteristic=uuid, value=base64.b64encode(data).decode())["status"]

    def read(self, uuid):
        answer = self.ask(op="read", characteristic=uuid)
        return base64.b64decode(answer["value"]) if answer["status"] == 0 else answer["status"]


def fragments(data, size, order=None, total_len=None):
    parts = [data[i:i + size] for i in range(0, len(data), size)]
    packets = [b"\xaa\x55\xc3\x01" + i.to_bytes(2, "big") + len(parts).to_bytes(2, "big")
               + (total_len or len(data)).to_bytes(2, "big") + p for i, p in enumerate(parts)]
    return [packets[i] for i in order] if order else packets


def leds(d):
    s = d.status().leds
    return s[0], s[-1]


# -- ESPNOW.REMOTE ---------------------------------------------------------------- #
APP = "app_espnow_ctrl.cpp "


@item(ESPNOW, "受信した8バイトの角度へ首を動かす", APP + "handle_received_data")
def moves():
    with app("espnow") as (d, _):
        got = after(d, packet(1, 300, 450))
        return near(got, (300, 450)), got


@item(ESPNOW, "負の角度と、256 以上の角度を小さい桁から読む", APP + "handle_received_data")
def signed():
    with app("espnow") as (d, _):
        got = after(d, packet(1, -700, 259))
        return near(got, (-700, 259)), got


@item(ESPNOW, "宛先 0 は、全員に宛てたものとして受ける", APP + "handle_received_data")
def broadcast():
    with app("espnow", espnow_id=7) as (d, _):
        got = after(d, packet(0, 300, 300))
        return near(got, (300, 300)), got


@item(ESPNOW, "ほかの番号に宛てたものは無視し、自分の番号のものは受ける", APP + "handle_received_data")
def other_id():
    with app("espnow", espnow_id=7) as (d, page):
        before = after(d, packet(1, 300, 300, laser=1), 1)
        laser = page.state["laser"]
        got = after(d, packet(7, 300, 300))
        return near(before, START) and not laser and near(got, (300, 300)), (before, laser, got)


@item(ESPNOW, "8バイトより短いものは無視し、その後も受ける", APP + "handle_received_data")
def short():
    with app("espnow") as (d, _):
        before = after(d, packet(1, 300, 300)[:7], 1)
        got = after(d, packet(1, 300, 300))
        return near(before, START) and near(got, (300, 300)), (before, got)


@item(ESPNOW, "8バイトより後ろは読まない", APP + "handle_received_data")
def long():
    with app("espnow") as (d, page):
        got = after(d, packet(1, 300, 300) + b"\x01\x02\x03")
        return near(got, (300, 300)) and page.state["laser"] is False, got


@item(ESPNOW, "ほかのチャンネルの電波は届かない", "espnow_radio.cpp Start (esp_wifi_set_channel)")
def channel():
    with app("espnow", espnow_channel=6) as (d, _):
        before = after(d, packet(1, 300, 300), 1, channel=1)
        got = after(d, packet(1, 300, 300), channel=6)
        return near(before, START) and near(got, (300, 300)), (before, got)


@item(ESPNOW, "動ける範囲を超える角度は、端で止める", "servo.cpp update_angle_anim_target")
def limits():
    with app("espnow") as (d, _):
        low = after(d, packet(1, -2000, -500), 2)
        high = after(d, packet(1, 2000, 2000), 2)
        return near(low, (-1280, 30), 12) and near(high, (1280, 870), 12), (low, high)


def part_way(speed):
    """命令から 0.35 秒後に、600 のうちどこまで進んだか。"""
    with app("espnow") as (d, _):
        return after(d, packet(1, 600, 450, speed), .35)[0]


@item(ESPNOW, "速さは 0〜1000 の値で変わり、外れた値は端の値として扱う", "servo.cpp map_speed_to_spring_options")
def speeds():
    def expected(speed, t=.35):  # 行き過ぎない、いちばん速いばね
        w = (10 + (speed / 1000) ** 2 * 640) ** .5
        return 600 * (1 - (1 + w * t) * math.exp(-w * t))
    pairs = [(part_way(v), expected(min(max(v, 0), 1000))) for v in (0, 300, 1000, 5000, -400)]
    return all(abs(got - want) < 45 for got, want in pairs), pairs


@item(ESPNOW, "8バイト目が 0 でなければレーザーを点け、0 なら消す", APP + "handle_received_data, hal_espnow.cpp setLaserEnabled")
def laser():
    with app("espnow") as (d, page), air(d) as ws:
        seen = [page.state["laser"]]
        for value in (2, 0):
            ws.send(packet(1, 0, 0, laser=value))
            time.sleep(.3)
            seen.append(page.state["laser"])
        return seen == [False, True, False], seen


@item(ESPNOW, "続けて届いても、今の角度から動き直さず勢いを保つ", APP + "onOpen (setAutoAngleSyncEnabled(false))")
def momentum():
    def reached(count):
        with app("espnow") as (d, _), air(d) as ws:
            for i in range(count):  # 目標を少しずつ変えて、毎回動き直させる
                ws.send(packet(1, 1000 + i, 0, 300))
                time.sleep(.5 / count)
            return head(d)[0]
    once, often = reached(1), reached(10)
    return often > once * .8, (once, often)


@item(ESPNOW, "受信側は何も送らない", APP + "onRunning")
def silent():
    with app("espnow") as (d, _), air(d) as ws:
        try:
            return False, ws.recv(timeout=1)
        except TimeoutError:
            return True, None


@item(ESPNOW, "送信側は 50 ミリ秒ごとに、宛先、今の角度、速さ 800、レーザー 0 を送る", APP + "handle_send_pose")
def sender():
    with app("espnow", espnow_role="sender", espnow_id=3) as (d, page):
        page.ws.send(json.dumps({"type": "set_mode", "mode": "manual"}))
        page.ws.send(json.dumps({"type": "set_target", "pan": -0.5236, "tilt": 0.5236}))
        time.sleep(1.5)
        with air(d) as ws:
            ws.recv(timeout=1)
            start, got = time.perf_counter(), []
            while time.perf_counter() - start < 2:
                got.append(ws.recv(timeout=1))
        last = got[-1]
        pose = [int.from_bytes(last[i:i + 2], "little", signed=True) for i in (1, 3, 5)]
        ok = 30 <= len(got) <= 41 and len(last) == 8 and last[0] == 3 and last[7] == 0
        return ok and near(pose[:2], (300, 300), 12) and pose[2] == 800, (len(got), last.hex(), pose)


@item(ESPNOW, "送信側は、届いた電波では動かない", APP + "onRunning")
def sender_deaf():
    with app("espnow", espnow_role="sender") as (d, _):
        got = after(d, packet(1, 300, 300), 1)
        return near(got, START), got


@item(ESPNOW, "2台を同じチャンネルに置くと、送信側の首を受信側がまねる", APP + "onRunning")
def pair():
    with app("espnow", espnow_role="sender") as (a, page), app("espnow") as (b, _):
        page.ws.send(json.dumps({"type": "set_mode", "mode": "manual"}))
        page.ws.send(json.dumps({"type": "set_target", "pan": -0.5236, "tilt": 0.5236}))
        with air(a) as source, air(b) as sink:
            end = time.perf_counter() + 2.5
            while time.perf_counter() < end:
                sink.send(source.recv(timeout=1))
        return near(head(b), (300, 300), 15), head(b)


@item(ESPNOW, "顔はまばたきと呼吸をし、なでても表情は変わらない", APP + "onOpen (BreathModifier, BlinkModifier)")
def alive():
    with app("espnow", speed=4) as (d, page):
        page.touch()
        time.sleep(3)
        eyes = [f["avatar"]["left_eye"] for f in page.frames]
        heights, weights = {e["y"] for e in eyes}, {e["weight"] for e in eyes}
        faces = {f["expression"] for f in page.frames}
        ok = len(heights) > 1 and len(weights) > 1 and faces == {0} and not any(page.face["decorations"].values())
        return ok, (heights, weights, faces, page.face["decorations"])


@item(ESPNOW, "目や口は、待っている間も横にずれない (会話の画面だけの動き)", APP + "onOpen")
def no_idle_face():
    with app("espnow", speed=20) as (_, page):
        time.sleep(4)
        xs = {(f["avatar"]["left_eye"]["x"], f["avatar"]["mouth"]["x"], f["avatar"]["mouth"]["rotation"]) for f in page.frames}
        return len(xs) == 1, xs


# -- DANCE ------------------------------------------------------------------------ #
BLE = "hal_ble.cpp "
GATT = "gatt_svr.c "


@item(DANCE, "名前、サービス、製造者のデータを知らせる", "bleprph.c bleprph_advertise")
def advertises():
    with app("dance") as (d, _), Central(d) as c:
        a = c.advertisement
        maker = base64.b64decode(a["manufacturer_data"])
        ok = a["name"] == "StackChan" and a["services"] == [SERVICE] and maker[:2] == b"\xe5\x02" and len(maker) == 8
        return ok, a


@item(DANCE, "顔の JSON で目と口を動かす", "app_dance.cpp onRunning, json_helper.cpp")
def face():
    with app("dance") as (d, page), Central(d) as c:
        status = c.write(AVATAR, {"leftEye": {"x": 10, "y": -20, "size": 30}, "mouth": {"weight": 70}})
        time.sleep(.3)
        eye, mouth = page.face["left_eye"], page.face["mouth"]
        got = eye["x"], eye["y"], eye["size"], mouth["weight"]
        return status == 0 and got == (10, -20, 30, 70), (status, got)


@item(DANCE, "首の JSON で首を動かす", "app_dance.cpp onRunning, json_helper.cpp")
def motion():
    with app("dance") as (d, _), Central(d) as c:
        c.write(MOTION, {"yawServo": {"angle": 300, "speed": 700}, "pitchServo": {"angle": 400}})
        time.sleep(1.5)
        return near(head(d), (300, 400)), head(d)


@item(DANCE, "首のばねの指定に従う", "json_helper.cpp update_servo, spring.cpp calc_position")
def spring():
    with app("dance") as (d, _), Central(d) as c:
        c.write(MOTION, {"yawServo": {"angle": 600, "spring": {"stiffness": 5, "damping": 10}}})
        time.sleep(.5)
        slow = head(d)[0]
        c.write(MOTION, {"yawServo": {"angle": 601}})
        time.sleep(1.5)
        # 310 after 0.5 s by the formulas of spring.cpp; the default spring is there by then.
        return 250 < slow < 370 and near(head(d), (601, 450)), (slow, head(d))


@item(DANCE, "色の JSON で、左右の LED を 0.3 秒かけて変える", "json_helper.cpp update_neon_light_from_json, neon_light.cpp")
def colors():
    with app("dance") as (d, _), Central(d) as c:
        c.write(RGB, {"leftRgbColor": "#FF0000", "rightRgbColor": "#0000FF"})
        time.sleep(.1)
        early = leds(d)
        time.sleep(.6)
        return 20 < early[0][0] < 230 and leds(d) == ([255, 0, 0], [0, 0, 255]), (early, leds(d))


@item(DANCE, "色が変わる長さを、左右別に指定できる", "neon_light.cpp setDuration")
def duration():
    with app("dance") as (d, _), Central(d) as c:
        c.write(RGB, {"leftRgbDuration": 2, "leftRgbColor": "#FF0000", "rightRgbColor": "#0000FF"})
        time.sleep(1)
        middle = leds(d)
        time.sleep(1.4)
        return 90 < middle[0][0] < 165 and middle[1] == [0, 0, 255] and leds(d)[0] == [255, 0, 0], (middle, leds(d))


@item(DANCE, "指定した長さは、次の色にも使う", "neon_light.cpp setDuration")
def duration_stays():
    with app("dance") as (d, _), Central(d) as c:
        c.write(RGB, {"leftRgbDuration": 1.5})
        c.write(RGB, {"leftRgbColor": "#FF0000"})
        time.sleep(.75)
        middle = leds(d)[0][0]
        return 85 < middle < 170, middle


@item(DANCE, "途中で長さだけを送ると、色はその場で止まる", "neon_light.cpp setDuration, color.hpp begin (teleport)")
def duration_stops():
    with app("dance") as (d, _), Central(d) as c:
        c.write(RGB, {"leftRgbDuration": 2, "leftRgbColor": "#FF0000"})
        time.sleep(1)
        c.write(RGB, {"leftRgbDuration": 0.5})
        time.sleep(.1)
        first = leds(d)[0]
        time.sleep(1.5)
        return first == leds(d)[0] and 90 < first[0] < 180, (first, leds(d)[0])


@item(DANCE, "長さ 0 なら、すぐに変わる", "easing.cpp init, next")
def duration_zero():
    with app("dance") as (d, _), Central(d) as c:
        c.write(RGB, {"leftRgbDuration": 0, "leftRgbColor": "#00FF00"})
        time.sleep(.12)
        return leds(d)[0] == [0, 255, 0], leds(d)[0]


@item(DANCE, "読めない色は消灯にし、文字列でない色は無視する", "color.cpp hex_to_rgb, json_helper.cpp is<std::string>")
def bad_colors():
    with app("dance") as (d, _), Central(d) as c:
        c.write(RGB, {"leftRgbColor": "#FF0000", "rightRgbColor": "#0000FF"})
        time.sleep(.5)
        c.write(RGB, {"leftRgbColor": "red", "rightRgbColor": 5})
        time.sleep(.5)
        return leds(d) == ([0, 0, 0], [0, 0, 255]), leds(d)


@item(DANCE, "読むと、最後に書いた値を返す。はじめは {}", GATT + "stackchan_svc_access, gatt_svr_init")
def reads():
    with app("dance") as (d, _), Central(d) as c:
        first = [c.read(u) for u in (MOTION, AVATAR, CONFIG, RGB)]
        c.write(RGB, "abc")
        return first == [b"{}"] * 4 and c.read(RGB) == b"abc" and c.read(MOTION) == b"{}", (first, c.read(RGB))


@item(DANCE, "電池の残りは、いつも 96", BLE + "_handle_ble_battery_read")
def battery():
    with app("dance") as (d, _), Central(d) as c:
        return c.read(BATTERY) == b"\x60", c.read(BATTERY)


@item(DANCE, "10バイトの見出しで分けた JSON をつなぐ", BLE + "BleFragmentAssembler")
def joined():
    data = json.dumps({"leftRgbColor": "#FF0000", "rightRgbColor": "#0000FF"}).encode()
    with app("dance") as (d, _), Central(d) as c:
        parts = fragments(data, 11)
        statuses = {c.write(RGB, p) for p in parts[:-1]}
        time.sleep(.5)
        before = leds(d)
        c.write(RGB, parts[-1])
        time.sleep(.5)
        ok = statuses == {0} and before == ([0, 0, 0], [0, 0, 0]) and c.read(RGB) == parts[-1]
        return ok and leds(d) == ([255, 0, 0], [0, 0, 255]), (statuses, before, leds(d))


@item(DANCE, "順番が違う断片は捨て、最初から送り直せば受ける", BLE + "BleFragmentAssembler::consume")
def out_of_order():
    data = b'{"leftRgbColor":' + b" " * 16 + b'"#FF0000"}'  # 16 バイトずつ。2つ目と3つ目が逆でも読める
    with app("dance") as (d, _), Central(d) as c:
        for p in fragments(data, 16, order=[0, 2, 1, 2]):
            c.write(RGB, p)
        time.sleep(.5)
        before = leds(d)[0]
        parts = fragments(data, 16)
        for p in [parts[0], parts[0], *parts[1:]]:
            c.write(RGB, p)
        time.sleep(.5)
        return before == [0, 0, 0] and leds(d)[0] == [255, 0, 0], (before, leds(d)[0])


@item(DANCE, "長さの合わない断片は捨てる", BLE + "BleFragmentAssembler::consume")
def wrong_length():
    data = b'{"leftRgbColor":"#FF0000"}'
    with app("dance") as (d, _), Central(d) as c:
        for total in (len(data) + 1, len(data) - 1, 2049):
            for p in fragments(data, 13, total_len=total):
                c.write(RGB, p)
        time.sleep(.5)
        before = leds(d)[0]
        for p in fragments(data, 13):
            c.write(RGB, p)
        time.sleep(.5)
        return before == [0, 0, 0] and leds(d)[0] == [255, 0, 0], (before, leds(d)[0])


@item(DANCE, "特性ごとに断片を別につなぐ", BLE + "_motion_assembler, _rgb_assembler")
def separate():
    a = fragments(b'{"leftRgbColor":"#FF0000"}', 13)
    b = fragments(b'{"yawServo":{"angle":300}}', 13)
    with app("dance") as (d, _), Central(d) as c:
        for uuid, p in ((RGB, a[0]), (MOTION, b[0]), (RGB, a[1]), (MOTION, b[1])):
            c.write(uuid, p)
        time.sleep(1.5)
        return leds(d)[0] == [255, 0, 0] and near(head(d), (300, 450)), (leds(d)[0], head(d))


@item(DANCE, "512 バイトを超える書き込みは断る", "sdkconfig.defaults (MTU 512), NimBLE ble_att.h BLE_ATT_ATTR_MAX_LEN")
def too_long():
    with app("dance") as (d, _), Central(d) as c:
        fits = c.write(RGB, b" " * 480 + b'{"leftRgbColor":"#FF0000"}')
        status = c.write(RGB, b" " * 513)
        time.sleep(.5)
        return fits == 0 and status == 0x0D and len(c.read(RGB)) == 506 and leds(d)[0] == [255, 0, 0], (fits, status)


@item(DANCE, "設定の特性に書いても何も起きない", "app_dance.cpp onOpen (onBleConfigData を使わない)")
def config():
    with app("dance") as (d, page), Central(d) as c:
        before = {k: v for k, v in page.state.items() if k != "t"}
        status = c.write(CONFIG, {"cmd": "setWifi", "data": {"ssid": "a", "password": "b"}})
        time.sleep(.5)
        return status == 0 and before == page.state and b"setWifi" in c.read(CONFIG), status


@item(DANCE, "ない特性は 0x0A、電池への書き込みは 0x03 で断る", GATT + "gatt_svr_svcs (flags), Bluetooth の ATT の規格")
def refused():
    with app("dance") as (d, _), Central(d) as c:
        got = c.read(UUID.format(9)), c.write(UUID.format(9), "{}"), c.write(BATTERY, b"1")
        return got == (0x0A, 0x0A, 0x03), got


@item(DANCE, "壊れた JSON は無視し、その後も受ける", "json_helper.cpp")
def broken():
    with app("dance") as (d, _), Central(d) as c:
        got = [c.write(RGB, x) for x in ("{", "[1]", "", b"\xff\xfe", "5")]
        c.write(RGB, {"leftRgbColor": "#FF0000"})
        time.sleep(.5)
        return got == [0] * 5 and leds(d)[0] == [255, 0, 0], (got, leds(d)[0])


@item(DANCE, "つなげる相手は1つだけで、切れるとまたつなげる", "bleprph.c bleprph_gap_event")
def one_central():
    with app("dance") as (d, _):
        with Central(d):
            try:
                Central(d)
                second = "つながった"
            except (ConnectionClosed, InvalidStatus):
                second = "断られた"
        time.sleep(.2)
        with Central(d) as c:
            return second == "断られた" and c.read(MOTION) == b"{}", second


@item(DANCE, "切れても、顔と色はそのまま残る", "bleprph.c bleprph_gap_event (切断では広告だけ)")
def stays():
    with app("dance") as (d, page):
        with Central(d) as c:
            c.write(RGB, {"leftRgbColor": "#FF0000"})
            c.write(AVATAR, {"mouth": {"weight": 70}})
            time.sleep(.5)
        time.sleep(.5)
        return leds(d)[0] == [255, 0, 0] and page.face["mouth"]["weight"] == 70, leds(d)[0]


@item(DANCE, "顔はまばたきも呼吸もせず、なでても表情は変わらない", "app_dance.cpp onOpen (Modifier なし)")
def still():
    with app("dance", speed=4) as (_, page):
        page.touch()
        time.sleep(3)
        faces = {json.dumps([f["avatar"], f["expression"]], sort_keys=True) for f in page.frames}
        return len(faces) == 1, len(faces)


if __name__ == "__main__":
    main(ITEMS)
