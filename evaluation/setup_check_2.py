"""M5Stack 製品版 (m5stack/StackChan) の初期設定アプリの照合。スマートフォンが BLE で行う Wi-Fi の設定。

期待する値は公式コードと、公式が使う版の ArduinoJson (v7.4.2) だけから書いた。
9回目の判定に使った項目。
"""

import base64
import json
import queue
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from websockets.sync.client import connect

from apps_check import app, fragments, until
from ex_check import main

SETUP = "BLE での Wi-Fi の設定 (製品版の初期設定)"
ITEMS = []
UUID = "e2e5e5{}-1234-5678-1234-56789abcdef0"
SERVICE, MOTION, CONFIG = map(UUID.format, ("ff", "e1", "e3"))
FACES = {0: "neutral", 1: "happy", 2: "sleepy", 3: "doubt", 4: "sad", 5: "angry"}
BLE = "hal_ble.cpp "
STATION = "wifi_station.cc "
FAILURE = "wifi_failure.h "
SCREEN = "connectivity.cpp "


def item(area, name, source):
    def add(fn):
        ITEMS.append((area, name, source, fn))
        return fn
    return add


# -- 部品 -------------------------------------------------------------------------- #
class Phone:
    """スマートフォンの代わり。通知は別のスレッドで受け、分けて届いたものはつなぐ。"""

    def __init__(self, d, page, subscribe=True):
        self.page, self.answers, self.closed_at = page, queue.Queue(), None
        self.packets, self.texts, self.times, self.parts = [], [], [], []
        self.ws = connect(d.dashboard_url.replace("http", "ws") + "/radio/ble")
        try:
            self.advertisement = json.loads(self.ws.recv(timeout=5))
        except BaseException:
            self.ws.close()
            raise
        threading.Thread(target=self.listen, daemon=True).start()
        if subscribe:
            self.ask("subscribe")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.ws.close()

    def listen(self):
        try:
            for text in self.ws:
                message = json.loads(text)
                if message["op"] == "notify":
                    self.notified(message["characteristic"], base64.b64decode(message["value"]))
                else:
                    self.answers.put(message)
        except Exception:  # 切れた
            pass
        self.closed_at = now(self.page)

    def notified(self, uuid, data):
        if uuid != CONFIG:
            return
        self.packets.append(data)
        if data[:4] == b"\xaa\x55\xc3\x01":
            index, total = int.from_bytes(data[4:6], "big"), int.from_bytes(data[6:8], "big")
            self.parts = [*(self.parts if index else []), data[10:]]
            if index + 1 < total:
                return
            data = b"".join(self.parts)
        self.times.append(now(self.page))
        self.texts.append(data)

    def send(self, op, uuid=CONFIG, **more):
        self.ws.send(json.dumps({"op": op, "characteristic": uuid, **more}))

    def ask(self, op, uuid=CONFIG, **more):
        self.send(op, uuid, **more)
        return self.answers.get(timeout=5)

    def write(self, data, uuid=CONFIG):
        return self.ask("write", uuid, value=base64.b64encode(raw(data)).decode())["status"]

    def read(self, uuid=CONFIG):
        return base64.b64decode(self.ask("read", uuid)["value"])

    def heard(self, count, timeout=30, quiet=.3):
        """通知が count 個届くまで待ち、余分に来ないか少し待って、すべて返す。"""
        try:
            until(lambda: len(self.texts) >= count, timeout)
        except TimeoutError:
            pass
        wait(self.page, quiet)
        return list(self.texts)


def raw(data):
    if isinstance(data, dict):
        data = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return data.encode() if isinstance(data, str) else data


def now(page):
    return page.frames[-1]["t"]


def wait(page, seconds, since=None):
    """シミュレータの時間で待つ。"""
    end = (now(page) if since is None else since) + seconds
    until(lambda: now(page) >= end, 60)


def runs(page, look, start):
    """start から後の状態を、同じ値の続く区間 [値, 始まり, 終わり] にまとめる。"""
    out = []
    for f in list(page.frames):
        if f["t"] < start:
            continue
        value = look(f)
        if out and out[-1][0] == value:
            out[-1][2] = f["t"]
        else:
            if out:
                out[-1][2] = f["t"]
            out.append([value, f["t"], f["t"]])
    return out


def bubble(f):
    return f["speech_text"]


def expression(f):
    return FACES[f["expression"]]


def mouth(f):
    return f["avatar"]["mouth"]["weight"]


def heart(f):
    return f["avatar"]["decorations"]["heart"]


def close(got, want, error=.3):
    return abs(got - want) <= error


def ready(page, since):
    """つながった顔が出た時刻。"""
    def times():
        return [f["t"] for f in list(page.frames) if f["t"] >= since and bubble(f) == READY]
    until(times)
    return times()[0]


def failed(page, since):
    """失敗の吹き出しが出た時刻。"""
    def starts():
        return [r[1] for r in runs(page, bubble, since) if r[0] == FAILED]
    until(starts, 30)
    return starts()[0]


