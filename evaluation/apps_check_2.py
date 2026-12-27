"""M5Stack 製品版 (m5stack/StackChan 0ba4c6b) の無線の2つのアプリとの照合、その2 (判定用)。

apps_check.py を作った人とは別の担当が、公式コードだけから期待する値を決めた。
"""

import json
import time

from apps_check import (
    AVATAR, CONFIG, DANCE, ESPNOW, MOTION, RGB, START,
    Central, air, app, fragments, head, leds, main, near, packet,
)

ITEMS = []
WHITE, BLACK = [255, 255, 255], [0, 0, 0]


def item(area, name, source):
    def add(fn):
        ITEMS.append((area, name, source, fn))
        return fn
    return add


def at(got, want):
    """首の角度の許容は 1.2 度。"""
    return near(got, want, error=12)


def same(got, want, error=4):
    return all(abs(a - b) <= error for a, b in zip(got, want, strict=True))


def move(ws, *args, wait=1.3, **options):
    ws.send(packet(*args, **options))
    time.sleep(wait)


def peak(d, seconds):
    """この間の、左右の角度の最大。"""
    end, most = time.perf_counter() + seconds, -9999
    while time.perf_counter() < end:
        most = max(most, head(d)[0])
        time.sleep(.01)
    return most


def listen(ws, seconds):
    """この間に届いた電波。"""
    end, got = time.perf_counter() + seconds, []
    while (left := end - time.perf_counter()) > 0:
        try:
            got.append(ws.recv(timeout=left))
        except TimeoutError:
            break
    return got


def words(data):
    """電波の中の、左右、上下、速さ。"""
    return tuple(int.from_bytes(data[i:i + 2], "little", signed=True) for i in (1, 3, 5))


def yaw(angle, **options):
    return {"yawServo": {"angle": angle, **options}}


# -- ESPNOW.REMOTE ---------------------------------------------------------------- #
@item(ESPNOW, "8バイトより長い電波は、先頭の8バイトだけ使う", "app_espnow_ctrl.cpp handle_received_data (size() >= 8)")
def longer():
    with app("espnow") as (d, page), air(d) as ws:
        ws.send(packet(1, 400, 600, laser=1) + b"\x00" * 24)
        time.sleep(1.3)
        got = head(d), page.state["laser"]
        return at(got[0], (400, 600)) and got[1] is True, got


@item(ESPNOW, "空や7バイトの電波は捨て、次の正しい電波は受ける",
      "app_espnow_ctrl.cpp handle_received_data / hal_espnow.cpp _handle_espnow_received (ESP_PARAM_CHECK(size))")
def shorter():
    with app("espnow") as (d, page), air(d) as ws:
        for data in (b"", b"\x00", packet(0, 700, 800, laser=1)[:7]):
            ws.send(data)
            time.sleep(.15)
        time.sleep(1)
        before = head(d), page.state["laser"]
        move(ws, 0, -300, 700)
        after = head(d)
        return at(before[0], START) and before[1] is False and at(after, (-300, 700)), (before, after)


@item(ESPNOW, "レーザーは 1 以外の値でも点き、短い電波やほかの宛先の電波では消えない",
      "app_espnow_ctrl.cpp handle_received_data (_received_data[7] != 0)")
def laser():
    with app("espnow", espnow_id=3) as (d, page), air(d) as ws:
        got = []
        for data in (packet(3, 0, 450, laser=0x80), packet(3, 0, 450)[:7], packet(4, 0, 450), packet(0, 0, 450)):
            ws.send(data)
            time.sleep(.4)
            got.append(page.state["laser"])
        return got == [True, True, True, False], got


@item(ESPNOW, "宛先 255 は全員の意味ではなく、番号 254 の本体は 254 と 0 だけを受ける",
      "app_espnow_ctrl.cpp handle_received_data (target_id)")
