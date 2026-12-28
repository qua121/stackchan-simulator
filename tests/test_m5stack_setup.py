"""Tests for the product's Wi-Fi setup over Bluetooth (web/m5stack_setup.py)."""

import base64
import json

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.sync.client import connect

from stackchan_sim.emulator import Emulator
from stackchan_sim.web import arduino_json, contract, m5stack_wifi
from stackchan_sim.web.m5stack_radio import CONFIG, Fragments
from stackchan_sim.web.m5stack_setup import SetupApp
from stackchan_sim.web.m5stack_wifi import Failure, WifiNetwork, WifiStation
from stackchan_sim.web.server import ConnectionManager
from stackchan_sim.web.simloop import SimLoop


def _result(station: WifiStation, ssid: str, password: str = "", **options):
    """Connect, and return the result and how long it took."""
    station.connect(ssid, password, **{"reported_5ghz": False, "now": 0.0} | options)
    for step in range(700):
        if (result := station.poll(step * 0.05)) is not None:
            assert station.poll(100.0) is None  # only once
            return result, step * 0.05
    raise AssertionError("no result")


def test_the_station_connects() -> None:
    station = WifiStation([WifiNetwork("home", "secret")])
    assert _result(station, "home", "secret")[0] is True
    assert station.connected
    assert _result(station, "home", "wrong")[0].code == "handshake_failed"
    assert not station.connected


@pytest.mark.parametrize(("fault", "code", "took"), [
    ("5ghz", "ap_not_found", 2), ("no_dhcp", "dhcp_timeout", 30),
    ("silent", "connection_timeout", 30), (5, "ap_full", 2), (99, "connection_failed", 2),
])
def test_faults_of_a_network(fault, code, took) -> None:
    failure, seconds = _result(WifiStation([WifiNetwork("home", "", fault)]), "home")
    assert failure.code == code
    assert seconds == pytest.approx(took, abs=0.2)


@pytest.mark.parametrize("fault", ["broken", 0, 256])
def test_unknown_faults_are_refused(fault) -> None:
    with pytest.raises(ValueError):
        WifiStation([WifiNetwork("home", "", fault)])


def test_too_long_names_and_passwords_fail_at_once() -> None:
    station = WifiStation([])
    assert _result(station, "あ" * 11) == (
        Failure("invalid_ssid", "Wi-Fi SSID must contain 1-32 bytes and no NUL characters."),
        0,
    )
    assert _result(station, "home", "x" * 65)[0].code == "invalid_password"


def test_split_messages_can_be_joined() -> None:
    message = bytes(range(200))
    parts = Fragments.split(message, 20)
    assert max(map(len, parts)) == 20
    fragments = Fragments()
    assert [fragments.add(part) for part in parts] == [None] * 19 + [message]
    assert Fragments.split(message, 200) == [message]


def test_only_a_zero_byte_is_escaped_among_unnamed_control_characters() -> None:
    assert arduino_json.dumps({"a": "\0\x01\n\\u0001é"}) == '{"a":"\\u0000\x01\\n\\\\u0001é"}'


def test_the_password_is_not_logged_and_the_robot_restarts() -> None:
    options = {"profile": "m5stack", "product_app": contract.APP_SETUP, "speed": 8}
    with Emulator(**options, wifi_networks=[("home", "secret-pass")]) as robot:
        url = robot.dashboard_url.replace("http", "ws") + contract.BLE_PATH
        with connect(url) as ws:
            ws.recv()
            command = {"cmd": "setWifi", "data": {"ssid": "home", "password": "secret-pass"}}
            value = base64.b64encode(json.dumps(command).encode()).decode()
            ws.send(json.dumps({"op": "subscribe", "characteristic": CONFIG}))
            ws.send(json.dumps({"op": "write", "characteristic": CONFIG, "value": value}))
            ops = []
            with pytest.raises(ConnectionClosedError):
                while True:
                    ops.append(json.loads(ws.recv(timeout=5))["op"])
        assert ops[:2] == ["subscribe", "write"]
        assert ops[2:] == ["notify", "notify"]
        assert ws.protocol.close_code == 1012
        status = robot.status()
        assert (status.wifi_ssid, status.speech_text) == ("home", "")
        assert "secret-pass" not in json.dumps(robot._sim.traffic.entries)


def test_a_reset_starts_the_setup_again() -> None:
    sim = SimLoop(ConnectionManager().broadcast, profile="m5stack")
    app = SetupApp(sim)
    app._mode_changed = app._screen._changed = lambda: None
    app._screen.wait()
    app._screen.app_connected(0.0)
    app._screen.connected(1.0)
    app._show_again()
    assert sim.setup_id == "000000000000"
    assert not any(app._screen.update(t) for t in range(20))


def test_what_the_app_is_told_for_each_reason_of_the_driver() -> None:
    """As in wifi_failure.h, with the numbers of ESP-IDF's wifi_err_reason_t."""
    known = {
        "ap_not_found": {201}, "ap_full": {5}, "authentication_failed": {23, 202},
        "handshake_failed": {14, 15, 204}, "unsupported_security": {18, 19, 20, 24, 210, 211},
        "weak_signal": {200, 212}, "association_failed": {4, 203}, "connection_timeout": {2, 39, 205},
    }
    codes = {reason: code for code, reasons in known.items() for reason in reasons}
    for reason in m5stack_wifi.REASONS:
        failure = m5stack_wifi._refusal(reason, reported_5ghz=False)
        assert (failure.code, failure.reason) == (codes.get(reason, "connection_failed"), reason)
