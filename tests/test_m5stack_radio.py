"""Tests for the product's wireless apps (web/m5stack_radio.py)."""

import base64

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from stackchan_sim.m5stack_animation import NeonLight
from stackchan_sim.web import contract
from stackchan_sim.web.m5stack_radio import (
    AVATAR,
    MOTION,
    RGB,
    DanceApp,
    EspNowApp,
    Fragments,
)
from stackchan_sim.web.server import ConnectionManager, create_app
from stackchan_sim.web.simloop import SimLoop


@pytest.fixture
def sim() -> SimLoop:
    return SimLoop(ConnectionManager().broadcast, profile="m5stack")


def _packet(target: int, yaw: int, pitch: int, speed: int, laser: int) -> bytes:
    numbers = b"".join(v.to_bytes(2, "little", signed=True) for v in (yaw, pitch, speed))
    return bytes([target]) + numbers + bytes([laser])


def _fragment(index: int, count: int, total: int, data: bytes) -> bytes:
    numbers = b"".join(value.to_bytes(2, "big") for value in (index, count, total))
    return b"\xaa\x55\xc3\x01" + numbers + data


def _write(ws, characteristic: str, data: bytes) -> dict:
    value = base64.b64encode(data).decode()
    ws.send_json({"op": "write", "characteristic": characteristic, "value": value})
    return ws.receive_json()


# -- ESP-NOW ---------------------------------------------------------------- #
@pytest.mark.parametrize("options", [
    {"role": "both"}, {"channel": 0}, {"channel": 14}, {"robot_id": 0}, {"robot_id": 255},
    {"role": "sender", "robot_id": 255},
])
def test_wrong_options_are_refused(sim, options) -> None:
    with pytest.raises(ValueError):
        EspNowApp(sim, **options)


def test_a_sender_can_address_everybody(sim) -> None:
    assert EspNowApp(sim, role=contract.ESPNOW_SENDER, robot_id=0)._pose()[0] == 0


def test_a_packet_moves_the_head_and_is_heard_by_others(sim) -> None:
    app = create_app(sim, radio=EspNowApp(sim))
    with TestClient(app) as http:
        path = contract.ESPNOW_PATH
        with (
            http.websocket_connect(path) as remote,
            http.websocket_connect(path) as listener,
        ):
            packet = _packet(1, -900, 300, 1000, 1)
            remote.send_bytes(packet)
            assert listener.receive_bytes() == packet
            remote.send_text("not a packet")
            remote.send_bytes(b"\0")  # too short, but heard as well
            assert listener.receive_bytes() == b"\0"
        assert sim.laser
        assert sim.mode == contract.MODE_MANUAL
        assert sim.manual_pan > 1.5
        assert [entry["ok"] for entry in sim.traffic.entries] == [True, False]


def test_the_air_has_only_the_channels_of_the_device(sim) -> None:
    app = create_app(sim, radio=EspNowApp(sim))
    with TestClient(app) as http, pytest.raises(WebSocketDisconnect):
        with http.websocket_connect(contract.ESPNOW_PATH + "?channel=14") as ws:
            ws.receive_bytes()


@pytest.mark.parametrize("app_class, path", [
    (EspNowApp, contract.ESPNOW_PATH), (DanceApp, contract.BLE_PATH),
])
def test_other_web_sites_cannot_use_the_radio(sim, app_class, path) -> None:
    app = create_app(sim, radio=app_class(sim))
    with TestClient(app) as http, pytest.raises(WebSocketDisconnect):
        with http.websocket_connect(path, headers={"origin": "https://example.com"}) as ws:
            ws.receive()


def test_a_reset_turns_the_laser_off(sim) -> None:
    sim.laser = True
    sim.reset()
    assert sim.state_message()["laser"] is False


# -- BLE -------------------------------------------------------------------- #
def test_wrong_requests_get_an_explanation(sim) -> None:
    app = create_app(sim, radio=DanceApp(sim))
    with TestClient(app) as http, http.websocket_connect(contract.BLE_PATH) as ws:
        ws.receive_json()
        for request in (
            [], {}, {"op": "notify"}, {"op": "write", "characteristic": RGB},
            {"op": "write", "characteristic": RGB, "value": "é"},
        ):
            ws.send_json(request)
            assert ws.receive_json()["op"] == "error"
        for name in (None, 5, "x", {}):
            ws.send_json({"op": "read", "characteristic": name})
            assert ws.receive_json()["status"] == 0x0A
        assert _write(ws, RGB.upper(), b"{}")["status"] == 0


def test_text_that_is_not_json_ends_the_connection_only(sim) -> None:
    app = create_app(sim, radio=DanceApp(sim))
    with TestClient(app) as http:
        with http.websocket_connect(contract.BLE_PATH) as ws:
            ws.receive_json()
            ws.send_text("{")
            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()
        with http.websocket_connect(contract.BLE_PATH) as ws:
            assert ws.receive_json()["name"] == "StackChan"


def test_ble_commands(sim) -> None:
    app = create_app(sim, radio=DanceApp(sim))
    with TestClient(app) as http, http.websocket_connect(contract.BLE_PATH) as ws:
        ws.receive_json()
        assert _write(ws, AVATAR, b'{"mouth":{"weight":55}}')["status"] == 0
        assert sim.avatar.mouth.weight == 55
        assert _write(ws, MOTION, b'{"yawServo":{"angle":-300}}')["status"] == 0
        assert sim.manual_pan == pytest.approx(0.5236, abs=1e-3)


def test_fragments_with_wrong_headers_are_dropped() -> None:
    joined = Fragments()
    assert joined.add(_fragment(0, 0, 4, b"ab")) is None
    assert joined.add(_fragment(0, 2, 0, b"ab")) is None
    assert joined.add(_fragment(1, 2, 4, b"cd")) is None  # there was no first part
    assert joined.add(_fragment(0, 2, 4, b"ab")) is None
    assert joined.add(_fragment(1, 3, 4, b"cd")) is None  # another message
    assert joined.add(_fragment(1, 2, 4, b"cd")) is None  # forgot the first part
    assert joined.add(_fragment(0, 2, 4, b"ab")) is None
    assert joined.add(_fragment(1, 2, 4, b"cd")) == b"abcd"


def test_a_message_without_header_ends_one_in_parts() -> None:
    joined = Fragments()
    joined.add(_fragment(0, 2, 4, b"ab"))
    assert joined.add(b"{}") == b"{}"
    assert joined.add(_fragment(1, 2, 4, b"cd")) is None


# -- LEDs ------------------------------------------------------------------- #
def test_a_new_duration_stops_the_fade_and_counts_for_the_next() -> None:
    light = NeonLight()
    light.set_duration(1.0, 0.0)
    light.move((200, 0, 0), 0.0)
    colors = [light.update() for _ in range(25)]
    assert colors[-1] == (100, 0, 0)
    light.set_duration(0.0, 0.5)
    assert light.update() == (100, 0, 0)
    light.move((0, 0, 200), 0.52)
    assert light.update() == (0, 0, 200)