def last_id():
    with app("espnow", espnow_id=254) as (d, _), air(d) as ws:
        move(ws, 255, 500, 700)
        move(ws, 1, 500, 700)
        ignored = head(d)
        move(ws, 254, 500, 700)
        own = head(d)
        move(ws, 0, -500, 300)
        everyone = head(d)
        return at(ignored, START) and at(own, (500, 700)) and at(everyone, (-500, 300)), (ignored, own, everyone)


@item(ESPNOW, "番号は、受ける役が 1〜254、送る役が 0〜254 から選ぶ", "app_espnow_ctrl.cpp start_advanced_page")
def ids():
    got = []
    for role, number in (("receiver", 0), ("receiver", 254), ("receiver", 255), ("sender", 0), ("sender", 254), ("sender", 255)):
        try:
            with app("espnow", espnow_role=role, espnow_id=number):
                got.append(True)
        except ValueError:
            got.append(False)
    return got == [False, True, False, True, True, False], got


@item(ESPNOW, "16ビットの端の角度は、符号を保って動ける範囲の端に止まる",
      "app_espnow_ctrl.cpp handle_received_data (int16_t) / servo.cpp update_angle_anim_target / hal_servo.cpp servo_init")
def limits():
    with app("espnow") as (d, _), air(d) as ws:
        move(ws, 1, 32767, 32767, wait=1.8)
        high = head(d)
        move(ws, 1, -32768, -1, wait=2)
        low = head(d)
        return at(high, (1280, 870)) and at(low, (-1280, 30)), (high, low)


@item(ESPNOW, "角度は小さい桁のバイトが先で、上の桁だけの値も下の桁が埋まった値も読める",
      "app_espnow_ctrl.cpp handle_received_data (_received_data[1] | (_received_data[2] << 8))")
def byte_order():
    with app("espnow") as (d, _), air(d) as ws:
        ws.send(bytes([1, 0x00, 0xFF, 0xFF, 0x01, 0x58, 0x02, 0]))
        time.sleep(1.3)
        first = head(d)
        ws.send(bytes([1, 0xFF, 0x00, 0x00, 0x01, 0x58, 0x02, 0]))
        time.sleep(1.3)
        second = head(d)
        return at(first, (-256, 511)) and at(second, (255, 256)), (first, second)


@item(ESPNOW, "速さが負の値なら 0 と同じで、止まらずにゆっくり届く", "servo.cpp map_speed_to_spring_options (clamp, k_min = 10)")
def negative_speed():
    got = []
    for speed in (0, -20000):
        with app("espnow") as (d, _), air(d) as ws:
            move(ws, 1, 1000, 450, speed, wait=.4)
            early = head(d)[0]
            time.sleep(3.2)
            got.append((early, head(d)[0]))
    # 0.4秒では約36%。速さ 600 なら 98%
    return all(120 < early < 620 and abs(last - 1000) <= 12 for early, last in got), got


@item(ESPNOW, "動く途中に同じ角度を速い値で送っても、速くならない",
      "animate_value.cpp AnimateValue::move (同じ値なら何もしない) / app_espnow_ctrl.cpp onOpen (setAutoAngleSyncEnabled(false))")
def same_target():
    with app("espnow") as (d, _), air(d) as ws:
        move(ws, 1, 1000, 450, 0, wait=.3)
        move(ws, 1, 1000, 450, 1000, wait=.3)
        middle = head(d)[0]
        time.sleep(3)
        last = head(d)[0]
        return 330 < middle < 780 and abs(last - 1000) <= 12, (middle, last)


@item(ESPNOW, "動く途中に戻る角度を送ると、実際の経過時間の分だけ先へ進んでから戻る",
      "animate_value.cpp AnimateValue::value (update で時間を足す) / move、animate.cpp Animate::update")
def reversal():
    with app("espnow") as (d, _), air(d) as ws:
        move(ws, 1, 1200, 450, 0, wait=.5)
        before = head(d)[0]
        ws.send(packet(1, 0, 450, 0))
        most = peak(d, 1)
        time.sleep(2.8)
        last = head(d)[0]
        # 計算では約560から約930まで。時間を足さなければ約650で折り返す
        return most > before * 1.35 and most < 1200 and abs(last) <= 15, (before, most, last)


