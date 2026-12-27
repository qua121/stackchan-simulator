"""M5Stack 製品版 (m5stack/StackChan 0ba4c6b) の初期設定アプリの Wi-Fi の設定との照合。

スマートフォンのアプリが BLE で行う部分。期待する値は公式コードから書いた。周りの Wi-Fi は照合の側で決める。
"""

import base64
import json
import queue
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from apps_check import AVATAR, BATTERY, CONFIG, MOTION, RGB, app, fragments, leds, until
from ex_check import main

AREA = "BLE での Wi-Fi の設定 (製品版の初期設定)"
SERVICE = "e2e5e5ff-1234-5678-1234-56789abcdef0"
HOME = ("home", "secret-pass")
ITEMS = []


def item(name, source):
    def add(fn):
        ITEMS.append((AREA, name, source, fn))
        return fn
    return add


class Phone:
    """スマートフォンの代わり。通知は答えと別に貯める。"""

    def __init__(self, d, listen=True):
        self.ws = connect(d.dashboard_url.replace("http", "ws") + "/radio/ble")
        self.advertisement = json.loads(self.ws.recv(timeout=2))
        self.answers, self.raw = queue.Queue(), queue.Queue()
        threading.Thread(target=self.receive, daemon=True).start()
        if listen:
            self.ask(op="subscribe", characteristic=CONFIG)

    def receive(self):
        try:
            for text in self.ws:
                message = json.loads(text)
                (self.raw if message["op"] == "notify" else self.answers).put(message)
        except ConnectionClosed:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.ws.close()

    def ask(self, **message):
        self.ws.send(json.dumps(message))
        return self.answers.get(timeout=2)

    def write(self, uuid, data):
        data = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        return self.ask(op="write", characteristic=uuid, value=base64.b64encode(data).decode())["status"]

    def read(self, uuid):
        return base64.b64decode(self.ask(op="read", characteristic=uuid)["value"])

    def part(self, timeout=6):
        """通知1つの中身。"""
        message = self.raw.get(timeout=timeout)
        assert message["characteristic"] == CONFIG
        return base64.b64decode(message["value"])

    def text(self, timeout=6):
        """分けて届いた通知をつないだもの。"""
        data = self.part(timeout)
        if not data.startswith(b"\xaa\x55\xc3\x01"):
            return data
        joined, count = data[10:], int.from_bytes(data[6:8], "big")
        for _ in range(count - 1):
            joined += self.part(timeout)[10:]
        return joined

    def state(self, timeout=6):
        message = json.loads(self.text(timeout))
        assert message["cmd"] == "notifyState", message
        return message["data"]

    def silent(self, seconds=.5):
        try:
            return self.raw.get(timeout=seconds)
        except queue.Empty:
            return None

    def set_wifi(self, ssid, password="", **more):
        return self.write(CONFIG, {"cmd": "setWifi", "data": {"ssid": ssid, "password": password, **more}})

    def try_wifi(self, *args, timeout=6, **more):
        """つなぐよう頼み、「接続中」の次に届いた状態。"""
        self.set_wifi(*args, **more)
        first = self.state()
        assert first["type"] == 0, first
        return self.state(timeout)

    def status(self):
        self.write(CONFIG, {"cmd": "getWifiStatus"})
        return self.state()


def setup(*networks, speed=1):
    return app("setup", speed=speed, wifi_networks=networks or (HOME,))


def code(failure):
    return failure["type"], failure["errorCode"], failure["reason"], failure["sdkError"]


BLE = "hal_ble.cpp "
STATION = "wifi_station.cc "
UI = "app_setup/workers/connectivity.cpp "


# -- つなぎ方 ------------------------------------------------------------------------- #
@item("広告するサービスの番号はダンスと違い、名前と会社の番号は同じ", "bleprph.c bleprph_advertise (alt UUID)")
def advertises():
    with setup() as (d, _), Phone(d) as p:
        a = p.advertisement
        return (a["services"], a["name"], base64.b64decode(a["manufacturer_data"])[:2]) == (
            [SERVICE], "StackChan", b"\xe5\x02"), a


