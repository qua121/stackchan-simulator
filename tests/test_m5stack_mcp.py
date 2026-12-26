"""Tests for the official product's MCP tools (web/m5stack_mcp.py)."""

from __future__ import annotations

import json
import math

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from stackchan_sim.web import contract, m5stack_mcp
from stackchan_sim.web.server import _dispatch
from stackchan_sim.web.simloop import SimLoop


async def _noop(_msg: dict) -> None:
    return None


class Device:
    def __init__(self) -> None:
        self.sim = SimLoop(_noop, profile="m5stack")
        app = FastAPI()
        app.include_router(m5stack_mcp.create_router(self.sim))
        self.http = TestClient(app)

    def rpc(self, method: str, params: dict | None = None) -> dict:
        message = {"jsonrpc": "2.0", "id": 7, "method": method}
        if params is not None:
            message["params"] = params
        r = self.http.post("/mcp", json=message)
        assert r.status_code == 200
        assert r.json()["id"] == 7
        return r.json()

    def call(self, tool: str, **arguments) -> str:
        reply = self.rpc(
            "tools/call", {"name": f"self.robot.{tool}", "arguments": arguments}
        )
        assert reply["result"]["isError"] is False
        return reply["result"]["content"][0]["text"]

    def error(self, tool: str, **arguments) -> dict:
        params = {"name": f"self.robot.{tool}", "arguments": arguments}
        return self.rpc("tools/call", params)["error"]

    def run(self, seconds: float) -> dict:
        for _ in range(math.ceil(seconds / (8 * self.sim._robot.dt))):
            frame = self.sim._tick(8)
        return frame


@pytest.fixture
def device() -> Device:
    return Device()


def test_initialize_and_list(device: Device) -> None:
    assert device.rpc("initialize", {})["result"]["protocolVersion"] == "2024-11-05"
    tools = {t["name"]: t for t in device.rpc("tools/list")["result"]["tools"]}
    assert len(tools) == 10
    assert "self.reboot" not in tools
    assert tools["self.robot.set_head_angles"]["inputSchema"]["properties"] == {
        "yaw": {"type": "integer", "default": -9999, "minimum": -9999, "maximum": 128},
        "pitch": {"type": "integer", "default": -9999, "minimum": -9999, "maximum": 90},
        "speed": {"type": "integer", "default": 150, "minimum": 100, "maximum": 1000},
    }


def test_head_moves_left_for_positive_yaw_and_reads_back(device: Device) -> None:
    device.sim.set_mode(contract.MODE_IDLE)
    assert device.call("set_head_angles", yaw=30, pitch=20, speed=500) == "true"
    assert device.sim.mode == contract.MODE_MANUAL
    frame = device.run(2.0)
    assert frame["pan"] == pytest.approx(math.radians(-30), abs=math.radians(0.5))
    angles = json.loads(device.call("get_head_angles"))
    assert angles["yaw"] in (29, 30) and angles["pitch"] in (19, 20)


def test_omitted_axis_keeps_moving_to_its_target(device: Device) -> None:
    device.call("set_head_angles", yaw=40, speed=300)
    device.run(0.1)
    device.call("set_head_angles", pitch=30, speed=300)
    frame = device.run(3.0)
    assert frame["pan"] == pytest.approx(math.radians(-40), abs=math.radians(0.5))
    assert frame["tilt"] == pytest.approx(math.radians(30), abs=math.radians(0.5))


def test_argument_errors(device: Device) -> None:
    assert device.error("set_head_angles", speed=99) == {
        "code": -32602,
        "message": "Property 'speed': value 99 is below minimum 100",
    }
    assert device.error("set_led_color", red=169)["message"] == (
        "Property 'red': value 169 exceeds maximum 168"
    )
    for wrong in ("30", True, None):
        assert device.error("set_head_angles", yaw=wrong)["message"] == (
            "Invalid type for argument: yaw"
        )
    assert device.error("fly")["message"] == "Unknown tool: self.robot.fly"
    assert device.rpc("ping")["error"]["code"] == -32601


def test_led_color_reaches_telemetry(device: Device) -> None:
    device.call("set_led_color", red=168, blue=5)
    assert device.run(0.15)["leds"][0][0] in range(70, 100)  # fades in 0.3 s
    assert device.run(0.2)["leds"] == [[168, 0, 5]] * 12


def test_reminders(device: Device) -> None:
    assert device.call("create_reminder", duration_seconds=1, message="お茶") == "1"
    assert device.call("create_reminder", duration_seconds=2, repeat=True) == "2"
    assert json.loads(device.call("get_reminders")) == [
        {"id": 1, "duration_ms": 1000, "message": "お茶", "repeat": False},
        {"id": 2, "duration_ms": 2000, "message": "Time's up!", "repeat": True},
    ]
    assert device.run(0.9)["reminder"] is None
    assert device.run(0.2)["reminder"] == "お茶"
    _dispatch(device.sim, {"type": contract.MSG_DISMISS_REMINDER})
    assert device.run(0.1)["reminder"] is None
    assert device.run(1.0)["reminder"] == "Time's up!"
    assert [r["id"] for r in json.loads(device.call("get_reminders"))] == [2]
    assert device.call("stop_reminder", id=2) == "true"
    assert device.call("get_reminders") == "[]"


def test_transport_rules(device: Device) -> None:
    ping = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    post = device.http.post
    assert post("/mcp", json=ping, headers={"Origin": "http://evil.example"}).status_code == 403
    assert post("/mcp", json=ping, headers={"Origin": "http://localhost:3000"}).status_code == 200
    # Clients of the later, initialize-less revisions fall back on this.
    r = post("/mcp", json=ping, headers={"MCP-Protocol-Version": "2026-07-28"})
    assert r.status_code == 400 and "jsonrpc" not in r.text
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    r = post("/mcp", json=note)
    assert r.status_code == 202 and r.content == b""
    assert post("/mcp", content="{").status_code == 400
    assert device.http.get("/mcp").status_code == 405


def _general(device: Device, tool: str, **arguments) -> dict:
    return device.rpc("tools/call", {"name": tool, "arguments": arguments})


def _status(device: Device) -> dict:
    reply = _general(device, "self.get_device_status")
    return json.loads(reply["result"]["content"][0]["text"])


def test_volume_and_brightness_are_reported_and_survive_a_reset(device: Device) -> None:
    status = _status(device)
    assert (status["audio_speaker"]["volume"], status["screen"]["brightness"]) == (70, 75)
    _general(device, "self.audio_speaker.set_volume", volume=20)
    _general(device, "self.screen.set_brightness", brightness=0)
    assert _status(device)["screen"]["brightness"] == 0
    assert device.sim.state_message()["brightness"] == 0
    device.sim.reset()
    status = _status(device)
    # The device does not start with a dark screen.
    assert (status["audio_speaker"]["volume"], status["screen"]["brightness"]) == (20, 10)


def test_arguments_without_default_are_required(device: Device) -> None:
    error = _general(device, "self.audio_speaker.set_volume")["error"]
    assert error == {"code": -32602, "message": "Missing required argument: volume"}


def test_user_tools_are_listed_only_on_request(device: Device) -> None:
    listed = device.rpc("tools/list", {"withUserTools": True})["result"]["tools"]
    user = [t["name"] for t in listed if t.get("annotations") == {"audience": ["user"]}]
    assert len(listed) == 14
    assert user == [
        "self.get_system_info",
        "self.reboot",
        "self.screen.get_info",
        "self.assets.set_download_url",
    ]