@item(ESPNOW, "ゆっくり動く途中でも、違う角度なら新しい速さで動く", "servo.cpp moveWithSpringParams / spring.cpp Spring::retarget")
def new_target():
    with app("espnow") as (d, _), air(d) as ws:
        move(ws, 1, 1000, 800, 0, wait=.5)
        move(ws, 1, -900, 200, 1000, wait=1)
        got = head(d)
        return at(got, (-900, 200)), got


def stick(x, y):
    """公式の送信機の、スティックの値から角度への換算 (C の整数の計算)。"""
    x = 2180 if 1880 < x < 2480 else x
    y = 1960 if 1660 < y < 2260 else y
    return int((x - 630) * -2560 / 3100) + 1280, int((y - 310) * 900 / 3150)


@item(ESPNOW, "公式の送信機と同じ間隔と条件で送った電波に付いていき、最後のボタンだけの電波でレーザーが点く",
      "remote/code/main/joystick/joystick_handle.c handle_running_screen / ui_running_screen.h map")
def joystick():
    with app("espnow") as (d, page), air(d) as ws:
        last, sent = (0, 0), None
        for i in range(31):
            now = stick(2180 - 26 * i, 1960 + 28 * i)
            if abs(now[0] - last[0]) >= 5 or abs(now[1] - last[1]) >= 5:
                last, sent = now, packet(0, *now, 600)
                ws.send(sent)
            time.sleep(.03)
        time.sleep(1.2)
        before = head(d), page.state["laser"]
        ws.send(sent[:7] + b"\x01")
        time.sleep(.6)
        after = head(d), page.state["laser"]
        return (at(before[0], last) and at(after[0], last) and (before[1], after[1]) == (False, True)), (last, before, after)


@item(ESPNOW, "受ける役の本体は、動いている間も何も送らない", "app_espnow_ctrl.cpp onRunning (_is_receiver)")
def silent():
    with app("espnow") as (d, _), air(d) as ws:
        ws.send(packet(1, 600, 600))
        got = listen(ws, 1.2)
        now = head(d)
        return got == [] and at(now, (600, 600)), (got[:3], now)


@item(ESPNOW, "送る役の電波は8バイトで、宛先、角度、速さ 800、レーザー 0 の順", "app_espnow_ctrl.cpp handle_send_pose")
def sender_bytes():
    with app("espnow", espnow_role="sender", espnow_id=200) as (d, _), air(d) as ws:
        got = listen(ws, .6)
        ok = got and all(isinstance(g, bytes) and len(g) == 8 and g[0] == 200 and g[5:] == b"\x20\x03\x00"
                         and at(words(g)[:2], START) for g in got)
        return bool(ok), [g.hex() if isinstance(g, bytes) else g for g in got[:3]]


@item(ESPNOW, "送る役は、首が動かなくても約50ミリ秒ごとに送り続ける", "app_espnow_ctrl.cpp handle_send_pose (last_send_tick)")
def sender_interval():
    with app("espnow", espnow_role="sender") as (d, _), air(d) as ws:
        ws.recv(timeout=2)
        count = len(listen(ws, 3))
        return 42 <= count <= 64, count


@item(ESPNOW, "送る役は、右を向いた角度を負の16ビットの値で送る", "app_espnow_ctrl.cpp handle_send_pose (yaw_angle >> 8)")
def sender_negative():
    with app("espnow", espnow_role="sender") as (d, page), air(d) as ws:
        # 実機では手で動かす。ここではダッシュボードから動かす
        page.ws.send(json.dumps({"type": "set_target", "pan": .5, "tilt": 1.0}))
        got = listen(ws, 2.5)
        last, now = words(got[-1]), head(d)
        return now[0] < -200 and at(last[:2], now) and last[2] == 800, (last, now)