@item("首、顔、色の書き込みは受けるが何も起きず、電池は 96", BLE + "startAppConfigServer (聞く相手がいない)")
def ignores_others():
    with setup() as (d, page), Phone(d) as p:
        time.sleep(.3)
        before = d.status()
        got = [p.write(MOTION, {"yawServo": {"angle": 800}}), p.write(AVATAR, {"mouth": {"x": 50}}),
               p.write(RGB, {"leftRgbColor": "#FF0000"})]
        time.sleep(1)
        after = d.status()
        return (got == [0] * 3 and abs(before.pan_deg - after.pan_deg) < 1 and leds(d)[0] == [0, 0, 0]
                and page.face["mouth"]["x"] == 0 and p.read(BATTERY) == b"\x60"), (got, after)


@item("通知は、受け取ると頼んだ相手にだけ届く", "gatt_svr.c stackchan_ble_notify_config (CCCD)")
def needs_subscription():
    with setup() as (d, _), Phone(d, listen=False) as p:
        p.write(CONFIG, {"cmd": "getWifiStatus"})
        first = p.silent()
        p.ask(op="subscribe", characteristic=CONFIG)
        second = p.status()["type"]
        p.ask(op="unsubscribe", characteristic=CONFIG)
        p.write(CONFIG, {"cmd": "getWifiStatus"})
        return first is None and second == 3 and p.silent() is None, (first, second)


@item("設定の特性を読むと、最後に通知した内容が返る", "gatt_svr.c stackchan_ble_notify_config")
def readable():
    with setup() as (d, _), Phone(d) as p:
        first = p.read(CONFIG)
        p.write(CONFIG, {"cmd": "handshake", "data": "x" * 60})
        text = p.text()
        return first == b"{}" and p.read(CONFIG) == text, (first, text)


# -- 状態と握手 ------------------------------------------------------------------------ #
@item("設定の前の状態は 3 の wifiDisconnected で、項目の順と空白なしまで同じ", BLE + "handle_get_wifi_status, notify_state")
def exact():
    with setup() as (d, _), Phone(d) as p:
        p.write(CONFIG, json.dumps({"cmd": "getWifiStatus", "pad": "x" * 80}).encode())
        got = p.text()
        return got == b'{"cmd":"notifyState","data":{"type":3,"state":"wifiDisconnected"}}', got


@item("handshake には 4 と決まった文字列を返す", BLE + "handle_handshake; secret_logic.cpp")
def handshake():
    with setup() as (d, _), Phone(d) as p:
        got = []
        for message in ({"data": "abc"}, {}, {"data": 5}):
            p.write(CONFIG, {"cmd": "handshake"} | message)
            got.append(p.state())
        return got == [{"type": 4, "state": "hi-stack-chan"}] * 3, got


@item("知らない命令と壊れた JSON には何も返さず、その後も受ける", BLE + "process_config_data")
def unknown():
    with setup() as (d, _), Phone(d) as p:
        for data in (b"{", b"", b"[1]", b'{"cmd":"SETWIFI"}', b'{"cmd":1}', b"5"):
            p.write(CONFIG, data)
        quiet = p.silent(1)
        return quiet is None and p.status()["type"] == 3, quiet


@item("続けて届いた命令は、50 ミリ秒に1つずつ順に処理する", BLE + "AppConfigServerWorker::onRunning, update")
def one_by_one():
    with setup() as (d, _), Phone(d) as p:
        start = time.perf_counter()
        for i in range(20):
            p.write(CONFIG, {"cmd": "handshake" if i % 2 else "getWifiStatus"})
        got = [p.state()["type"] for _ in range(20)]
        took = time.perf_counter() - start
        return got == [3, 4] * 10 and .8 < took < 1.7, (got, took)