READY = "Ready to Configure ~"
FAILED = "Connect Failed. Try again?"
HANDSHAKE = b'{"cmd":"handshake"}'  # 19 バイト
STATUS = b'{"cmd":"getWifiStatus"}'  # 23 バイト


def state(kind, name):
    return b'{"cmd":"notifyState","data":{"type":%d,"state":"%s"}}' % (kind, name.encode())


CONNECTING = state(0, "wifiConnecting")
CONNECTED = state(1, "wifiConnected")
DISCONNECTED = state(3, "wifiDisconnected")
TOKEN = state(4, "hi-stack-chan")


def failure(code, message, reason=0, ssid=""):
    return raw({"cmd": "notifyState", "data": {
        "type": 2, "state": "wifiConnectFailed", "errorCode": code, "errorMessage": message,
        "reason": reason, "sdkError": 0, "ssid": ssid}})


BAD_SSID = "invalid_ssid", "Wi-Fi SSID must contain 1-32 bytes and no NUL characters."
BAD_PASSWORD = "invalid_password", "Wi-Fi password must contain at most 64 bytes and no NUL characters."
BAD_CONFIG = failure("invalid_configuration", "Wi-Fi configuration must contain an SSID and a password string "
                     "(empty for an open network).")
BUSY = failure("busy", "The device is already connecting to Wi-Fi. Wait for the current attempt to finish.")
NOT_FOUND = "ap_not_found", "Wi-Fi network not found. Check the SSID, 2.4 GHz network and router range.", 201
NOT_2G4 = ("not_2g4", "StackChan only supports 2.4 GHz Wi-Fi. This network is a 5 GHz network or is out of 2.4 GHz "
           "range. Enable the router's 2.4 GHz band (or use its 2.4 GHz SSID) and try again.")
AUTH = "authentication_failed", "Wi-Fi authentication failed. Check the password and router security settings."


def wifi(ssid="home", password="secret12", **more):
    return {"cmd": "setWifi", "data": {"ssid": ssid, "password": password, **more}}


HOME = [("home", "secret12", None)]


def answers(phone, *messages):
    """1つずつ書き、返事が全部そろうまで待つ (setWifi には「接続中」と結果の2つ)。"""
    for message in messages:
        count = len(phone.texts)
        phone.write(message)
        phone.heard(count + 2, quiet=.1)
    return list(phone.texts)


# -- つなぐ、読む、書く -------------------------------------------------------------- #
@item(SETUP, "広告のサービスはダンスとは別の番号で、製造者のデータの MAC は画面の ID と同じ",
      "bleprph.c bleprph_advertise (s_use_alt_uuid), connectivity.cpp (getFactoryMacString)")
def advertises():
    with app("setup") as (d, page):
        until(lambda: page.state["setup_id"])
        shown = page.state["setup_id"]
        with Phone(d, page) as p:
            a = p.advertisement
        maker = base64.b64decode(a["manufacturer_data"])
        ok = a["name"] == "StackChan" and a["services"] == [SERVICE] and len(maker) == 8 and maker[:2] == b"\xe5\x02"
        return ok and shown == maker[2:].hex().upper(), (a, shown)


@item(SETUP, "購読していなければ通知は来ないが、読むと最後に出した通知 (分けたなら最後の断片) が返る",
      "gatt_svr.c stackchan_ble_notify_config, stackchan_svc_access")
def read_last():
    with app("setup") as (d, page), Phone(d, page, subscribe=False) as p:
        got = [p.read()]
        p.write(HANDSHAKE)
        wait(page, .5)
        got.append(p.read())
        silent = not p.packets
        p.ask("subscribe")
        p.write(HANDSHAKE)
        heard = p.heard(1)
        p.ask("unsubscribe")
        p.write(HANDSHAKE)
        wait(page, .5)
        last = fragments(TOKEN, 10)[-1]
        return got == [b"{}", last] and silent and heard == [TOKEN] and p.texts == [TOKEN], (got, silent, p.texts)


# -- 命令の解釈 ---------------------------------------------------------------------- #
@item(SETUP, "handshake は data の形によらず同じ合言葉を返し、知らない命令や大文字違いには返事をしない",
      BLE + "process_config_data, handle_handshake, secret_logic.cpp generate_handshake_token")
def commands():
    with app("setup") as (d, page), Phone(d, page) as p:
        for data in (HANDSHAKE, {"cmd": "handshake", "data": "abc"}, {"cmd": "handshake", "data": {"a": [1]}}):
            p.write(data)
        first = p.heard(3)
        for data in ({"cmd": "Handshake"}, {"cmd": "getwifistatus"}, {"cmd": "reboot"}, {"cmd": ["handshake"]},
                     {"data": "handshake"}, b'[{"cmd":"handshake"}]', b'"handshake"'):
            p.write(data)
        p.write(STATUS)
        got = p.heard(4, quiet=.8)
        return first == [TOKEN] * 3 and got == [TOKEN] * 3 + [DISCONNECTED], got


@item(SETUP, "JSON の後ろの余分な文字と NUL から後は読まず、一重引用符も受け、同じキーは後のものを使う",
      BLE + "_cachePayload (c_str), ArduinoJson v7.4.2 deserializeJson")