@item(ESPNOW, "送る役は、自分あての電波が届いても首もレーザーも動かさない", "app_espnow_ctrl.cpp onRunning (_is_receiver)")
def sender_deaf():
    with app("espnow", espnow_role="sender") as (d, page), air(d) as ws:
        move(ws, 0, 800, 800, laser=1, wait=.3)
        move(ws, 1, 800, 800, laser=1)
        got = head(d), page.state["laser"]
        return at(got[0], START) and got[1] is False, got


@item(ESPNOW, "送る役は番号 0 なら全員あてにして、選んだチャンネルだけに送る",
      "app_espnow_ctrl.cpp start_advanced_page / handle_send_pose、espnow_radio.cpp EspNowRadio::Start")
def sender_channel():
    with app("espnow", espnow_role="sender", espnow_id=0, espnow_channel=13) as (d, _):
        with air(d, channel=13) as ws, air(d, channel=12) as other:
            here, there = listen(ws, .6), listen(other, .6)
            return len(here) > 4 and here[0][0] == 0 and there == [], (len(here), here[:1], len(there))


@item(ESPNOW, "顔は呼吸のように、目と口が一緒に上下へ動く (幅は約 16)", "app_espnow_ctrl.cpp onOpen / breath.h BreathModifier")
def breath():
    with app("espnow") as (_, page):
        time.sleep(7.3)
        faces = [f["avatar"] for f in list(page.frames)]
        ys = [tuple(a[k]["y"] for k in ("left_eye", "right_eye", "mouth")) for a in faces]
        xs = {a[k]["x"] for a in faces for k in ("left_eye", "right_eye", "mouth")}
        most, least = max(y[0] for y in ys), min(y[0] for y in ys)
        together = all(max(y) - min(y) < 1 for y in ys)
        return together and xs == {0} and 13 <= most <= 16 and -16 <= least <= -13, (together, xs, least, most)


@item(ESPNOW, "まばたきは約5.2秒後に、両目の開き 25 で約0.2秒", "app_espnow_ctrl.cpp onOpen / blink.h BlinkModifier")
def blink():
    with app("espnow") as (_, page):
        time.sleep(7)
        frames = list(page.frames)
        shut = [f["t"] for f in frames if f["avatar"]["left_eye"]["weight"] == f["avatar"]["right_eye"]["weight"] == 25]
        others = {f["avatar"][k]["weight"] for f in frames for k in ("left_eye", "right_eye")}
        mouth = {f["avatar"]["mouth"]["weight"] for f in frames}
        length = shut[-1] - shut[0] if shut else 0
        last = frames[-1]["avatar"]["left_eye"]["weight"]
        return .08 < length < .4 and others == {25, 100} and mouth == {0} and last == 100, (length, others, mouth, last)


# -- DANCE: 首 -------------------------------------------------------------------- #
@item(DANCE, "角度が小数、文字、32ビットに入らない整数なら、その首だけ動かず、もう片方は動く",
      "json_helper.cpp motion::update_servo (is<int>()) / ArduinoJson 7.4.2")
def angle_types():
    with app("dance") as (d, _), Central(d) as c:
        got = []
        for bad, good in (("500.0", 700), ('"500"', 300), ("3000000000", 600), ("null", 350)):
            c.write(MOTION, '{"yawServo":{"angle":%s,"speed":1000},"pitchServo":{"angle":%d,"speed":1000}}' % (bad, good))
            time.sleep(1)
            got.append((head(d), (0, good)))
        return all(at(*pair) for pair in got), got


@item(DANCE, "速さが整数でなければ、速さ 0 ではなく、いつものばねで動く", "json_helper.cpp motion::update_servo / servo.cpp move")
def speed_types():
    with app("dance") as (d, _), Central(d) as c:
        c.write(MOTION, {"yawServo": {"angle": 900, "speed": 0.5}, "pitchServo": {"angle": 800, "speed": "0"}})
        time.sleep(.65)
        early = head(d)  # いつものばねなら 99%、速さ 0 なら約60%
        time.sleep(1)
        last = head(d)
        return early[0] > 760 and early[1] > 730 and at(last, (900, 800)), (early, last)