# -- 通知の分け方 ------------------------------------------------------------------------ #
@item("20 バイトより長い書き込みがまだないときは、通知を 20 バイトずつに分ける", BLE + "_sendFragmentedNotify")
def small_parts():
    with setup() as (d, _), Phone(d) as p:
        for f in fragments(b'{"cmd":"getWifiStatus"}', 10):
            p.write(CONFIG, f)
        parts = [p.part()]
        parts += [p.part() for _ in range(int.from_bytes(parts[0][6:8], "big") - 1)]
        joined = b"".join(x[10:] for x in parts)
        headers = [x[:10] for x in parts]
        want = [b"\xaa\x55\xc3\x01" + i.to_bytes(2, "big") + (7).to_bytes(2, "big") + (66).to_bytes(2, "big")
                for i in range(7)]
        return (headers == want and [len(x) for x in parts] == [20] * 6 + [16]
                and json.loads(joined)["data"]["type"] == 3), parts


@item("通知の1つの長さは、それまでの一番長い書き込みに合わせ、短い書き込みでは縮めない",
      BLE + "_recordIncomingWritePayload")
def largest_write():
    with setup() as (d, _), Phone(d) as p:
        p.write(AVATAR, b" " * 40)
        p.write(CONFIG, b'{"cmd":"getWifiStatus"}')
        parts = [p.part() for _ in range(3)]
        p.write(MOTION, b" " * 66)
        p.write(CONFIG, b'{"cmd":"getWifiStatus"}')
        whole = p.part()
        return [len(x) for x in parts] == [40, 40, 16] and whole[:1] == b"{", (parts, whole)


@item("切れてつなぎ直しても、通知の長さは覚えている", BLE + "_ble_dynamic_payload (static)")
def remembers_length():
    with setup() as (d, _):
        with Phone(d) as p:
            p.write(CONFIG, b" " * 100)
        time.sleep(.3)
        with Phone(d) as p:
            p.write(CONFIG, b'{"cmd":"getWifiStatus"}')
            got = p.part()
            return got[:1] == b"{", got


@item("分けて届いた命令をつないで実行する", BLE + "_handle_ble_config_write")
def joined():
    with setup() as (d, _), Phone(d) as p:
        data = json.dumps({"cmd": "setWifi", "data": {"ssid": HOME[0], "password": HOME[1]}}).encode()
        for f in fragments(data, 30):
            p.write(CONFIG, f)
        got = [p.state()["type"], p.state()["type"]]
        return got == [0, 1], got


# -- つながる ------------------------------------------------------------------------ #
@item("正しい設定なら 0 の wifiConnecting の後に 1 の wifiConnected が届く", BLE + "handle_set_wifi, update")
def connects():
    with setup() as (d, _), Phone(d) as p:
        p.set_wifi(*HOME)
        got = [p.state(), p.state()]
        return got == [{"type": 0, "state": "wifiConnecting"}, {"type": 1, "state": "wifiConnected"}], got


@item("つながった後は、状態を聞くと 1 を返す", BLE + "handle_get_wifi_status")
def connected_status():
    with setup() as (d, _), Phone(d) as p:
        p.try_wifi(*HOME)
        got = p.status()
        return got["type"] == 1, got


@item("日本語の名前と、パスワードのないネットワークにもつながる", BLE + "handle_set_wifi (空の password)")
def open_network():
    with setup(("喫茶店", "")) as (d, _), Phone(d) as p:
        got = p.try_wifi("喫茶店", "")
        return got["type"] == 1, got


@item("接続中の状態は 0、接続中の setWifi は busy で断り、今の接続は続ける", BLE + "handle_set_wifi")
def busy():
    with setup() as (d, _), Phone(d) as p:
        p.set_wifi(*HOME)
        p.set_wifi("other", "x")
        p.write(CONFIG, {"cmd": "getWifiStatus"})
        got = [p.state() for _ in range(4)]
        failure = got[1]
        return ([x["type"] for x in got] == [0, 2, 0, 1] and code(failure) == (2, "busy", 0, 0)
                and failure["state"] == "wifiConnectFailed" and failure["ssid"] == ""), got


