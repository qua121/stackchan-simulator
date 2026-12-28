"""The Wi-Fi station alone (web/m5stack_wifi.py). Expected: the official firmware
(``hal/utils/wifi_connect/wifi_station.cc``)."""

from __future__ import annotations

import pytest

from stackchan_sim.web.m5stack_wifi import Failure, WifiNetwork, WifiStation

HOME = "home", "password"


def _connect(
    station: WifiStation, ssid: str, password: str, now: float = 100.0, reported_5ghz: bool = False
) -> tuple[float, bool | Failure]:
    """After how many seconds the only answer comes, and which one."""
    station.connect(ssid, password, reported_5ghz=reported_5ghz, now=now)
    answers = [(i / 2, station.poll(now + i / 2)) for i in range(80)]
    ((seconds, answer),) = [item for item in answers if item[1] is not None]
    assert station.connected == (answer is True)
    assert station.ssid == ssid
    assert station._password == ""  # not kept longer than needed
    return seconds, answer


def _station(*networks: WifiNetwork) -> WifiStation:
    return WifiStation([WifiNetwork(*HOME), *networks])


def test_a_new_station_is_not_connected() -> None:
    station = _station()
    assert (station.ssid, station.connected, station.poll(1000.0)) == ("", False, None)


def test_connecting_takes_one_attempt_and_failing_two() -> None:
    station = _station()
    assert _connect(station, *HOME) == (1.0, True)
    seconds, failure = _connect(station, "home", "wrong")
    assert (seconds, failure.code) == (2.0, "handshake_failed")
    assert _connect(station, "home", "wrong")[0] == 2.0  # both attempts again
    assert _connect(station, *HOME) == (1.0, True)


@pytest.mark.parametrize("ssid, password, code", [
    ("", "", "invalid_ssid"), ("s" * 33, "", "invalid_ssid"), ("あ" * 11, "", "invalid_ssid"),
    ("a\0b", "", "invalid_ssid"), ("home", "p" * 65, "invalid_password"),
    ("home", "a\0b", "invalid_password"), ("\0", "\0", "invalid_ssid"),
])
def test_texts_that_no_network_has(ssid: str, password: str, code: str) -> None:
    seconds, failure = _connect(_station(), ssid, password)
    assert (seconds, failure.code, failure.reason) == (0.0, code, 0)


@pytest.mark.parametrize("ssid, password", [("s", ""), ("s" * 32, ""), ("s", "p" * 64)])
def test_the_longest_and_shortest_texts(ssid: str, password: str) -> None:
    assert _connect(_station(WifiNetwork(ssid, password)), ssid, password) == (1.0, True)


def test_an_open_network_takes_any_password() -> None:
    assert _connect(_station(WifiNetwork("open")), "open", "password") == (1.0, True)


@pytest.mark.parametrize("password, code, reason", [
    ("wrong", "handshake_failed", 15), ("", "unsupported_security", 210),
])
def test_a_wrong_password(password: str, code: str, reason: int) -> None:
    _, failure = _connect(_station(), "home", password)
    assert (failure.code, failure.reason) == (code, reason)


@pytest.mark.parametrize("fault, reported_5ghz, seconds, code, reason", [
    ("5ghz", False, 2.0, "ap_not_found", 201), ("5ghz", True, 2.0, "not_2g4", 201),
    ("silent", False, 30.0, "connection_timeout", 0), ("silent", True, 30.0, "not_2g4", 0),
    ("no_dhcp", False, 30.0, "dhcp_timeout", 0), ("no_dhcp", True, 30.0, "dhcp_timeout", 0),
    (5, False, 2.0, "ap_full", 5), (5, True, 2.0, "ap_full", 5),
    (99, False, 2.0, "connection_failed", 99),
])
def test_what_is_wrong_with_a_network(fault, reported_5ghz, seconds, code, reason) -> None:
    station = _station(WifiNetwork("bad", "", fault))
    after, failure = _connect(station, "bad", "", reported_5ghz=reported_5ghz)
    assert (after, failure.code, failure.reason) == (seconds, code, reason)
    # Nothing of it is left for the next one.
    assert _connect(station, "none", "")[1].code == "ap_not_found"
    assert _connect(station, *HOME) == (1.0, True)
    station.connect("silent?", "", reported_5ghz=False, now=0.0)
    assert not station.connected


def test_a_new_order_replaces_the_one_before() -> None:
    station = _station()
    station.connect("none", "", reported_5ghz=False, now=0.0)
    assert station.poll(1.0) is None
    assert _connect(station, *HOME, now=1.5) == (1.0, True)