@item(DANCE, "速さとばねの両方があれば速さを使い、角度は動ける範囲の端に止める",
      "json_helper.cpp motion::update_servo / servo.cpp update_angle_anim_target")
def speed_first():
    with app("dance") as (d, _), Central(d) as c:
        slow = {"stiffness": 1, "damping": 2}
        c.write(MOTION, {"yawServo": {"angle": -99999, "speed": 1000, "spring": slow},
                         "pitchServo": {"angle": -5, "speed": 1000, "spring": slow}})
        time.sleep(1.1)
        got = head(d)
        return at(got, (-1280, 30)), got


@item(DANCE, "ばねの硬さが文字なら 170 を使い、小さい減衰はそのまま使うので行き過ぎる", "json_helper.cpp motion::update_servo (spring)")
def bouncy():
    with app("dance") as (d, _), Central(d) as c:
        c.write(MOTION, yaw(300, spring={"stiffness": "1", "damping": 3}))
        most = peak(d, 1)
        time.sleep(4)
        last = head(d)[0]
        return 370 < most < 600 and abs(last - 300) <= 12, (most, last)


@item(DANCE, "上下の首に rotate があれば angle も無視し、整数でない rotate なら angle を使う",
      "json_helper.cpp motion::update_servo / hal_servo.cpp ScsServo::rotate (enablePwmMode)")
def pitch_rotate():
    with app("dance") as (d, _), Central(d) as c:
        c.write(MOTION, {"yawServo": {"angle": 400}, "pitchServo": {"rotate": 0, "angle": 800}})
        time.sleep(1.2)
        first = head(d)
        c.write(MOTION, {"pitchServo": {"rotate": "0", "angle": 800}})
        time.sleep(1.2)
        second = head(d)
        return at(first, (400, 450)) and at(second, (400, 800)), (first, second)


SLOW = {"stiffness": 1, "damping": 2}


@item(DANCE, "2秒以内に同じ角度を速い値で送っても、遅いまま", "app_dance.cpp check_auto_angle_sync_mode / animate_value.cpp move")
def soon():
    with app("dance") as (d, _), Central(d) as c:
        c.write(MOTION, yaw(1000, spring=SLOW))
        time.sleep(1)
        c.write(MOTION, yaw(1000, speed=1000))
        time.sleep(.5)
        got = head(d)[0]  # 1.5秒で約44%
        return 250 < got < 680, got


@item(DANCE, "2秒を過ぎてから同じ角度を速い値で送ると、今の角度から速く動き直す",
      "app_dance.cpp check_auto_angle_sync_mode (2000) / servo.cpp update_angle_anim_target (teleport)")
def later():
    with app("dance") as (d, _), Central(d) as c:
        c.write(MOTION, yaw(1000, spring=SLOW))
        time.sleep(2.5)
        before = head(d)[0]
        c.write(MOTION, yaw(1000, speed=1000))
        time.sleep(.6)
        after = head(d)[0]
        return 520 < before < 880 and abs(after - 1000) <= 15, (before, after)


@item(DANCE, "途中で切れた JSON、コメント、深すぎる入れ子、配列は、読めた所も使わずに捨てる",
      "json_helper.cpp motion::update_from_json (deserializeJson) / ArduinoJson 7.4.2 parseArray (NestingLimit 10)")
def broken():
    with app("dance") as (d, _), Central(d) as c:
        good = '"yawServo":{"angle":700}'
        for bad in ("{%s" % good, "/*a*/{%s}" % good, '{%s,"a":%s}' % (good, "[" * 12 + "]" * 12), "[{%s}]" % good,
                    '{%s "b":1}' % good):
            if (status := c.write(MOTION, bad)) != 0:
                return False, (bad, status)
            time.sleep(.2)
        time.sleep(1)
        before = head(d)
        c.write(MOTION, yaw(-400))
        time.sleep(1.2)
        after = head(d)
        return at(before, START) and at(after, (-400, 450)), (before, after)