def lenient():
    with app("setup") as (d, page), Phone(d, page) as p:
        for data in (HANDSHAKE + b" xyz}", b"{'cmd':'handshake'}", b"{cmd:'handshake'}", HANDSHAKE + b'\0{"cmd"',
                     b'{"cmd":"getWifiStatus","cmd":"handshake"}',
                     b'{"cmd":"handshake","a":' + b"[" * 9 + b"]" * 9 + b"}"):
            p.write(data)
        got = p.heard(6)
        return got == [TOKEN] * 6, got


@item(SETUP, "余分なコンマ、途中で終わる JSON、コメント、BOM、11段の入れ子は読めず、黙って無視する",
      BLE + "process_config_data, ArduinoJson v7.4.2 deserializeJson")
def strict():
    with app("setup") as (d, page), Phone(d, page) as p:
        statuses = [p.write(data) for data in (
            b'{"cmd":"handshake",}', b'{"cmd":"handshake"', b"{cmd:handshake}", b'//a\n{"cmd":"handshake"}',
            b"\xef\xbb\xbf" + HANDSHAKE, b'{"cmd":"handshake","a":' + b"[" * 10 + b"]" * 10 + b"}",
            b'{"cmd":"hand\0shake"}', b"")]
        p.write(STATUS)
        got = p.heard(1, quiet=.8)
        return statuses == [0] * 8 and got == [DISCONNECTED], (statuses, got)


@item(SETUP, "文字列でない SSID やパスワードは invalid_configuration で断り、画面も前の結果も変えない",
      BLE + "handle_set_wifi, handle_get_wifi_status")
def wrong_types():
    with app("setup") as (d, page), Phone(d, page) as p:
        start = ready(page, 0)
        bad = [wifi(ssid=5), wifi(password=None), {"cmd": "setWifi", "data": {"ssid": "home"}}, {"cmd": "setWifi"},
               {"cmd": "setWifi", "data": ["home", "secret12"]}]
        for data in (*bad, STATUS):
            p.write(data)
        first = p.heard(6)
        shown = {bubble(f) for f in list(page.frames) if f["t"] >= start}
        for data in (wifi(ssid=""), bad[0], STATUS):
            count = len(p.texts)
            p.write(data)
            p.heard(count + (2 if data == wifi(ssid="") else 1))
        got = p.texts[6:]
        kept = failure(*BAD_SSID)
        ok = first == [BAD_CONFIG] * 5 + [DISCONNECTED] and shown == {READY}
        return ok and got == [CONNECTING, kept, BAD_CONFIG, kept], (first, shown, got)


@item(SETUP, "SSID の長さはバイトで数え、32 までは試し、0 と 33 は「接続中」を出してから断る", STATION + "AddAuth")
def ssid_length():
    fits, over = "あ" * 10 + "ab", "あ" * 11
    with app("setup") as (d, page), Phone(d, page) as p:
        got = answers(p, wifi(over), wifi(""), wifi(fits))
        want = [CONNECTING, failure(*BAD_SSID, ssid=over), CONNECTING, failure(*BAD_SSID),
                CONNECTING, failure(*NOT_FOUND, ssid=fits)]
        return got == want, [x.decode() for x in got]


@item(SETUP, "パスワードは 64 バイトまで。長すぎるものは断るが、SSID も悪ければ SSID の誤りを先に返す",
      STATION + "AddAuth")
def password_length():
    with app("setup", wifi_networks=[("home", "a" * 64, None)]) as (d, page), Phone(d, page) as p:
        got = answers(p, wifi(password="a" * 65), wifi(password="あ" * 22), wifi("", "a" * 65), wifi(password="a" * 64))
        bad = failure(*BAD_PASSWORD, ssid="home")
        want = [CONNECTING, bad, CONNECTING, bad, CONNECTING, failure(*BAD_SSID), CONNECTING, CONNECTED]
        return got == want, [x.decode() for x in got]


@item(SETUP, "NUL を含む SSID とパスワードは断り、SSID の NUL は \\u0000 と書いて返す",
      STATION + "AddAuth, ArduinoJson v7.4.2 TextFormatter")
def nul():
    with app("setup", wifi_networks=HOME) as (d, page), Phone(d, page) as p:
        got = answers(p, wifi("home\0x"), wifi(password="secret12\0"))
        want = [CONNECTING, failure(*BAD_SSID, ssid="home\0x"), CONNECTING, failure(*BAD_PASSWORD, ssid="home")]
        return got == want and b'"ssid":"home\\u0000x"' in got[1], [x.decode() for x in got]


@item(SETUP, "返す SSID は、引用符、円記号、改行などだけを逃がし、斜線、日本語、ほかの制御文字はそのまま書く",
      BLE + "notify_state, ArduinoJson v7.4.2 TextFormatter, EscapeSequence")