@item("つながった後に別の設定を送ると、つなぎ直す", STATION + "AddAuth (waiting_for_disconnect_)")
def again():
    with setup(HOME, ("other", "password")) as (d, _), Phone(d) as p:
        got = [p.try_wifi(*HOME)["type"], p.try_wifi("nowhere", "x")["type"]]
        got.append(p.status()["type"])
        return got == [1, 2, 2], got


# -- つながらない --------------------------------------------------------------------- #
@item("ssid か password が文字列でなければ invalid_configuration で、接続中にはならない", BLE + "handle_set_wifi")
def invalid():
    with setup() as (d, _), Phone(d) as p:
        got = []
        for data in ({"ssid": "home"}, {"password": "x"}, {"ssid": 1, "password": "x"}, None, "x"):
            p.write(CONFIG, {"cmd": "setWifi", "data": data})
            got.append(p.state())
        return (all(code(x) == (2, "invalid_configuration", 0, 0) and x["ssid"] == "" for x in got)
                and p.status()["type"] == 3), got


@item("ssid は 1〜32 バイト。空と 33 バイトは invalid_ssid", STATION + "AddAuth")
def ssid_length():
    with setup(("あ" * 10 + "ab", "")) as (d, _), Phone(d) as p:
        bad = [p.try_wifi("", "x"), p.try_wifi("あ" * 11, "x")]
        good = p.try_wifi("あ" * 10 + "ab", "")
        return ([code(x) for x in bad] == [(2, "invalid_ssid", 0, 0)] * 2 and bad[1]["ssid"] == "あ" * 11
                and good["type"] == 1), (bad, good)


@item("password は 64 バイトまで。65 バイトは invalid_password", STATION + "AddAuth")
def password_length():
    with setup(("home", "x" * 64)) as (d, _), Phone(d) as p:
        got = p.try_wifi("home", "x" * 65), p.try_wifi("home", "x" * 64)
        return code(got[0]) == (2, "invalid_password", 0, 0) and got[1]["type"] == 1, got


@item("見つからなければ、理由 201 の ap_not_found と名前を返す", "wifi_failure.h wifiDisconnectFailure")
def not_found():
    with setup() as (d, _), Phone(d) as p:
        got = p.try_wifi("nowhere", "password")
        return (code(got) == (2, "ap_not_found", 201, 0) and got["ssid"] == "nowhere"
                and list(got) == ["type", "state", "errorCode", "errorMessage", "reason", "sdkError", "ssid"]), got


@item("見つからず、周波数が 4900 以上の整数だったときだけ not_2g4", BLE + "handle_set_wifi (frequency)")
def five_ghz():
    with setup() as (d, _), Phone(d) as p:
        got = [p.try_wifi("nowhere", "x", frequency=f)["errorCode"] for f in (4900, 4899, "5180", 5180.5)]
        got.append(p.try_wifi("nowhere", "x", currentNetwork=True)["errorCode"])
        return got == ["not_2g4"] + ["ap_not_found"] * 4, got


@item("5 GHz の印があっても、つながれば成功", BLE + "handle_set_wifi (印は失敗の説明にだけ使う)")
def dual_band():
    with setup() as (d, _), Phone(d) as p:
        got = p.try_wifi(*HOME, frequency=5180)
        return got["type"] == 1, got


REASONS = {202: "authentication_failed", 15: "handshake_failed", 204: "handshake_failed", 14: "handshake_failed",
           210: "unsupported_security", 211: "unsupported_security", 18: "unsupported_security",
           212: "weak_signal", 200: "weak_signal", 5: "ap_full", 203: "association_failed", 4: "association_failed",
           2: "connection_timeout", 205: "connection_timeout", 39: "connection_timeout", 8: "connection_failed",
           23: "authentication_failed", 24: "unsupported_security"}


