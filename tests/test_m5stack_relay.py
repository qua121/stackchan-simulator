"""Tests for the local remote control relay (web/m5stack_relay.py)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from stackchan_sim.web import m5stack_relay
from stackchan_sim.web.m5stack_relay import DEFAULT_MAC, Relay, _App, _Device
from stackchan_sim.web.m5stack_remote import PATH, DataType, encode

MAC = "AABBCCDDEEFF"


class _FakeConnection:
    def __init__(self) -> None:
        self.sent: list[bytes | str] = []
        self.closed = False

    def send(self, message: bytes | str) -> None:
        self.sent.append(message)

    def close(self) -> None:
        self.closed = True

    def take(self) -> list[bytes | str]:
        sent, self.sent = self.sent, []
        return sent


@pytest.fixture
def relay() -> Relay:
    return Relay()


def _join(relay: Relay, client: _App | _Device) -> _FakeConnection:
    client.connection = _FakeConnection()
    if isinstance(client, _Device):
        relay._devices[client.mac] = client
    else:
        relay._apps.append(client)
    return client.connection


@pytest.fixture
def parties(relay):
    device, app, other = _Device(MAC), _App(MAC), _App("1" * 12)
    return [(c, _join(relay, c)) for c in (device, app, other)]


def _to(mac: str, kind: int, payload: bytes = b"") -> bytes:
    return encode(kind, mac.encode() + payload)


def test_commands_reach_the_addressed_device_without_the_mac(relay, parties) -> None:
    (_, device), (_, app), (other_app, _) = parties
    relay.from_app(other_app, _to(MAC, DataType.CONTROL_MOTION, b"{}"))
    assert device.take() == [encode(DataType.CONTROL_MOTION, b"{}")]
    relay.from_app(other_app, _to(MAC, DataType.TEXT_MESSAGE, b"{}"))
    assert device.take() == app.take() == [encode(DataType.TEXT_MESSAGE, b"{}")]
    relay.from_app(other_app, _to("9" * 12, DataType.CONTROL_MOTION, b"{}"))
    # Dances go to the app's own device; this app has none.
    relay.from_app(other_app, encode(DataType.DANCE, b"[]"))
    assert device.take() == []


@pytest.mark.parametrize("message", [
    b"", b"\x04", b"\x04\x00\x00\x00\x09abc", encode(DataType.CONTROL_MOTION, b"short"),
    encode(DataType.START_CAMERA, b"\xff" * 12),
])
def test_malformed_messages_are_dropped(relay, parties, message: bytes) -> None:
    (_, device), (app_client, app), _ = parties
    relay.from_app(app_client, message)
    assert device.take() == app.take() == []


def test_camera_runs_while_somebody_watches(relay, parties) -> None:
    (device_client, device), (first, app), (second, _) = parties
    picture = encode(DataType.JPEG, b"J")
    relay.from_device(device_client, picture)
    assert device.take() == [encode(DataType.STOP_CAMERA)]
    for client in (first, second):
        relay.from_app(client, _to(MAC, DataType.START_CAMERA))
    device.take()
    relay.from_device(device_client, picture)
    assert app.take() == [picture]
    relay.from_app(first, _to(MAC, DataType.STOP_CAMERA))
    assert device.take() == []
    relay.from_app(second, _to(MAC, DataType.STOP_CAMERA))
    assert device.take() == [_to(MAC, DataType.STOP_CAMERA)]


def test_call(relay, parties) -> None:
    (device_client, device), (caller, app), (second, other) = parties
    relay.from_app(caller, _to(MAC, DataType.REQUEST_CALL, b"Ann"))
    assert device.take() == [encode(DataType.REQUEST_CALL, b"Ann")]
    relay.from_app(second, _to(MAC, DataType.REQUEST_CALL, b"Bob"))
    assert other.take()[0][0] == DataType.IN_CALL
    relay.from_device(device_client, encode(DataType.ACCEPT_CALL))
    assert device.take() == [encode(DataType.START_CAMERA), encode(DataType.START_AUDIO)]
    assert app.take() == [encode(DataType.ACCEPT_CALL)]
    relay.from_app(caller, encode(DataType.END_CALL))
    assert device.take() == [
        encode(kind)
        for kind in (DataType.END_CALL, DataType.STOP_CAMERA, DataType.STOP_AUDIO)
    ]
    relay.from_app(second, _to(MAC, DataType.REQUEST_CALL, b"Bob"))
    assert device.take() == [encode(DataType.REQUEST_CALL, b"Bob")]


def test_device_name_is_remembered(relay, parties) -> None:
    (device_client, device), (app_client, app), _ = parties
    relay.from_app(app_client, encode(DataType.GET_DEVICE_NAME))
    assert app.take() == []
    relay.from_app(app_client, encode(DataType.SET_DEVICE_NAME, "ロボ".encode()))
    device.take(), app.take()
    relay.from_app(app_client, encode(DataType.GET_DEVICE_NAME))
    relay.from_device(device_client, encode(DataType.GET_DEVICE_NAME))
    name = [encode(DataType.GET_DEVICE_NAME, "ロボ".encode())]
    assert app.take() == device.take() == name


def test_silent_clients_are_dropped(relay, parties) -> None:
    (device_client, device), (app_client, app), (second, other) = parties
    relay.from_app(second, _to(MAC, DataType.REQUEST_CALL, b"Bob"))
    relay.from_device(device_client, encode(DataType.ACCEPT_CALL))
    device.take()
    second.last_time -= 16
    relay.drop_expired()
    assert other.closed and device_client.caller is None
    assert device.take() == [encode(DataType.STOP_CAMERA), encode(DataType.STOP_AUDIO)]
    device_client.last_time -= 16
    relay.drop_expired()
    assert device.closed and not app.closed
    assert app.take()[0][0] == DataType.DEVICE_OFFLINE


def test_endpoint(monkeypatch) -> None:
    monkeypatch.setattr(m5stack_relay, "_PING_PERIOD_S", 0.05)
    app_url, device_url = (
        f"{PATH}?deviceType={kind}" for kind in ("App&deviceId=a", "StackChan")
    )
    with TestClient(m5stack_relay.create_app()) as client:
        with client.websocket_connect(app_url) as app:
            assert app.receive_bytes()[0] == DataType.DEVICE_OFFLINE
            with client.websocket_connect(device_url) as device:
                while (kind := app.receive_bytes()[0]) == DataType.PING:
                    pass
                assert kind == DataType.DEVICE_ONLINE
                app.send_bytes(_to(DEFAULT_MAC, DataType.CONTROL_AVATAR, b"{}"))
                received = {device.receive_bytes() for _ in range(3)}
                assert received == {
                    encode(DataType.PING), encode(DataType.CONTROL_AVATAR, b"{}")
                }
        with client.websocket_connect(device_url) as old:
            with client.websocket_connect(device_url):
                with pytest.raises(WebSocketDisconnect):  # replaced by the new one
                    while old.receive_bytes()[0] == DataType.PING:
                        pass
        for url, headers in (
            (f"{PATH}?deviceType=App", {}),
            (f"{device_url}&mac=short", {}),
            (device_url, {"origin": "https://example.com"}),
        ):
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect(url, headers=headers):
                    pass