def escapes():
    ssid = 'q"b\\/\t\n\r\b\f\x01\x7f日本'
    with app("setup") as (d, page), Phone(d, page) as p:
        got = answers(p, wifi(ssid))
        want = failure(*NOT_FOUND, ssid="@").replace(
            b'"@"', b'"q\\"b\\\\/\\t\\n\\r\\b\\f\x01\x7f' + "日本".encode() + b'"')
        return got == [CONNECTING, want], got


# -- 状態と結果 ---------------------------------------------------------------------- #
@item(SETUP, "getWifiStatus は、未接続、接続中、前の失敗の全文、接続ずみを答える", BLE + "handle_get_wifi_status, update")
def statuses():
    with app("setup", wifi_networks=HOME) as (d, page), Phone(d, page) as p:
        missing = failure(*NOT_FOUND, ssid="none")
        for data, count in ((STATUS, 1), (wifi("none"), 2), (STATUS, 4), (STATUS, 5), (wifi(), 6), (STATUS, 8),
                            (STATUS, 9)):
            p.write(data)
            p.heard(count, quiet=.1)
        got = p.heard(9)
        want = [DISCONNECTED, CONNECTING, CONNECTING, missing, missing, CONNECTING, CONNECTING, CONNECTED, CONNECTED]
        return got == want and d.status().wifi_ssid == "home", ([x.decode() for x in got], d.status().wifi_ssid)


@item(SETUP, "接続中の setWifi は中身を見る前に busy で断り、今の試みと画面はそのまま続ける", BLE + "handle_set_wifi")
def busy():
    with app("setup", wifi_networks=[*HOME, ("quiet", "secret12", "silent")]) as (d, page), Phone(d, page) as p:
        p.write(wifi("quiet"))
        p.heard(1)
        for data in (wifi(), {"cmd": "setWifi"}, STATUS):
            p.write(data)
        got = p.heard(4, quiet=3)
        shown = d.status()
        ok = got == [CONNECTING, BUSY, BUSY, CONNECTING] and shown.speech_text == "Verifying..."
        return ok and shown.wifi_ssid == "" and shown.expression != "sad", ([x.decode() for x in got], shown)


def reasons(table):
    """理由の番号ごとに、その番号で断る Wi-Fi を試す。"""
    table = [(n, *text) for numbers, *text in table for n in numbers]
    networks = [(f"r{n}", "secret12", n) for n, *_ in table]
    with app("setup", speed=3, wifi_networks=networks) as (d, page), Phone(d, page) as p:
        got = answers(p, *(wifi(f"r{n}") for n, *_ in table))[1::2]
        want = [failure(code, text.format(n), n, f"r{n}") for n, code, text in table]
        wrong = [g.decode() for g, w in zip(got, want) if g != w]
        return got == want, (len(got), wrong)


@item(SETUP, "認証と鍵の失敗を、理由の番号で2種類に分ける (202, 23 と 15, 204, 14)", FAILURE + "wifiDisconnectFailure")
def reasons_password():
    return reasons([((202, 23), *AUTH), ((15, 204, 14), "handshake_failed", "Wi-Fi password verification/handshake "
                                         "failed. Check the password and signal strength.")])


@item(SETUP, "暗号の方式が合わない 210, 211, 18, 19, 20, 24 を unsupported_security にまとめる",
      FAILURE + "wifiDisconnectFailure")
def reasons_security():
    return reasons([((210, 211, 18, 19, 20, 24), "unsupported_security",
                     "The router security mode is incompatible. Try WPA2-Personal on a 2.4 GHz network.")])


@item(SETUP, "電波、台数、拒否、時間切れの番号を分け、表にない番号は文の中にも番号を書く",
      FAILURE + "wifiDisconnectFailure")
def reasons_other():
    return reasons([
        ((212, 200), "weak_signal",
         "Wi-Fi signal is too weak or the router stopped responding. Move the device closer."),
        ((5,), "ap_full", "The router has reached its connected-device limit."),
        ((203, 4), "association_failed",
         "The router rejected or timed out the connection. Check access restrictions and signal strength."),
        ((2, 205, 39), "connection_timeout",
         "The router did not complete the connection. Check the password, signal and access restrictions."),
        ((1, 206, 255), "connection_failed", "Wi-Fi connection failed (driver reason {}).")])


@item(SETUP, "frequency が 4900 以上で、しかも見つからないときだけ not_2g4 にする。番号は 201 のまま",
      FAILURE + "wifiDisconnectFailure, hal_ble.cpp handle_set_wifi")
def five_ghz():
    networks = [("five", "secret12", "5ghz"), ("deny", "secret12", 202)]
    with app("setup", speed=3, wifi_networks=networks) as (d, page), Phone(d, page) as p:
        got = answers(p, wifi("five"), wifi("five", frequency=4899), wifi("five", frequency=4900),
                      wifi("none", frequency=5180), wifi("deny", frequency=5180))[1::2]
        want = [failure(*NOT_FOUND, ssid="five")] * 2 + [
            failure(*NOT_2G4, 201, "five"), failure(*NOT_2G4, 201, "none"), failure(*AUTH, 202, "deny")]
        return got == want, [x.decode() for x in got]