@item(DANCE, "引用符のない名前、一重の引用符、後ろのごみ、0 のバイトの後、同じ名前の2つ目は、公式の読み方に従う",
      "hal_ble.cpp _cachePayload (c_str) / ArduinoJson 7.4.2 parseKey、parseQuotedString、parseObject")
def lenient():
    with app("dance") as (d, _), Central(d) as c:
        got = []
        for text, want in (("{yawServo:{angle:300,speed:1000}}", 300),
                           ("{'yawServo':{'angle':-300,'speed':1000}}", -300),
                           ('{"yawServo":{"angle":500,"speed":1000}}}]x', 500),
                           ('{"yawServo":{"angle":-500,"speed":1000}}\0{"yawServo":{"angle":100}}', -500),
                           ('{"yawServo":{"angle":100,"speed":1000,"angle":700}}', 700)):
            c.write(MOTION, text)
            time.sleep(1.1)
            got.append((head(d)[0], want))
        return all(abs(a - b) <= 12 for a, b in got), got


# -- DANCE: LED と顔 --------------------------------------------------------------- #
@item(DANCE, "形の違う色の文字は無視せずに黒になり、文字でない色は無視する",
      "color.cpp hex_to_rgb (size() != 7、strtoul) / json_helper.cpp update_neon_light_from_json (is<std::string>())")
def colors():
    with app("dance") as (d, _), Central(d) as c:
        white = {"leftRgbColor": "#ffffff", "rightRgbColor": "#FFFFFF", "leftRgbDuration": 0, "rightRgbDuration": 0}
        got = []
        for left, right, want in (("red", "FF0000", (BLACK, BLACK)), ("#FFF", "#GG0000", (BLACK, BLACK)),
                                  ("#12GG34", 0xFF0000, ([0, 0, 0x12], WHITE)), (None, "#FF0000FF", (WHITE, BLACK))):
            for message in (white, {"leftRgbColor": left, "rightRgbColor": right}):
                c.write(RGB, message)
                time.sleep(.3)
                got.append((leds(d), want if message is not white else (WHITE, WHITE)))
        return all(same(g, w, 1) for gs, ws in got for g, w in zip(gs, ws, strict=True)), got


@item(DANCE, "変わる秒数は左右別で、整数でもよく、次の色にも使い、文字なら前の値のまま",
      "json_helper.cpp update_neon_light_from_json (is<float>()) / neon_light.cpp setDuration")
def durations():
    with app("dance") as (d, _), Central(d) as c:
        c.write(RGB, {"leftRgbDuration": 2, "leftRgbColor": "#FF0000", "rightRgbDuration": 0, "rightRgbColor": "#0000FF"})
        time.sleep(.4)
        early = d.status().leds
        ok = all(10 < v[0] < 110 for v in early[:6]) and all(same(v, (0, 0, 255), 1) for v in early[6:]) and len(early) == 12
        time.sleep(2)
        full = leds(d)[0]
        c.write(RGB, {"leftRgbDuration": "0", "leftRgbColor": "#FFFF00"})
        time.sleep(1)
        middle = leds(d)
        ok = ok and same(full, (255, 0, 0), 1) and middle[0][0] == 255 and 85 < middle[0][1] < 175
        return ok and same(middle[1], (0, 0, 255), 1), (early, full, middle)


@item(DANCE, "色が変わる途中に秒数だけ送ると、その時の色で止まり、同じ色を送り直すと動き出す",
      "neon_light.cpp setDuration / color.hpp AnimateRgb_t::begin (teleport)")
def freeze():
    with app("dance") as (d, _), Central(d) as c:
        c.write(RGB, {"leftRgbDuration": 2, "leftRgbColor": "#FF0000"})
        time.sleep(1)
        c.write(RGB, {"leftRgbDuration": 1})
        time.sleep(.2)
        first = leds(d)[0]
        time.sleep(1.4)
        second = leds(d)[0]
        c.write(RGB, {"leftRgbColor": "#FF0000"})
        time.sleep(1.4)
        third = leds(d)[0]
        return 80 < first[0] < 185 and same(first, second, 2) and same(third, (255, 0, 0), 1), (first, second, third)


