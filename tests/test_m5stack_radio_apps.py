"""The product's wireless apps as a phone or a remote control meets them, on a simulated
clock. Expected: hal_ble.cpp, gatt_svr.c, connectivity.cpp, wifi_station.cc,
app_espnow_ctrl.cpp and app_dance.cpp of the firmware."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Awaitable, Callable

import pytest
from starlette.websockets import WebSocket
from virtual_time import run

from stackchan_sim.web import contract
from stackchan_sim.web.m5stack_apps import create_app
from stackchan_sim.web.m5stack_control import ints
from stackchan_sim.web.m5stack_radio import (
    AVATAR,
    BATTERY,
    CONFIG,
    MOTION,
    RGB,
    DanceApp,
    EspNowApp,
    Fragments,
    RadioApp,
)
from stackchan_sim.web.m5stack_setup import SetupApp
from stackchan_sim.web.simloop import SimLoop

HOME = ("home", "secret")


async def _ignore(_message: dict) -> None:
    pass


def _sim() -> SimLoop:
    return SimLoop(_ignore, profile="m5stack")


@pytest.fixture
def sim() -> SimLoop:
    return _sim()


def _use(sim: SimLoop, app: RadioApp, scenario: Callable[[], Awaitable[None]]) -> None:
    async def main() -> None:
        tasks = [asyncio.create_task(part.run()) for part in (sim, app)]
        await asyncio.sleep(0.02)
        try:
            await scenario()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    run(main())


class Station:
    """The other end of a WebSocket of the app."""

    def __init__(self, serve: Callable[..., Awaitable[None]], *args) -> None:
        self._inbox: asyncio.Queue[dict] = asyncio.Queue()
        self._inbox.put_nowait({"type": "websocket.connect"})
        self.got: list = []  # and not taken yet
        self.closed: int | None = None
        scope = {"type": "websocket", "headers": [], "path": "/", "query_string": b""}
        ws = WebSocket(scope, self._inbox.get, self._send)
        self.served = asyncio.create_task(serve(ws, *args))

    async def _send(self, message: dict) -> None:
        if message["type"] == "websocket.close":
            self.closed = message["code"]
            self.leave()
        elif "text" in message:
            self.got.append(json.loads(message["text"]))
        elif "bytes" in message:
            self.got.append(message["bytes"])

    def send(self, message: str | bytes) -> None:
        kind = "bytes" if isinstance(message, bytes) else "text"
        self._inbox.put_nowait({"type": "websocket.receive", kind: message})

    def leave(self) -> None:
        self._inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})

    def take(self) -> list:
        got, self.got = self.got, []
        return got


class Phone(Station):
    async def ask(self, op: object, characteristic: object, value: bytes | None = None) -> dict:
        request = {"op": op, "characteristic": characteristic}
        if value is not None:
            request["value"] = base64.b64encode(value).decode()
        before = len(self.got)
        self.send(json.dumps(request))
        await asyncio.sleep(0)
        while len(self.got) == before:
            await asyncio.sleep(0.001)
        return self.got.pop(before)

    async def write(self, characteristic: str, value: bytes) -> int:
        return (await self.ask("write", characteristic, value))["status"]

    async def order(self, name: str, **more) -> None:
        """Send a command to the setup app."""
        assert await self.write(CONFIG, json.dumps({"cmd": name, **more}).encode()) == 0

    async def set_wifi(self, ssid: object, password: object, **more) -> None:
        await self.order("setWifi", data={"ssid": ssid, "password": password, **more})

    def told(self) -> list[dict]:
        """The contents of the notifications since the last call."""
        joined, told = Fragments(), []
        for message in self.take():
            assert (message["op"], message["characteristic"]) == ("notify", CONFIG)
            whole = joined.add(base64.b64decode(message["value"]))
            if whole is not None:
                content = json.loads(whole)
                assert content["cmd"] == "notifyState"
                told.append(content["data"])
        return told

    def states(self) -> list[str]:
        return [data.get("errorCode", data["state"]) for data in self.told()]


async def _phone(app, subscribe: bool = True) -> Phone:
    phone = Phone(app.serve)
    await asyncio.sleep(0.06)  # the robot notices it in its next tick
    phone.take()
    if subscribe:
        assert (await phone.ask("subscribe", CONFIG))["status"] == 0
    return phone


# -- opening an app ---------------------------------------------------------- #
OPTIONS = {"role": "sender", "channel": 3, "robot_id": 7, "networks": [HOME]}


@pytest.mark.parametrize(
    "name, kind", [("espnow", EspNowApp), ("dance", DanceApp), ("setup", SetupApp)]
)
def test_each_app_opens(sim, name, kind) -> None:
    assert name in contract.PRODUCT_APPS
    assert type(create_app(sim, name, **OPTIONS)) is kind


def test_an_unknown_app(sim) -> None:
    with pytest.raises(ValueError, match="unknown app: 'x'"):
        create_app(sim, "x", **OPTIONS)


def test_the_options_reach_the_apps(sim) -> None:
    async def scenario() -> None:
        listeners = [Station(sender.serve, channel) for channel in (1, 3)]
        await asyncio.sleep(0.12)
        assert listeners[0].take() == []
        assert {packet[0] for packet in listeners[1].take()} == {7}

    sender = create_app(sim, "espnow", **OPTIONS)
    _use(sim, sender, scenario)

    async def connect() -> None:
        phone = await _phone(setup)
        await phone.set_wifi(*HOME)
        await asyncio.sleep(2)
        assert phone.states() == ["wifiConnecting", "wifiConnected"]

    sim = _sim()
    setup = create_app(sim, "setup", **OPTIONS)
    _use(sim, setup, connect)


@pytest.mark.parametrize("app_class, alive", [(EspNowApp, True), (DanceApp, False)])
def test_what_an_app_does_to_the_face(sim, app_class, alive) -> None:
    async def scenario() -> None:
        assert (sim.agent_screen, sim.face_alive) == (False, alive)

    _use(sim, app_class(sim), scenario)
    assert (sim.agent_screen, sim.face_alive) == (True, False)


# -- ESP-NOW ----------------------------------------------------------------- #
def _packet(target: int, yaw: int, pitch: int, speed: int = 800, laser: int = 0) -> bytes:
    numbers = b"".join(v.to_bytes(2, "little", signed=True) for v in (yaw, pitch, speed))
    return bytes([target]) + numbers + bytes([laser])


def test_a_sender_tells_its_pose_every_50_ms(sim) -> None:
    app = EspNowApp(sim, contract.ESPNOW_SENDER, 1, 0)

    async def scenario() -> None:
        listener = Station(app.serve, 1)
        await asyncio.sleep(1.0)
        packets = listener.take()
        assert len(packets) == pytest.approx(20, abs=1)
        yaw, pitch = (int.from_bytes(packets[-1][i : i + 2], "little", signed=True) for i in (1, 3))
        assert abs(yaw) < 20
        assert packets[-1] == _packet(0, yaw, pitch)
        # It does not obey others, but they hear each other.
        other = Station(app.serve, 1)
        await asyncio.sleep(0)
        other.send(_packet(0, 900, 0, laser=1))
        await asyncio.sleep(0.02)
        assert _packet(0, 900, 0, laser=1) in listener.take()
        assert _packet(0, 900, 0, laser=1) not in other.take()
        assert (sim.laser, sim.traffic.entries) == (False, [])
        sim.reset()  # its clock begins again
        listener.take()
        await asyncio.sleep(1.0)
        assert len(listener.take()) == pytest.approx(20, abs=1)

    _use(sim, app, scenario)


@pytest.mark.parametrize(
    "packet, obeyed",
    [
        (_packet(5, 300, 200, laser=1), True),
        (_packet(0, 300, 200, laser=255), True),  # to everybody; any number switches it on
        (_packet(5, 300, 200, laser=1) + b"more", True),
        (_packet(6, 300, 200, laser=1), False),
        (_packet(5, 300, 200, laser=1)[:7], False),
    ],
)
def test_which_packets_a_receiver_obeys(sim, packet, obeyed) -> None:
    app = EspNowApp(sim, contract.ESPNOW_RECEIVER, 2, 5)

    async def scenario() -> None:
        wrong, right = Station(app.serve, 1), Station(app.serve, 2)
        wrong.send(packet)
        right.send(b"")
        await asyncio.sleep(0.12)
        assert (sim.laser, right.take(), sim.traffic.entries) == (False, [], [])
        right.send(packet)
        await asyncio.sleep(0.02)
        assert sim.laser is obeyed
        assert (sim.manual_pan != 0) is obeyed
        (entry,) = sim.traffic.entries
        assert (entry["title"], entry["ok"], entry["request"]) == (
            "ESP-NOW", obeyed, packet.hex(" ")
        )
        if obeyed:
            right.send(_packet(5, 300, 200, laser=0))
            await asyncio.sleep(0.02)
            assert not sim.laser

    _use(sim, app, scenario)


def _record_moves(sim: SimLoop, monkeypatch) -> list[bool]:
    """Whether each movement starts at the measured angle, without momentum."""
    synced, move = [], sim.move_head

    def record(*args, sync: bool, **more) -> None:
        synced.append(sync)
        move(*args, sync=sync, **more)

    monkeypatch.setattr(sim, "move_head", record)
    return synced


def test_packets_keep_the_momentum_of_the_head(sim, monkeypatch) -> None:
    app = EspNowApp(sim)
    synced = _record_moves(sim, monkeypatch)

    async def scenario() -> None:
        station = Station(app.serve, 1)
        for yaw in (100, 200):
            station.send(_packet(1, yaw, 0))
            await asyncio.sleep(3)
        assert synced == [False, False]

    _use(sim, app, scenario)


def test_a_station_that_left_is_not_sent_to(sim) -> None:
    app = EspNowApp(sim, contract.ESPNOW_SENDER)

    async def scenario() -> None:
        first, second = Station(app.serve, 1), Station(app.serve, 1)
        await asyncio.sleep(0.12)
        first.leave()
        await first.served
        first.take()
        second.take()
        await asyncio.sleep(0.12)
        assert (first.take(), len(second.take())) == ([], 2)

    _use(sim, app, scenario)


def test_a_station_whose_connection_breaks_does_not_stop_the_others(sim) -> None:
    app = EspNowApp(sim, contract.ESPNOW_SENDER)

    async def broken(message: dict) -> None:
        if message["type"] != "websocket.accept":
            raise RuntimeError("closed")

    async def scenario() -> None:
        first = Station(app.serve, 1)
        await asyncio.sleep(0.02)
        next(iter(app._stations))._send = broken
        second = Station(app.serve, 1)
        await asyncio.sleep(0.12)
        first.take()
        assert len(second.take()) >= 2

    _use(sim, app, scenario)


# -- Bluetooth --------------------------------------------------------------- #
@pytest.mark.parametrize("app_class, number", [(DanceApp, "e0"), (SetupApp, "ff")])
def test_what_the_robot_advertises(sim, app_class, number) -> None:
    app = app_class(sim)

    async def scenario() -> None:
        phone = Phone(app.serve)
        await asyncio.sleep(0.01)
        (first,) = phone.take()
        assert first == contract.ble_advertisement(
            "StackChan", [f"e2e5e5{number}-1234-5678-1234-56789abcdef0"], b"\xe5\x02" + bytes(6)
        )

    _use(sim, app, scenario)


def test_one_phone_at_a_time(sim) -> None:
    app = DanceApp(sim)

    async def scenario() -> None:
        first, second = Phone(app.serve), Phone(app.serve)
        await second.served
        assert (second.closed, second.got, first.closed) == (1013, [], None)
        first.leave()
        await first.served
        third = await _phone(app)
        assert third.closed is None

    _use(sim, app, scenario)


@pytest.mark.parametrize("message", [b"{}", "{", "[" * 100_000])
def test_messages_that_cannot_be_read_end_the_connection(sim, message) -> None:
    app = DanceApp(sim)

    async def scenario() -> None:
        phone = await _phone(app)
        phone.send(message)
        await phone.served
        assert phone.closed == 1003
        assert (await _phone(app)).closed is None

    _use(sim, app, scenario)


def test_reading_and_writing(sim) -> None:
    app = DanceApp(sim)

    async def scenario() -> None:
        phone = await _phone(app, subscribe=False)

        async def read(name: str) -> tuple[int, bytes | None]:
            answer = await phone.ask("read", name)
            value = answer.get("value")
            return answer["status"], None if value is None else base64.b64decode(value)

        for name in (MOTION, AVATAR, CONFIG, RGB):
            assert await read(name) == (0, b"{}")
            for value in (b"", b"x", b"y" * 512):
                assert await phone.write(name, value) == 0
                assert await read(name) == (0, value)
            assert await phone.write(name, b"z" * 513) == 0x0D
            assert await read(name) == (0, b"y" * 512)
        assert await read(BATTERY) == (0, bytes([96]))
        assert await phone.write(BATTERY, b"\x05") == 0x03
        unknown = MOTION.replace("e1", "e9")
        assert await read(unknown) == (0x0A, None)
        assert await phone.write(unknown, b"") == 0x0A
        for op in ("subscribe", "unsubscribe"):
            assert (await phone.ask(op, unknown))["status"] == 0x0A
            assert (await phone.ask(op, BATTERY))["status"] == 0
        titles = [entry["title"] for entry in sim.traffic.entries if not entry["ok"]]
        assert titles[-2:] == ["BLE Battery", f"BLE {unknown}"]

    _use(sim, app, scenario)


@pytest.mark.parametrize("value", ["e30=!", "e30", 5, None, "é"])
def test_a_value_that_is_not_base64(sim, value) -> None:
    app = DanceApp(sim)

    async def scenario() -> None:
        phone = await _phone(app)
        phone.send(json.dumps({"op": "write", "characteristic": RGB, "value": value}))
        await asyncio.sleep(0.01)
        assert phone.take() == [contract.ble_error("value は base64 の文字列にしてください")]

    _use(sim, app, scenario)


def _fragment(index: int, count: int, total: int, data: bytes) -> bytes:
    numbers = b"".join(value.to_bytes(2, "big") for value in (index, count, total))
    return b"\xaa\x55\xc3\x01" + numbers + data


@pytest.mark.parametrize(
    "parts",
    [
        [(0, 3, 6, b"ab"), (1, 2, 4, b"cd")],  # of another message
        [(0, 3, 6, b"ab"), (2, 3, 6, b"cd"), (1, 3, 6, b"ef")],  # in the wrong order
        [(0, 2, 9, b"ab"), (1, 2, 9, b"cd")],  # too short in all
        [(0, 2, 3, b"ab"), (1, 2, 3, b"cd")],  # too long
        [(0, 1, 2049, b"x" * 2049)],
    ],
)
def test_parts_that_make_no_message(parts) -> None:
    joined = Fragments()
    assert [joined.add(_fragment(*part)) for part in parts] == [None] * len(parts)


def test_parts_at_the_limits() -> None:
    assert Fragments().add(_fragment(0, 1, 2048, b"x" * 2048)) == b"x" * 2048
    assert Fragments().add(_fragment(0, 1, 1, b"")) == _fragment(0, 1, 1, b"")  # only a header


def test_the_next_phone_can_finish_a_message(sim) -> None:
    """The device keeps the parts when a phone leaves."""
    app = DanceApp(sim)
    first, *others = Fragments.split(b'{"yawServo":{"angle":300}}', 15)
    assert others

    async def scenario() -> None:
        phone = await _phone(app)
        await phone.write(MOTION, first)
        phone.leave()
        await phone.served
        phone = await _phone(app)
        assert sim._motion.yaw.goal != 300
        for part in others:
            await phone.write(MOTION, part)
        assert sim._motion.yaw.goal == 300

    _use(sim, app, scenario)


@pytest.mark.parametrize("given, seconds", [(-1, 0.0), (1e300, 1e6), ("1", None), (True, None)])
def test_how_long_the_colour_takes(sim, monkeypatch, given, seconds) -> None:
    app, fades = DanceApp(sim), []
    monkeypatch.setattr(sim, "set_led_fade", lambda side, time: fades.append((side, time)))

    async def scenario() -> None:
        phone = await _phone(app)
        await phone.write(RGB, json.dumps({"leftRgbDuration": given}).encode())
        assert fades == ([] if seconds is None else [(0, seconds)])

    _use(sim, app, scenario)


@pytest.mark.parametrize("value, yaw, pitch", [(32767, 1280, 870), (-32768, -1280, 30)])
def test_a_packet_at_its_limits(sim, value, yaw, pitch) -> None:
    app = EspNowApp(sim)

    async def scenario() -> None:
        station = Station(app.serve, 1)
        station.send(_packet(1, value, value, value))
        await asyncio.sleep(0.05)
        assert (sim._motion.yaw.goal, sim._motion.pitch.goal) == (yaw, pitch)

    _use(sim, app, scenario)


def test_a_phone_that_leaves_right_after_the_settings() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        await phone.set_wifi(*HOME)
        phone.leave()
        await phone.served
        await asyncio.sleep(0.2)
        assert (sim.speech_text, sim.setup_id) == ("Verifying...", None)
        await asyncio.sleep(3)
        assert sim.wifi_ssid == "home"

    _setup(scenario)


def test_movements_that_follow_soon_keep_the_momentum(sim, monkeypatch) -> None:
    app = DanceApp(sim)
    synced = _record_moves(sim, monkeypatch)

    async def scenario() -> None:
        phone = await _phone(app)
        for message, pause in (
            (b'{"yawServo":{"angle":100}}', 1.9),
            (b"{", 1.9),  # counts too
            (b'{"yawServo":{"angle":200}}', 2.1),
            (b'{"yawServo":{"angle":300}}', 1.1),
        ):
            await phone.write(MOTION, message)
            await asyncio.sleep(pause)
        assert synced == [True, False, True]
        await phone.write(AVATAR, b"{}")  # does not count
        await asyncio.sleep(1.1)
        await phone.write(MOTION, b'{"yawServo":{"angle":100}}')
        assert synced[3:] == [True]

    _use(sim, app, scenario)


def test_the_dance_app_obeys(sim, server_log) -> None:
    app = DanceApp(sim)

    async def scenario() -> None:
        phone, before = await _phone(app), sim.manual_tilt
        await phone.write(CONFIG, b'{"cmd":"handshake"}')  # of the setup app
        await phone.write(MOTION, b'{"yawServo":{"rotate":')
        assert "JSON を読めませんでした (Motion)" in server_log.text
        await phone.write(MOTION, b"[" * 11 + b"]" * 11)
        for name in (MOTION, AVATAR, RGB):
            for content in (b"5", b"[]", b'{"yawServo":5,"mouth":5,"leftRgbColor":5}'):
                assert await phone.write(name, content) == 0
        assert (sim.manual_pan, sim.manual_tilt) == (0, before)
        for part in Fragments.split(b'{"rightRgbColor":"#ff0000","rightRgbDuration":0}', 20):
            await phone.write(RGB, part)
        await asyncio.sleep(0.5)
        assert sim.status().leds[-1] == [255, 0, 0]
        await phone.write(MOTION, b'{"pitchServo":{"angle":300}}')
        assert sim.manual_tilt != before
        assert phone.take() == []

    _use(sim, app, scenario)


def test_which_numbers_are_integers_for_the_device() -> None:
    values = {"a": -(2**31), "b": 2**31 - 1, "c": -(2**31) - 1, "d": 2**31, "e": 1.0, "f": True}
    assert ints(values, *"abcdefg") == {"a": -(2**31), "b": 2**31 - 1}
    assert ints([1], "a") == {}


# -- Wi-Fi setup -------------------------------------------------------------- #
def _setup(scenario: Callable[[SimLoop, SetupApp], Awaitable[None]], *networks) -> SimLoop:
    sim = _sim()
    app = SetupApp(sim, networks or [HOME])
    _use(sim, app, lambda: scenario(sim, app))
    return sim


def _face(sim: SimLoop) -> tuple[str, str, bool]:
    return contract.EXPRESSION_BY_INDEX[sim.expression], sim.speech_text, sim.avatar.talkers > 0


def _decorations(sim: SimLoop) -> dict:
    return sim.avatar.frame(sim.t, False)["decorations"]


def test_the_id_with_a_heart_for_three_seconds() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        for _ in range(2):  # at first, and after a phone has left
            assert (sim.setup_id, sim.avatar.talkers) == ("000000000000", 0)
            await asyncio.sleep(2.8)
            assert _decorations(sim)["heart"] is not None
            assert _decorations(sim)["blush"] is False
            await asyncio.sleep(0.3)
            assert _decorations(sim)["heart"] is None
            phone = await _phone(app)
            phone.leave()
            await asyncio.sleep(0.06)

    sim = _setup(scenario)
    assert sim.setup_id is None  # the app was closed
    sim.reset()
    assert sim.setup_id is None


def test_the_setup_from_the_id_to_the_restart() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        assert (sim.setup_id, sim.face_alive) == ("000000000000", False)
        phone = await _phone(app)
        assert (sim.setup_id, sim.face_alive) == (None, True)
        assert _face(sim) == ("happy", "Ready to Configure ~", True)
        first_avatar = sim.avatar
        await asyncio.sleep(1.8)
        assert _face(sim) == ("happy", "Ready to Configure ~", True)
        await asyncio.sleep(0.3)
        assert _face(sim) == ("happy", "Ready to Configure ~", False)
        await asyncio.sleep(1.7)
        assert _face(sim) == ("happy", "Ready to Configure ~", False)
        await asyncio.sleep(0.3)
        assert _face(sim) == ("neutral", "Ready to Configure ~", False)
        await phone.order("getWifiStatus")
        await asyncio.sleep(0.06)
        assert phone.told() == [{"type": 3, "state": "wifiDisconnected"}]
        await phone.set_wifi(*HOME)
        await asyncio.sleep(0.06)
        assert phone.told() == [{"type": 0, "state": "wifiConnecting"}]
        assert (_face(sim), sim.wifi_ssid) == (("neutral", "Verifying...", True), "")
        await phone.order("getWifiStatus")
        await asyncio.sleep(0.06)
        assert phone.states() == ["wifiConnecting"]
        await asyncio.sleep(1.0)
        assert phone.told() == [{"type": 1, "state": "wifiConnected"}]
        assert sim.wifi_ssid == "home"
        assert _face(sim) == ("happy", "Done!  Reboot in 3s.", True)
        assert not sim.face_alive
        await phone.order("getWifiStatus")
        for left in (2, 1, 0):
            await asyncio.sleep(1.0)
            assert _face(sim) == ("happy", f"Done!  Reboot in {left}s.", left == 2)
        assert phone.states() == ["wifiConnected"]
        assert phone.closed is None
        await asyncio.sleep(1.0)
        assert phone.closed == 1012
        assert (_face(sim), sim.setup_id) == (("neutral", "", False), None)
        assert sim.avatar is not first_avatar
        await phone.served
        late = Phone(app.serve)
        await late.served
        assert late.closed == 1013

    sim = _setup(scenario)
    assert sim.wifi_ssid == "home"


def test_a_failure_is_shown_and_can_be_asked_for_again() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        await asyncio.sleep(5)
        await phone.set_wifi("home", "wrong")
        await asyncio.sleep(3)
        first, failure = phone.told()
        assert first["state"] == "wifiConnecting"
        assert failure == {
            "type": 2,
            "state": "wifiConnectFailed",
            "errorCode": "handshake_failed",
            "errorMessage": "Wi-Fi password verification/handshake failed. Check the password "
            "and signal strength.",
            "reason": 15,
            "sdkError": 0,
            "ssid": "home",
        }
        text = "Connect Failed. Try again?"
        assert _face(sim) == ("sad", text, True)
        await phone.order("getWifiStatus")  # it failed about 1 s ago
        await asyncio.sleep(1.8)
        assert phone.told() == [failure]
        assert _face(sim) == ("sad", text, True)
        await asyncio.sleep(0.5)
        assert _face(sim) == ("sad", text, False)
        await asyncio.sleep(1)
        assert _face(sim) == ("neutral", text, False)
        await asyncio.sleep(1.4)
        assert _face(sim) == ("neutral", text, False)
        await asyncio.sleep(0.6)
        assert _face(sim) == ("neutral", "", False)
        await phone.set_wifi(*HOME)
        await asyncio.sleep(1.2)
        assert phone.states() == ["wifiConnecting", "wifiConnected"]

    _setup(scenario)


def test_the_mouth_moves_until_the_last_reason_for_it_ends() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        await phone.set_wifi("x", "")
        while "ap_not_found" not in phone.states():
            await asyncio.sleep(0.01)
        await phone.set_wifi("slow", "")
        await asyncio.sleep(2.8)
        assert _face(sim)[1:] == ("Verifying...", True)  # 3 s from the failure on
        await asyncio.sleep(0.4)
        assert _face(sim)[1:] == ("Verifying...", False)
        await phone.set_wifi("slow", "")
        await asyncio.sleep(0.1)
        assert phone.states()[-1] == "busy"
        assert _face(sim)[2] is False

    _setup(scenario, ("slow", "", "silent"))


def test_success_soon_after_a_failure() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        await phone.set_wifi("x", "")
        while "ap_not_found" not in phone.states():
            await asyncio.sleep(0.01)
        await phone.set_wifi(*HOME)
        while "wifiConnected" not in phone.states():
            await asyncio.sleep(0.01)
        await asyncio.sleep(1.7)
        assert _face(sim) == ("happy", "Done!  Reboot in 2s.", False)

    _setup(scenario)


def test_a_failure_after_the_phone_has_left() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        await asyncio.sleep(5)
        await phone.set_wifi("x", "")
        await asyncio.sleep(0.1)
        phone.leave()
        await asyncio.sleep(3)
        assert (sim.setup_id, _face(sim)) == ("000000000000", ("neutral", "", False))
        phone = await _phone(app)
        await phone.order("getWifiStatus")
        await asyncio.sleep(0.06)
        assert phone.states() == ["ap_not_found"]

    _setup(scenario)


def test_other_settings_while_the_robot_counts() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        await phone.set_wifi(*HOME)
        await asyncio.sleep(1.2)
        await phone.set_wifi(*HOME)
        await asyncio.sleep(0.1)
        assert sim.wifi_ssid == ""  # not connected for a moment
        await asyncio.sleep(1.2)
        assert (sim.wifi_ssid, sim.speech_text) == ("home", "Done!  Reboot in 2s.")
        assert phone.states() == ["wifiConnecting", "wifiConnected"] * 2

    _setup(scenario)


@pytest.mark.parametrize(
    "data",
    [None, [], "x", {}, {"ssid": "home"}, {"password": ""}, {"ssid": 5, "password": ""},
     {"ssid": "home", "password": None}],
)
def test_settings_in_the_wrong_form(data) -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        before = _face(sim)
        await phone.order("setWifi", data=data)
        await phone.order("getWifiStatus")
        await asyncio.sleep(0.11)
        failure, status = phone.told()
        assert (failure["errorCode"], failure["ssid"], failure["reason"]) == (
            "invalid_configuration", "", 0
        )
        assert status["state"] == "wifiDisconnected"
        assert _face(sim) == before

    _setup(scenario)


def test_while_it_connects_it_takes_no_other_settings() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        await phone.set_wifi(*HOME)
        await phone.set_wifi("other", None)
        await asyncio.sleep(2)
        connecting, busy, connected = phone.told()
        assert (busy["errorCode"], busy["ssid"]) == ("busy", "")
        assert connected["state"] == "wifiConnected"

    _setup(scenario)


@pytest.mark.parametrize(
    "more, code",
    [
        ({}, "ap_not_found"),
        ({"frequency": 4900}, "not_2g4"),
        ({"frequency": 4899}, "ap_not_found"),
        ({"frequency": 5180.0}, "ap_not_found"),
        ({"frequency": "5180"}, "ap_not_found"),
        ({"frequency": True, "currentNetwork": True}, "ap_not_found"),
    ],
)
def test_the_hint_of_the_phone(more, code) -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        await phone.set_wifi("x", "", **more)
        await asyncio.sleep(3)
        _, failure = phone.told()
        assert (failure["errorCode"], failure["reason"], failure["ssid"]) == (code, 201, "x")

    _setup(scenario)


@pytest.mark.parametrize(
    "fault, more, code",
    [
        ("silent", {}, "connection_timeout"),
        ("silent", {"frequency": 5180}, "not_2g4"),
        ("no_dhcp", {"frequency": 5180}, "dhcp_timeout"),
    ],
)
def test_after_30_seconds_it_gives_up(fault, more, code) -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        await phone.set_wifi("home", "", **more)
        await asyncio.sleep(29.9)
        assert phone.states() == ["wifiConnecting"]
        await asyncio.sleep(0.3)
        (failure,) = phone.told()
        assert (failure["errorCode"], failure["reason"]) == (code, 0)

    _setup(scenario, ("home", "", fault))


@pytest.mark.parametrize(
    "ssid, password, code",
    [
        ("", "", "invalid_ssid"),
        ("a\0b", "", "invalid_ssid"),
        ("x" * 33, "y" * 65, "invalid_ssid"),
        ("home", "a\0b", "invalid_password"),
        ("x" * 32, "y" * 64, "ap_not_found"),
    ],
)
def test_names_and_passwords_that_cannot_be(ssid, password, code) -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        await phone.set_wifi(ssid, password)
        await asyncio.sleep(3)
        connecting, failure = phone.told()
        assert connecting["state"] == "wifiConnecting"
        assert (failure["errorCode"], failure["ssid"]) == (code, ssid)

    _setup(scenario)


@pytest.mark.parametrize(
    "message",
    [b"", b"{", b"[]", b"5", b"\0{}", b'{"cmd":5}', b'{"cmd":"Handshake"}', b"[" * 11 + b"]" * 11],
)
def test_commands_that_are_none_get_no_answer(message) -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        assert await phone.write(CONFIG, message) == 0
        await phone.write(MOTION, b'{"yawServo":{"angle":300}}')  # nobody listens to it
        await phone.write(MOTION, b'{"cmd":"handshake"}')
        await phone.order("handshake", data={"x": 1})
        await asyncio.sleep(0.2)
        assert phone.told() == [{"type": 4, "state": "hi-stack-chan"}]
        assert sim.manual_pan == 0

    _setup(scenario)


def test_one_command_every_50_ms() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        await phone.write(CONFIG, b" " * 100)
        for name in ("handshake", "getWifiStatus") * 3:
            await phone.order(name)
        started, got = sim.t, []
        while len(got) < 6:
            assert sim.t - started < 1
            await asyncio.sleep(0.001)
            got += [(sim.t - started, state) for state in phone.states()]
        assert [state for _, state in got] == ["hi-stack-chan", "wifiDisconnected"] * 3
        assert got[-1][0] - got[0][0] == pytest.approx(0.25, abs=0.03)

    _setup(scenario)


def test_the_length_of_a_notification() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        whole = b'{"cmd":"notifyState","data":{"type":4,"state":"hi-stack-chan"}}'

        async def lengths(message: bytes) -> list[int]:
            await phone.write(CONFIG, message)
            await asyncio.sleep(0.06)
            values = [base64.b64decode(message["value"]) for message in phone.take()]
            answer = await phone.ask("read", CONFIG)
            assert base64.b64decode(answer["value"]) == values[-1]  # the last part
            return [len(value) for value in values]

        short = b'{cmd:"handshake"}'  # the device reads this too
        count, rest = divmod(len(whole), 10)
        assert await lengths(short) == [20] * count + [10 + rest]
        assert await lengths(short + b" " * (len(whole) - 1 - len(short))) == [len(whole) - 1, 21]
        assert await lengths(short + b" " * (len(whole) - len(short))) == [len(whole)]
        phone.leave()
        await phone.served
        phone = await _phone(app)
        assert await lengths(short) == [len(whole)]  # does not shrink

    _setup(scenario)


def test_only_a_phone_that_asked_is_notified() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app, subscribe=False)
        await phone.order("handshake")
        await asyncio.sleep(0.06)
        assert phone.take() == []
        await phone.ask("subscribe", CONFIG)
        await phone.order("handshake")
        await asyncio.sleep(0.06)
        assert phone.states() == ["hi-stack-chan"]
        await phone.ask("unsubscribe", CONFIG)
        await phone.order("handshake")
        await asyncio.sleep(0.06)
        assert phone.take() == []
        await phone.ask("subscribe", CONFIG)
        phone.leave()
        await phone.served
        phone = await _phone(app, subscribe=False)  # has to ask again
        await phone.order("handshake")
        await asyncio.sleep(0.06)
        assert phone.take() == []

    _setup(scenario)


def test_a_phone_that_leaves_while_the_robot_connects() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        await phone.set_wifi(*HOME)
        await asyncio.sleep(0.1)
        phone.leave()
        await asyncio.sleep(0.1)
        assert (sim.setup_id, sim.speech_text) == ("000000000000", "")
        await asyncio.sleep(6)
        assert (sim.setup_id, sim.wifi_ssid) == ("000000000000", "home")  # no restart
        phone = await _phone(app)
        assert (sim.setup_id, sim.speech_text) == (None, "Ready to Configure ~")
        await phone.order("getWifiStatus")
        await asyncio.sleep(0.06)
        assert phone.states() == ["wifiConnected"]

    _setup(scenario)


def test_a_phone_that_leaves_while_the_robot_counts() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        await phone.set_wifi(*HOME)
        await asyncio.sleep(1.2)
        phone.leave()
        await asyncio.sleep(1)
        assert (sim.setup_id, sim.speech_text) == (None, "Done!  Reboot in 2s.")
        phone = await _phone(app)
        assert sim.speech_text == "Done!  Reboot in 2s."
        await phone.set_wifi("x", "")
        await asyncio.sleep(1.0)
        assert _face(sim) == ("happy", "Done!  Reboot in 1s.", False)
        await asyncio.sleep(2.0)
        assert phone.closed == 1012

    _setup(scenario)


def test_a_feeling_that_is_cut_off_stays() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        phone.leave()
        await asyncio.sleep(0.1)
        assert sim.setup_id is not None
        await asyncio.sleep(5)
        assert _face(sim) == ("happy", "", False)
        phone = await _phone(app)
        await asyncio.sleep(5)
        assert _face(sim) == ("happy", "Ready to Configure ~", False)

    _setup(scenario)


def test_a_reset_begins_again_with_the_same_phone() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        await phone.set_wifi(*HOME)
        await asyncio.sleep(1.2)
        assert sim.speech_text.startswith("Done!")
        sim.reset()
        assert (sim.setup_id, sim.speech_text) == ("000000000000", "")
        await asyncio.sleep(0.1)
        assert _face(sim) == ("happy", "Ready to Configure ~", True)
        await asyncio.sleep(6)
        assert (phone.closed, sim.speech_text) == (None, "Ready to Configure ~")
        await phone.set_wifi(*HOME)
        await asyncio.sleep(1.2)
        assert sim.speech_text == "Done!  Reboot in 3s."

    _setup(scenario)


@pytest.mark.parametrize(
    "parts, last",
    [
        # Each of these ends the message that has begun, so that its rest is of no use.
        ([(0, 2, 4, b"ab"), (0, 0, 4, b"x"), (1, 2, 4, b"cd")], None),
        ([(0, 2, 4, b"ab"), (1, 2, 0, b"x"), (1, 2, 4, b"cd")], None),
        ([(0, 2, 4, b"ab"), (1, 2, 2049, b"x"), (1, 2, 4, b"cd")], None),
        ([(0, 3, 6, b"ab"), (2, 3, 6, b"ef"), (1, 3, 6, b"cd"), (2, 3, 6, b"ef")], None),
        ([(0, 3, 4, b"ab"), (1, 3, 4, b"cd"), (2, 3, 4, b"e")], None),  # there too early
        ([(0, 3, 4, b"abcde"), (1, 3, 4, b"f"), (2, 3, 4, b"g")], None),
        ([(0, 2, 4, b"ab"), (1, 2, 4, b"c"), (2, 2, 4, b"d")], None),
        # A new beginning does not.
        ([(0, 2, 4, b"ab"), (0, 2, 4, b"cd"), (1, 2, 4, b"ef")], b"cdef"),
        ([(0, 2, 4, b"ab"), (0, 3, 3, b"c"), (1, 3, 3, b"d"), (2, 3, 3, b"e")], b"cde"),
        ([(1, 2, 4, b"cd"), (0, 2, 4, b"ab"), (1, 2, 4, b"cd")], b"abcd"),
    ],
)
def test_what_ends_a_message_in_parts(parts, last) -> None:
    joined = Fragments()
    *before, end = [joined.add(_fragment(*part)) for part in parts]
    assert before == [None] * len(before)
    assert end == last
    # Whatever it was, the next message comes through.
    assert joined.add(_fragment(0, 2, 4, b"ab")) is None
    assert joined.add(_fragment(1, 2, 4, b"cd")) == b"abcd"


def test_the_pages_are_told_only_when_the_laser_changes(sim) -> None:
    app, told = EspNowApp(sim), []

    async def scenario() -> None:
        async def keep(message: dict) -> None:
            if message["type"] == contract.MSG_STATE:
                told.append(sim.laser)

        sim._broadcast = keep
        station = Station(app.serve, 1)
        for laser in (0, 1, 1, 0):
            station.send(_packet(1, 0, 0, laser=laser))
            await asyncio.sleep(0.1)
        assert told == [True, False]

    _use(sim, app, scenario)


def test_the_log_shows_what_the_phone_is_told() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        await phone.order("handshake")
        await asyncio.sleep(0.06)
        entry = sim.traffic.entries[-1]
        assert entry["title"] == "BLE Config の通知"
        assert "hi-stack-chan" in entry["response"]

    _setup(scenario)


def test_a_sender_tells_angles_to_both_sides(sim) -> None:
    app = EspNowApp(sim, contract.ESPNOW_SENDER, 1, 0)

    async def scenario() -> None:
        listener = Station(app.serve, 1)
        for yaw in (300, -300):
            sim.move_head(yaw, 200, (170.0, 26.0))
            await asyncio.sleep(3)
            packet = listener.take()[-1]
            assert int.from_bytes(packet[1:3], "little", signed=True) == pytest.approx(yaw, abs=20)

    _use(sim, app, scenario)


def test_a_sender_does_not_make_up_for_a_delay(sim) -> None:
    app = EspNowApp(sim, contract.ESPNOW_SENDER, 1, 0)

    async def scenario() -> None:
        listener = Station(app.serve, 1)
        await asyncio.sleep(0.1)
        listener.take()
        sim._t += 5
        await asyncio.sleep(0.2)
        assert len(listener.take()) <= 6

    _use(sim, app, scenario)


def test_the_log_tells_whether_a_value_was_taken(sim) -> None:
    app = DanceApp(sim)

    async def scenario() -> None:
        phone = await _phone(app)
        await phone.write(MOTION, b"{}")
        await phone.write(MOTION, bytes(513))
        assert [(e["ok"], e["result"]) for e in sim.traffic.entries] == [
            (True, ""), (False, "エラー 0x0d"),
        ]

    _use(sim, app, scenario)


def test_the_pages_are_told_when_the_setup_begins_and_ends() -> None:
    sim, told = _sim(), []
    app = SetupApp(sim, [HOME])

    async def keep(message: dict) -> None:
        if message["type"] == contract.MSG_STATE:
            told.append(message["setup_id"])

    async def scenario() -> None:
        await asyncio.sleep(0.1)
        assert told == ["000000000000"]
        phone = await _phone(app)
        assert told[1:] == [None]
        phone.leave()
        await asyncio.sleep(0.1)
        assert told[2:] == ["000000000000"]

    sim._broadcast = keep
    _use(sim, app, scenario)


def test_nothing_of_the_setup_is_left_when_the_app_is_ended() -> None:
    async def scenario(sim: SimLoop, app: SetupApp) -> None:
        phone = await _phone(app)
        await phone.set_wifi("other", "x")
        await asyncio.sleep(0.1)
        assert sim.speech_text == "Verifying..."

    sim = _setup(scenario)
    assert (sim.setup_id, sim.speech_text, sim.expression) == (None, "", 0)