@item(SETUP, "整数でない frequency (5180.0、文字列、真偽値) と currentNetwork は 5 GHz の印にしない",
      BLE + "handle_set_wifi (is<int>), ArduinoJson v7.4.2 parseNumber")
def frequency_types():
    with app("setup", speed=3, wifi_networks=[("five", "secret12", "5ghz")]) as (d, page), Phone(d, page) as p:
        got = answers(p, *(wifi("five", frequency=f, currentNetwork=True)
                           for f in (5180.0, "5180", True, 10_000_000_000)))
        return got == [CONNECTING, failure(*NOT_FOUND, ssid="five")] * 4, [x.decode() for x in got]


def timed_out(phone, message):
    """結果と、「接続中」から結果までの秒。"""
    count = len(phone.texts)
    phone.write(message)
    phone.heard(count + 2, timeout=120)
    return phone.texts[count + 1], phone.times[count + 1] - phone.times[count]


@item(SETUP, "返事がないと 30 秒であきらめ、番号は 0。5 GHz の印があれば not_2g4 にする", STATION + "Poll")
def silent():
    with app("setup", speed=8, wifi_networks=[("quiet", "secret12", "silent")]) as (d, page), Phone(d, page) as p:
        plain, first = timed_out(p, wifi("quiet"))
        hinted, second = timed_out(p, wifi("quiet", frequency=5180))
        want = failure("connection_timeout", "Wi-Fi connection timed out. Check the SSID, password and router range.",
                       ssid="quiet")
        ok = plain == want and hinted == failure(*NOT_2G4, ssid="quiet")
        return ok and close(first, 30.3, 1.3) and close(second, 30.3, 1.3), (plain, first, hinted, second)


@item(SETUP, "番地をもらえないと 30 秒で dhcp_timeout。5 GHz の印があっても変わらない", STATION + "Poll")
def no_dhcp():
    with app("setup", speed=8, wifi_networks=[("home", "secret12", "no_dhcp")]) as (d, page), Phone(d, page) as p:
        got, seconds = timed_out(p, wifi(frequency=5180))
        want = failure("dhcp_timeout", "Connected to the router, but no IP address was assigned. "
                       "Check the router DHCP settings.", ssid="home")
        joined = d.status().wifi_ssid
        return got == want and close(seconds, 30.3, 1.3) and joined == "", (got, seconds, joined)


# -- 通知の分け方 -------------------------------------------------------------------- #
@item(SETUP, "20 バイト以下の書き込みしかないうちは、通知を 10 バイトずつに分け、10 バイトの見出しを付ける",
      BLE + "_sendFragmentedNotify (_ble_fallback_payload_len)")
def split():
    with app("setup") as (d, page), Phone(d, page) as p:
        p.write(HANDSHAKE)
        p.heard(1)
        return p.packets == fragments(TOKEN, 10), [x.hex() for x in p.packets]


@item(SETUP, "通知の1つの長さは、これまででいちばん長い書き込みに合わせ、ちょうど入れば分けない",
      BLE + "_recordIncomingWritePayload, _sendFragmentedNotify")
def split_size():
    size = len(TOKEN)
    with app("setup") as (d, page), Phone(d, page) as p:
        got = []
        for length in (size - 1, size, 19):
            before = len(p.packets)
            p.write(HANDSHAKE.ljust(length))
            p.heard(len(p.texts) + 1)
            got.append(p.packets[before:])
        return got == [fragments(TOKEN, size - 11), [TOKEN], [TOKEN]], got


@item(SETUP, "その長さは、ほかの特性への書き込みでも伸び、つなぎ直しても残る",
      BLE + "_ble_dynamic_payload (static), _handle_ble_motion_write")
def split_shared():
    with app("setup") as (d, page):
        with Phone(d, page) as p:
            p.write(b" " * 100, MOTION)
            p.write(HANDSHAKE)
            p.heard(1)
            first = p.packets
        wait(page, .5)
        with Phone(d, page) as p:
            p.write(HANDSHAKE)
            p.heard(1)
            return first == [TOKEN] and p.packets == [TOKEN], (first, p.packets)


# -- 断片の受け取り -------------------------------------------------------------------- #
@item(SETUP, "分けて送る命令は全部で 2048 バイトまで受け、2049 は無視する",
      BLE + "BleFragmentAssembler::consume (STACKCHAN_MAX_JSON_LEN)")
def largest():
    with app("setup") as (d, page), Phone(d, page) as p:
        def fill(size):
            return b'{"data":"' + b"x" * (size - 30) + b'","cmd":"handshake"}'
        sizes = len(fill(2049)) - 2049  # 前後の文字の長さを合わせる
        long, fits = fill(2049 - sizes), fill(2048 - sizes)
        got = []
        for data in (long, fits):
            for part in fragments(data, 502):
                p.write(part)
            got.append(p.heard(len(got), timeout=1, quiet=.6))
        return (len(long), len(fits)) == (2049, 2048) and got == [[], [TOKEN]], (len(long), len(fits), got)