@item(DANCE, "色が変わる途中に違う色だけを送ると、実際の経過時間の分だけ進んだ色から変わり始める",
      "animate_value.cpp AnimateValue::value / move、neon_light.cpp update (固定の 0.02 秒)")
def color_jump():
    with app("dance") as (d, _), Central(d) as c:
        c.write(RGB, {"leftRgbDuration": 3, "leftRgbColor": "#FF0000"})
        time.sleep(.9)
        before = leds(d)[0]
        c.write(RGB, {"leftRgbColor": "#0000FF"})
        time.sleep(.15)
        after = leds(d)[0]
        time.sleep(3.6)
        last = leds(d)[0]
        # 赤は約76から約153に進み、そこから 0 へ向かう
        ok = 45 < before[0] < 115 and before[0] * 1.5 < after[0] < before[0] * 2.4 and after[2] < 60
        return ok and same(last, (0, 0, 255), 1), (before, after, last)


@item(DANCE, "途中で色を変えても、行き先が同じ成分は元の時間のまま進む", "animate_value.cpp AnimateValue::move / color.hpp AnimateRgb_t::move")
def channels():
    with app("dance") as (d, _), Central(d) as c:
        c.write(RGB, {"rightRgbDuration": 2, "rightRgbColor": "#FF0000"})
        time.sleep(1)
        c.write(RGB, {"rightRgbColor": "#FF00FF"})
        time.sleep(1.4)
        got = leds(d)
        return got[1][0] >= 250 and got[1][1] == 0 and 130 < got[1][2] < 225 and same(got[0], BLACK, 0), got


@item(DANCE, "顔の開き、大きさは範囲の端に止めるが、位置と向きは止めず、x だけの位置と文字の値は無視する",
      "json_helper.cpp avatar::update_feature / element.h setPosition (clamp の戻り値を使わない)、"
      "eyes.cpp と mouth.cpp の setRotation (止めていない引数を描画に渡す)、feature.h setWeight、setSize / vector.hpp Vector2Base::clamp")
def face():
    with app("dance") as (d, page), Central(d) as c:
        c.write(AVATAR, {"leftEye": {"x": 150, "y": -150, "rotation": -10, "weight": 130, "size": -300},
                         "rightEye": {"x": 50, "weight": 40}, "mouth": {"x": 10, "y": 20, "rotation": 5000, "weight": "80"}})
        time.sleep(.5)
        a = page.face
        left, right, mouth = a["left_eye"], a["right_eye"], a["mouth"]
        ok = [left[k] for k in ("x", "y", "rotation", "weight", "size")] == [150, -150, -10, 100, -100]
        ok = ok and [right[k] for k in ("x", "y", "rotation", "weight", "size")] == [0, 0, 0, 40, 0]
        ok = ok and [mouth[k] for k in ("x", "y", "weight")] == [10, 20, 0] and mouth["rotation"] == 5000
        return ok, (left, right, mouth)


# -- DANCE: 断片と読み出し ------------------------------------------------------------ #
def rgb(color):
    return json.dumps({"leftRgbColor": color, "leftRgbDuration": 0.0}).encode()


def left_after(d, c, packets):
    """LED の特性に順に書き、そのあとの左の色。"""
    for data in packets:
        if (status := c.write(RGB, data)) != 0:
            raise ValueError(f"status {status}")
    time.sleep(.3)
    return leds(d)[0]


@item(DANCE, "途中の断片が重なると全体を捨て、先頭からの送り直しは、途中からでも受ける",
      "hal_ble.cpp BleFragmentAssembler::consume (_expected_packet_index、packet_index == 0)")
def repeated():
    with app("dance") as (d, _), Central(d) as c:
        lost = left_after(d, c, fragments(rgb("#FF0000"), 20, order=[0, 1, 1, 2]))
        again = left_after(d, c, fragments(rgb("#FF0000"), 20, order=[0, 1]) + fragments(rgb("#00FF00"), 15))
        return lost == BLACK and same(again, (0, 255, 0), 1), (lost, again)