@item("ルーターが断った理由の番号ごとに、決まった種類を返す", "wifi_failure.h wifiDisconnectFailure")
def reasons():
    with setup(*((f"ap{r}", "", r) for r in REASONS), speed=4) as (d, _), Phone(d) as p:
        got = {r: code(p.try_wifi(f"ap{r}", "")) for r in REASONS}
        return got == {r: (2, name, r, 0) for r, name in REASONS.items()}, got


@item("知らない理由の番号は、文の中にも入る", "wifi_failure.h wifiDisconnectFailure (default)")
def unknown_reason():
    with setup(("odd", "", 8)) as (d, _), Phone(d) as p:
        got = p.try_wifi("odd", "")["errorMessage"]
        return got == "Wi-Fi connection failed (driver reason 8).", got


@item("パスワードが違うとつながらず、正しいものを送り直せばつながる", STATION + "WifiEventHandler")
def wrong_password():
    with setup() as (d, _), Phone(d) as p:
        got = p.try_wifi(HOME[0], "wrong-pass"), p.try_wifi(*HOME)
        return got[0]["type"] == 2 and got[1]["type"] == 1, got


@item("つながっても番地がもらえなければ、30 秒で dhcp_timeout", STATION + "Poll")
def no_address():
    with setup(("home", "", "no_dhcp"), speed=8) as (d, page), Phone(d) as p:
        p.set_wifi("home")
        p.state()
        start = page.frames[-1]["t"]
        got = p.state(12)
        took = page.frames[-1]["t"] - start
        return code(got) == (2, "dhcp_timeout", 0, 0) and abs(took - 30) < 1.5, (got, took)


@item("返事のない相手には、30 秒で connection_timeout。5 GHz の印があれば not_2g4", STATION + "Poll")
def no_reply():
    with setup(("home", "", "silent"), speed=8) as (d, page), Phone(d) as p:
        p.set_wifi("home")
        p.state()
        start = page.frames[-1]["t"]
        first = p.state(12)
        took = page.frames[-1]["t"] - start
        second = p.try_wifi("home", frequency=5200, timeout=12)
        return (code(first) == (2, "connection_timeout", 0, 0) and abs(took - 30) < 1.5
                and code(second) == (2, "not_2g4", 0, 0)), (first, took, second)


@item("失敗した後に状態を聞くと、同じ失敗をもう一度返す", BLE + "handle_get_wifi_status (_last_result)")
def failure_again():
    with setup() as (d, _), Phone(d) as p:
        first = p.try_wifi("nowhere", "x")
        p.write(CONFIG, {"cmd": "setWifi"})  # これは覚えない
        p.state()
        return p.status() == first, first


@item("長い失敗の通知は、書き込みの長さに分けて届く", BLE + "_sendFragmentedNotify")
def long_failure():
    with setup() as (d, _), Phone(d) as p:
        p.set_wifi("nowhere", "x")
        first = p.text()
        size = len(json.dumps({"cmd": "setWifi", "data": {"ssid": "nowhere", "password": "x"}}))
        parts = [p.part(), p.part()]
        return first[:1] == b"{" and len(parts[0]) == size and parts[0][:4] == b"\xaa\x55\xc3\x01", parts


# -- 画面 -------------------------------------------------------------------------- #
@item("待つ間は顔を隠して番号を出し、最初の 3 秒だけハートを出す", UI + "WaitAppConnection")
def waiting():
    with setup() as (_, page):
        shown = page.state["setup_id"]
        early = page.face["decorations"]
        time.sleep(3.3)
        late = page.face["decorations"]
        return (shown == "0" * 12 and early["heart"] is not None and early["blush"] is False
                and late["heart"] is None), (shown, early, late)