@item(SETUP, "断片の途中に普通の命令、見出しだけの 10 バイト、空の書き込みが入ると、それまでの断片を捨てる",
      BLE + "BleFragmentAssembler::isFragmentFrame, consume")
def interrupted():
    a, b = fragments(HANDSHAKE, 10)
    with app("setup") as (d, page), Phone(d, page) as p:
        got = []
        for between in ([STATUS], [a[:10]], [b""], []):
            for data in (a, *between, b):
                p.write(data)
            wait(page, .5)
            got.append(len(p.texts))
        return got == [1, 1, 1, 2] and p.texts == [DISCONNECTED, TOKEN], (got, p.texts)


@item(SETUP, "断片のつなぎ途中は、切れてつなぎ直しても残る", BLE + "_config_assembler (static)")
def fragment_survives():
    a, b = fragments(HANDSHAKE, 10)
    with app("setup") as (d, page):
        with Phone(d, page) as p:
            p.write(a)
        wait(page, .5)
        with Phone(d, page) as p:
            p.write(b)
            got = p.heard(1, timeout=3)
            return got == [TOKEN], got


@item(SETUP, "断片は、多すぎる個数の申告、同じ番号の繰り返し、違う版を捨て、0 番の送り直しは受ける",
      BLE + "BleFragmentAssembler::consume")
def bad_fragments():
    a, b, c = fragments(HANDSHAKE, 7)
    more = [x[:6] + b"\x00\x04" + x[8:] for x in (a, b, c)]  # 3つで足りるのに4つと申告する
    other = [x[:3] + b"\x02" + x[4:] for x in (a, b, c)]
    with app("setup") as (d, page), Phone(d, page) as p:
        got = []
        for parts in (more, [a, b, b, c], other, [a, b, a, b, c]):
            for data in parts:
                p.write(data)
            wait(page, .5)
            got.append(len(p.texts))
        return got == [0, 0, 0, 1] and p.texts == [TOKEN], (got, p.texts)


@item(SETUP, "続けて届いた命令は、50 ミリ秒ごとに1つずつ、届いた順に処理する",
      BLE + "AppConfigServerWorker::onRunning, WifiConfigServer::update")
def one_by_one():
    with app("setup") as (d, page), Phone(d, page) as p:
        wait(page, .3)
        for data in [HANDSHAKE, STATUS] * 8:
            p.send("write", value=base64.b64encode(data).decode())
        got = p.heard(16)
        seconds = p.times[-1] - p.times[0]
        return got == [TOKEN, DISCONNECTED] * 8 and .65 <= seconds <= 2, (len(got), seconds)


# -- 画面 ---------------------------------------------------------------------------- #
@item(SETUP, "つながると ID を消して「Ready to Configure ~」と出し続け、4 秒だけうれしい顔になる",
      SCREEN + "State::AppConnected, timed.h TimedEmotionModifier")
def connected_face():
    with app("setup") as (d, page):
        until(lambda: page.state["setup_id"])
        with Phone(d, page):
            start = ready(page, 0)
            wait(page, 8, start)
            hidden = page.state["setup_id"] is None
            faces, words = runs(page, expression, start + .1), runs(page, bubble, start)
        ok = [r[0] for r in faces] == ["happy", "neutral"] and close(faces[1][1] - start, 4)
        return ok and hidden and [r[0] for r in words] == [READY], (hidden, faces, words)


@item(SETUP, "つながると 2 秒間、0.18 秒ごとに口を開け (40〜80) 閉じ (0〜20) し、最後は 0 にする",
      SCREEN + "State::AppConnected, speaking.h")