@item(DANCE, "中身のない10バイトの見出しや、違う版の見出しは断片として扱わず、組み立ての途中なら捨てる",
      "hal_ble.cpp BleFragmentAssembler::isFragmentFrame (len <= 10、raw[3]) / consume (reset)")
def not_fragment():
    with app("dance") as (d, _), Central(d) as c:
        parts = fragments(rgb("#FF0000"), 30)
        first = left_after(d, c, [parts[0], parts[1][:10], *parts[1:]])
        second = left_after(d, c, [parts[0], parts[1][:3] + b"\x02" + parts[1][4:], *parts[1:]])
        third = left_after(d, c, parts)
        return first == second == BLACK and same(third, (255, 0, 0), 1), (first, second, third)


@item(DANCE, "組み立ての途中で切断しても、つなぎ直して残りを送れば完成する",
      "hal_ble.cpp _rgb_assembler (static) / bleprph.c bleprph_gap_event (BLE_GAP_EVENT_DISCONNECT)")
def reconnect():
    with app("dance") as (d, _):
        parts = fragments(rgb("#0000FF"), 25)
        with Central(d) as c:
            before = left_after(d, c, parts[:1])
        time.sleep(.4)
        with Central(d) as c:
            after = left_after(d, c, parts[1:])
        return before == BLACK and same(after, (0, 0, 255), 1), (before, after)


@item(DANCE, "首、LED、設定の断片が混ざって届いても、特性ごとに別々に組み立てる", "hal_ble.cpp _motion_assembler ほか4つ")
def interleaved():
    with app("dance") as (d, page), Central(d) as c:
        motion = fragments(json.dumps({"yawServo": {"angle": 500}, "pitchServo": {"angle": 700}}).encode(), 30)
        color = fragments(rgb("#FF8000"), 20)
        c.write(MOTION, motion[0])
        c.write(RGB, color[0])
        c.write(CONFIG, fragments(b'{"cmd":"none"}', 5)[0])
        c.write(AVATAR, {"mouth": {"weight": 60}})
        for part in motion[1:]:
            c.write(MOTION, part)
        c.write(CONFIG, "{}")
        for part in color[1:]:
            c.write(RGB, part)
        time.sleep(1.3)
        got = head(d), leds(d)[0], page.face["mouth"]["weight"]
        return at(got[0], (500, 700)) and same(got[1], (255, 128, 0), 1) and got[2] == 60, got


@item(DANCE, "断片の合計は 2048 バイトまで受け、2049 バイトは捨てる",
      "hal_ble.cpp BleFragmentAssembler::consume (total_len > STACKCHAN_MAX_JSON_LEN) / bleprph.h")
def longest():
    with app("dance") as (d, _), Central(d) as c:
        long = left_after(d, c, fragments(rgb("#FF0000").ljust(2049), 502))
        fit = left_after(d, c, fragments(rgb("#00FF00").ljust(2048), 502))
        return long == BLACK and same(fit, (0, 255, 0), 1), (long, fit)


@item(DANCE, "読み出しは特性ごとに最後に書いたバイト列そのもので、断片や壊れた JSON や空もそのまま返る",
      "gatt_svr.c stackchan_svc_access / gatt_svr_init (\"{}\")")
def readback():
    with app("dance") as (d, _), Central(d) as c:
        part = fragments(rgb("#FF0000"), 20)[0]
        writes = (c.write(RGB, part), c.write(MOTION, b"\xff\x00broken"), c.write(CONFIG, b""))
        got = [c.read(u) for u in (RGB, MOTION, CONFIG, AVATAR)]
        time.sleep(.5)
        now = head(d)
        return (writes == (0, 0, 0) and got == [part, b"\xff\x00broken", b"", b"{}"] and at(now, START)), (writes, got, now)


if __name__ == "__main__":
    main(ITEMS)