@item("つながると顔が出て、4 秒だけ笑い、「Ready to Configure ~」と出す", UI + "AppConnected")
def greets():
    with setup() as (d, page), Phone(d) as p:
        time.sleep(.5)
        first = d.status()
        time.sleep(4)
        later = d.status()
        return ((first.speech_text, first.expression) == ("Ready to Configure ~", "happy")
                and page.state["setup_id"] is None
                and (later.speech_text, later.expression) == ("Ready to Configure ~", "neutral")), (first, later)


@item("挨拶では口が 2 秒動き、その後は閉じる", UI + "AppConnected (SpeakingModifier 2000)")
def mouth():
    with setup() as (d, page), Phone(d):
        until(lambda: page.state["setup_id"] is None)
        start = len(page.frames)
        time.sleep(4)
        moving = [f["t"] for f in page.frames[start:] if f["avatar"]["mouth"]["weight"]]
        span = moving[-1] - page.frames[start]["t"]
        return 1.6 < span < 2.3 and len(moving) > 20, (span, len(moving))


@item("切れると、番号の画面とハートに戻る", UI + "AppConnected (AppDisconnected)")
def back():
    with setup() as (d, page):
        time.sleep(3.2)
        with Phone(d):
            time.sleep(.5)
        time.sleep(.5)
        return (page.state["setup_id"] is not None and page.face["decorations"]["heart"] is not None
                and d.status().speech_text == ""), (page.state["setup_id"], d.status())


@item("確かめる間は「Verifying...」、失敗すると悲しい顔で「Connect Failed. Try again?」", UI + "AppConnected")
def fails_on_screen():
    with setup() as (d, _), Phone(d) as p:
        time.sleep(4.5)
        p.set_wifi("nowhere", "x")
        p.state()
        time.sleep(.2)
        first = d.status().speech_text
        p.state()
        time.sleep(.3)
        failed = d.status()
        time.sleep(4.2)
        calm = d.status()
        time.sleep(2)
        return (first == "Verifying..." and (failed.speech_text, failed.expression) == ("Connect Failed. Try again?", "sad")
                and (calm.speech_text, calm.expression) == ("Connect Failed. Try again?", "neutral")
                and d.status().speech_text == ""), (first, failed, calm)


@item("形式の間違いと busy では、画面は変わらない", BLE + "handle_set_wifi (TryWifiConnect を出さない)")
def quiet_failure():
    with setup() as (d, _), Phone(d) as p:
        p.write(CONFIG, {"cmd": "setWifi", "data": {}})
        p.state()
        time.sleep(.3)
        got = d.status().speech_text
        return got == "Ready to Configure ~", got


@item("つながると笑って「Done!  Reboot in 3s.」から 0 まで数え、その 1 秒後に再起動して切れる", UI + "Done")
def reboots():
    with setup() as (d, page), Phone(d) as p:
        p.try_wifi(*HOME)
        start = len(page.frames)
        p.ws.close_timeout = 1
        until(lambda: d.status().speech_text == "", 8)
        texts = {}
        for f in page.frames[start:]:
            texts.setdefault(f["speech_text"], f["t"])
        counts = [texts.get(f"Done!  Reboot in {n}s.") for n in (3, 2, 1, 0)]
        end = page.frames[-1]["t"]
        gaps = [b - a for a, b in zip(counts, counts[1:] + [end])]
        try:
            Phone(d)
            open_again = True
        except (ConnectionClosed, InvalidStatus):
            open_again = False
        return all(.8 < g < 1.4 for g in gaps) and not open_again, (texts, end, open_again)


@item("確かめている途中で切れると、成功しても再起動しない", UI + "WaitAppConnection (WifiConnected を読み捨てる)")
def disconnected_meanwhile():
    with setup() as (d, page):
        with Phone(d) as p:
            p.set_wifi(*HOME)
            p.state()
        time.sleep(6)
        with Phone(d) as p:
            got = p.status()
            return got["type"] == 1 and d.status().speech_text == "Ready to Configure ~", (got, d.status())


if __name__ == "__main__":
    main(ITEMS)