def connected_mouth():
    with app("setup") as (d, page):
        wait(page, .5)
        with Phone(d, page):
            start = ready(page, 0)
            wait(page, 3, start)
            steps = runs(page, mouth, start)
        moving = [r for r in steps if r[1] - start < 1.95]
        lengths = sorted(r[2] - r[1] for r in moving[1:-1])
        turns = all((40 <= r[0] <= 80) if i % 2 else (0 <= r[0] <= 20) for i, r in enumerate(moving))
        rest = [mouth(f) for f in list(page.frames) if f["t"] > start + 2.2]
        ok = turns and 8 <= len(moving) <= 12 and .16 <= lengths[len(lengths) // 2] <= .23
        return ok and rest and not any(rest), (steps, rest[:3])


@item(SETUP, "失敗すると、吹き出しは「Connect Failed. Try again?」を 6 秒出して空に、悲しい顔は 4 秒、口は 3 秒",
      SCREEN + "AppConfigEvent::WifiConnectFailed, timed.h, speaking.h")
def failed_face():
    with app("setup") as (d, page), Phone(d, page) as p:
        start = ready(page, 0)
        wait(page, 4.5, start)
        asked = now(page)
        p.write(wifi("none"))
        at = failed(page, asked)
        wait(page, 8, at)
        words, faces = runs(page, bubble, asked), runs(page, expression, asked)
        mouths = [(f["t"] - at, mouth(f)) for f in list(page.frames)]
        ok = [r[0] for r in words] == [READY, "Verifying...", FAILED, ""] and close(words[3][1] - at, 6)
        ok = ok and [r[0] for r in faces] == ["neutral", "sad", "neutral"] and close(faces[2][1] - at, 4)
        ok = ok and any(w >= 40 for t, w in mouths if 2.2 < t < 2.95) and not any(w for t, w in mouths if t > 3.25)
        return ok, (words, faces)


@item(SETUP, "うれしい顔の間に失敗すると、悲しい顔は途中で終わり、その後うれしい顔に戻ったままになる",
      "timed.h TimedEmotionModifier (_prev_emotion)")
def overlap():
    with app("setup") as (d, page), Phone(d, page) as p:
        start = ready(page, 0)
        wait(page, 1, start)
        p.write(wifi(""))
        at = failed(page, start)
        wait(page, 8, at)
        faces = runs(page, expression, start + .1)
        ok = [r[0] for r in faces] == ["happy", "sad", "neutral", "happy"]
        return ok and close(faces[2][1] - start, 4) and close(faces[3][1] - at, 4), (at - start, faces)


@item(SETUP, "3 秒おいて2回失敗すると、2回目の吹き出しは1回目の終わりで消え、悲しい顔が残ったままになる",
      "timed.h TimedSpeechModifier, TimedEmotionModifier")
def twice():
    with app("setup") as (d, page), Phone(d, page) as p:
        start = ready(page, 0)
        wait(page, 4.5, start)
        p.write(wifi(""))
        first = failed(page, start)
        wait(page, 3, first)
        p.write(wifi("x" * 33))
        p.heard(4)
        second = p.times[3]  # 吹き出しは、この通知のすぐ後に出る
        wait(page, 8, second)
        faces, words = runs(page, expression, first + .1), runs(page, bubble, second + .1)
        ok = [r[0] for r in words] == [FAILED, ""] and close(words[1][1] - first, 6)
        ok = ok and [r[0] for r in faces] == ["sad", "neutral", "sad"]
        return ok and close(faces[1][1] - first, 4) and close(faces[2][1] - second, 4), (first, second, words, faces)


# -- 切断とつなぎ直し ------------------------------------------------------------------ #
@item(SETUP, "切れると ID の画面に戻って吹き出しを消し、ハートを 0.5 秒ごとに 150 と 200 に傾けて 3 秒出す",
      SCREEN + "State::WaitAppConnection, cleanup_ui, heart.cpp")
def disconnected():
    with app("setup") as (d, page):
        with Phone(d, page):
            wait(page, 4.5, ready(page, 0))
            cut = now(page)
        until(lambda: page.state["setup_id"])
        wait(page, 4.5, cut)
        hearts = runs(page, heart, cut)
        if hearts[0][0] is None:
            hearts = hearts[1:]
        steps = [r[2] - r[1] for r in hearts[:-1]]
        ok = [r[0] for r in hearts] == [150, 200] * 3 + [None] and all(close(s, .5, .12) for s in steps)
        return ok and close(sum(steps), 3) and d.status().speech_text == "", (hearts, d.status().speech_text)


@item(SETUP, "ハートの間につながると、ハートは消えず、顔の上に残りの時間だけ出る",
      SCREEN + "State::AppConnected (clearDecorators を呼ばない), heart.cpp")
def heart_stays():
    with app("setup") as (d, page):
        with Phone(d, page):
            wait(page, 4.5, ready(page, 0))
            cut = now(page)
        wait(page, 1, cut)
        with Phone(d, page):
            again = ready(page, cut + .5)
            wait(page, 5, cut)
            hearts = [f["t"] for f in list(page.frames) if f["t"] >= cut and heart(f) is not None]
            over = [heart(f) for f in list(page.frames) if again + .1 <= f["t"] <= cut + 2.7]
            ok = page.state["setup_id"] is None and over and None not in over
            return ok and close(hearts[-1] - hearts[0], 3), (again - cut, hearts[0] - cut, hearts[-1] - cut)


@item(SETUP, "うれしい顔の間に切れてつなぎ直すと、4 秒たっても、うれしい顔のまま戻らない",
      SCREEN + "cleanup_ui (clearModifiers), timed.h TimedEmotionModifier (_prev_emotion)")
def happy_stays():
    with app("setup") as (d, page):
        with Phone(d, page):
            wait(page, 1, ready(page, 0))
            cut = now(page)
        wait(page, .7, cut)
        with Phone(d, page):
            again = ready(page, cut + .4)
            wait(page, 6, again)
            faces = runs(page, expression, again + .1)
            return [r[0] for r in faces] == ["happy"], faces


@item(SETUP, "呼吸で動いた顔のずれは切れても戻らず、つなぎ直した後の呼吸はそのずれの上で動く",
      "breath.h apply_relative_offset, connectivity.cpp cleanup_ui (clearModifiers)")
def breath():
    def heights(start, end):
        return [f["avatar"]["left_eye"]["y"] for f in list(page.frames) if start <= f["t"] <= end]
    with app("setup") as (d, page):
        with Phone(d, page):
            start = ready(page, 0)
            wait(page, 2.1, start)
            cut = now(page)
            first = heights(start, cut)
        wait(page, .8, cut)
        with Phone(d, page):
            again = ready(page, cut + .5)
            wait(page, 7.5, again)
            begin, second = heights(again, again + .4), heights(again, again + 7.5)
        ok = first[0] == 0 and 13 <= first[-1] <= 16 and set(begin) == {first[-1]}
        return ok and max(second) >= first[-1] + 13 and -3 <= min(second) <= 3, (first[-1], begin[:1], sorted(set(second)))


@item(SETUP, "試みの途中で切れても Wi-Fi にはつながるが、画面は待ったままで再起動せず、つなぎ直すと接続ずみと答える",
      SCREEN + "State::WaitAppConnection (AppConnected だけを見る), hal_ble.cpp update")
def cut_while_trying():
    with app("setup", wifi_networks=HOME) as (d, page):
        with Phone(d, page) as p:
            p.write(wifi())
            until(lambda: p.texts)
        until(lambda: d.status().wifi_ssid == "home", 15)
        joined = now(page)
        wait(page, 6)
        words = {bubble(f) for f in list(page.frames) if f["t"] >= joined}
        shown = page.state["setup_id"]
        with Phone(d, page) as p:
            ready(page, joined)
            p.write(STATUS)
            got = p.heard(1, quiet=1)
            return words == {""} and bool(shown) and got == [CONNECTED], (words, shown, got, d.status().speech_text)


# -- つながった後 ---------------------------------------------------------------------- #
@item(SETUP, "成功すると「Done!  Reboot in 3s.」からすぐ始めて1秒ずつ 0 まで数え、うれしい顔のまま、口は 1.5 秒",
      SCREEN + "State::Done")
def done():
    with app("setup", wifi_networks=HOME) as (d, page), Phone(d, page) as p:
        ready(page, 0)
        p.write(wifi())
        until(lambda: p.closed_at is not None, 30)
        words = [r for r in runs(page, bubble, 0) if r[0].startswith("Done!")]
        start, last = words[0][1], words[-1][1]
        during = [f for f in list(page.frames) if start + .05 <= f["t"] <= last + .8]
        ok = [r[0] for r in words] == [f"Done!  Reboot in {n}s." for n in (3, 2, 1, 0)]
        ok = ok and close(start, p.times[1], .3) and all(close(b[1] - a[1], 1.02, .12) for a, b in zip(words, words[1:]))
        ok = ok and {expression(f) for f in during} == {"happy"}
        ok = ok and any(mouth(f) >= 40 for f in during) and not any(mouth(f) for f in during if f["t"] > start + 1.7)
        return ok, (words, p.times, {expression(f) for f in during})


@item(SETUP, "数えている間に切れてつなぎ直しても数え続け、約 4 秒で再起動して BLE が切れ、もうつながらない",
      SCREEN + "State::Done (イベントを見ない), GetHAL().reboot")
def reboot():
    with app("setup", wifi_networks=HOME) as (d, page):
        with Phone(d, page) as p:
            ready(page, 0)
            p.write(wifi())
            until(lambda: bubble(page.frames[-1]).startswith("Done!"), 15)
        cut = now(page)
        wait(page, .6)
        with Phone(d, page) as p:
            until(lambda: p.closed_at is not None, 15)
            ended = p.closed_at
        words = runs(page, bubble, 0)
        start = next(r[1] for r in words if r[0].startswith("Done!"))
        after = {bubble(f) for f in list(page.frames) if cut <= f["t"] <= start + 3.9}
        time.sleep(.3)
        try:
            Phone(d, page).ws.close()
            again = "つながった"
        except Exception:
            again = "つながらない"
        ok = all(w.startswith("Done!") for w in after) and close(ended - start, 4.25, .45)
        return ok and again == "つながらない", (after, ended - start, again)


@item(SETUP, "数えている間も命令に答え、新しい setWifi が失敗すれば状態は失敗に変わるが、画面は数え続ける",
      BLE + "handle_set_wifi, wifi_station.cc AddAuth, fail, connectivity.cpp State::Done")
def set_while_done():
    with app("setup", wifi_networks=HOME) as (d, page), Phone(d, page) as p:
        ready(page, 0)
        p.write(wifi())
        p.heard(2, quiet=.1)
        p.write(STATUS)
        p.heard(3, quiet=.05)
        p.write(wifi(""))
        p.heard(5, quiet=.05)
        p.write(STATUS)
        p.heard(6, quiet=.05)
        got = list(p.texts)
        until(lambda: p.closed_at is not None, 30)
        words = [r[0] for r in runs(page, bubble, p.times[1] + .2) if r[1] < p.closed_at - .1]
        bad = failure(*BAD_SSID)
        ok = got == [CONNECTING, CONNECTED, CONNECTED, CONNECTING, bad, bad]
        return ok and words == [f"Done!  Reboot in {n}s." for n in (3, 2, 1, 0)], ([x.decode() for x in got], words)


if __name__ == "__main__":
    main(ITEMS)
