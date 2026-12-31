"""Tests for the official product's MCP tools (web/m5stack_mcp.py)."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
from collections.abc import Awaitable, Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from virtual_time import run

from stackchan_sim.web import contract, m5stack_mcp, m5stack_pictures, simloop
from stackchan_sim.web.server import _dispatch
from stackchan_sim.web.simloop import SimLoop

pytestmark = pytest.mark.usefixtures("dead_proxy")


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
    assert len(tools) == 11
    assert "self.reboot" not in tools
    assert tools["self.robot.set_head_angles"]["inputSchema"]["properties"] == {
        "yaw": {"type": "integer", "default": -9999, "minimum": -9999, "maximum": 128},
        "pitch": {"type": "integer", "default": -9999, "minimum": -9999, "maximum": 90},
        "speed": {"type": "integer", "default": 150, "minimum": 100, "maximum": 1000},
    }


def test_head_moves_left_for_positive_yaw_and_reads_back(device: Device) -> None:
    device.sim.set_mode(contract.MODE_GAZE)
    assert device.call("set_head_angles", yaw=30, pitch=20, speed=500) == "true"
    assert device.sim.mode == contract.MODE_MANUAL
    frame = device.run(2.0)
    assert frame["pan"] == pytest.approx(math.radians(-30), abs=math.radians(0.5))
    angles = json.loads(device.call("get_head_angles"))
    assert angles["yaw"] in (29, 30) and angles["pitch"] in (19, 20)


def test_idle_motion_goes_on_after_a_move(device: Device) -> None:
    device.sim.set_mode(contract.MODE_IDLE)
    device.call("set_head_angles", yaw=100, speed=1000)
    device.run(0.9)  # before the first idle move
    yaw, pitch = device.sim.head_angles()
    assert yaw > 900 and pitch == 450  # an omitted axis stays
    assert device.sim.mode == contract.MODE_IDLE
    device.run(20.0)
    assert device.sim.head_angles()[0] < 900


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


NUMBERS = [
    ("self.robot.create_reminder", "duration_seconds", 1, 86400, {}),
    ("self.robot.set_head_angles", "yaw", -9999, 128, {}),
    ("self.robot.set_head_angles", "pitch", -9999, 90, {}),
    ("self.robot.set_head_angles", "speed", 100, 1000, {}),
    ("self.robot.set_led_color", "red", 0, 168, {}),
    ("self.robot.set_led_color", "green", 0, 168, {}),
    ("self.robot.set_led_color", "blue", 0, 168, {}),
    ("self.screen.set_brightness", "brightness", 0, 100, {}),
    ("self.audio_speaker.set_volume", "volume", 0, 100, {}),
    ("self.screen.snapshot", "quality", 1, 100, {"url": "nowhere"}),
]


@pytest.mark.parametrize("tool, name, least, most, more", NUMBERS, ids=lambda value: str(value))
def test_the_range_of_every_number(device, monkeypatch, tool, name, least, most, more) -> None:
    monkeypatch.setattr(simloop, "_SNAPSHOT_TIMEOUT_S", 0.01)  # no page draws the screen
    def refusal(value: object) -> str | None:
        reply = device.rpc("tools/call", {"name": tool, "arguments": {**more, name: value}})
        error = reply.get("error", {"code": None})
        return error["message"] if error["code"] == -32602 else None

    for value in (least, most):
        assert refusal(value) is None
    assert refusal(least - 1) == f"Property '{name}': value {least - 1} is below minimum {least}"
    assert refusal(most + 1) == f"Property '{name}': value {most + 1} exceeds maximum {most}"
    assert refusal(str(most)) == f"Invalid type for argument: {name}"


@pytest.mark.parametrize("tool, name, wrong", [
    ("self.robot.create_reminder", "message", 5),
    ("self.robot.create_reminder", "repeat", 1),
    ("self.robot.create_reminder", "repeat", "true"),
    ("self.robot.stop_reminder", "id", "1"),
    ("self.screen.set_theme", "theme", 1),
    ("self.camera.take_photo", "question", 5),
    ("self.upgrade_firmware", "url", None),
    ("self.screen.preview_image", "url", []),
    ("self.assets.set_download_url", "url", {}),
])
def test_arguments_of_the_wrong_kind(device, tool, name, wrong) -> None:
    reply = device.rpc("tools/call", {"name": tool, "arguments": {name: wrong}})
    assert reply["error"] == {"code": -32602, "message": f"Invalid type for argument: {name}"}
    assert device.call("get_reminders") == "[]"


@pytest.mark.parametrize("tool, name", [
    ("self.screen.set_theme", "theme"),
    ("self.camera.take_photo", "question"),
    ("self.screen.snapshot", "url"),
    ("self.screen.preview_image", "url"),
    ("self.assets.set_download_url", "url"),
])
def test_arguments_that_may_not_be_left_out(device, tool, name) -> None:
    reply = device.rpc("tools/call", {"name": tool, "arguments": {}})
    assert reply["error"]["message"] == f"Missing required argument: {name}"


def test_angles_that_the_head_cannot_reach(device: Device) -> None:
    motion = device.sim._motion

    def goal() -> tuple[float, float]:
        return motion.yaw.goal, motion.pitch.goal

    device.call("set_head_angles", yaw=128, pitch=90)
    assert goal() == (1280, 870)
    device.call("set_head_angles", yaw=-200, pitch=-100)
    assert goal() == (-1280, 30)
    device.call("set_head_angles", yaw=-9999, pitch=-9999)  # the same as leaving them out
    assert goal() == (-1280, 30)
    device.error("set_head_angles", yaw=10, pitch=91)
    assert goal() == (-1280, 30)


def test_a_reminder_that_does_not_exist_is_stopped_too(device: Device) -> None:
    device.call("create_reminder", duration_seconds=5)
    before = device.call("get_reminders")
    assert device.call("stop_reminder", id=99) == device.call("stop_reminder") == "true"
    assert device.call("get_reminders") == before


def test_the_url_of_the_assets_can_be_taken_back(device: Device) -> None:
    for url in ("http://x/a.bin", ""):
        params = {"name": "self.assets.set_download_url", "arguments": {"url": url}}
        assert "result" in device.rpc("tools/call", params)
        assert device.sim.memory["assets_url"] == url


@pytest.mark.parametrize("wrong", ["true", 1, None, [True]])
def test_only_true_lists_the_tools_of_the_user(device, wrong) -> None:
    assert len(device.rpc("tools/list", {"withUserTools": wrong})["result"]["tools"]) == 11


def test_the_vision_service_of_the_client(device: Device) -> None:
    def after(capabilities: object) -> tuple[str, str]:
        assert "result" in device.rpc("initialize", {"capabilities": capabilities})
        return device.sim.vision_service

    assert after({"vision": {"url": "http://a", "token": "t"}}) == ("http://a", "t")
    for nothing in ({}, 5, {"vision": 5}, {"vision": {"url": 5, "token": "x"}}):
        assert after(nothing) == ("http://a", "t")  # stays
    assert after({"vision": {"url": "http://b", "token": 5}}) == ("http://b", "")


@pytest.mark.parametrize("change, number", [
    ({"id": "5"}, None), ({"id": True}, None), ({"id": None}, None),
    ({"params": []}, None), ({"params": None}, None), ({"jsonrpc": "1.0"}, None),
    ({"method": "notifications/x"}, None), ({"method": 5}, None),
    ({"id": 3.7}, 3), ({"id": -1}, -1), ({}, 1),
])
def test_what_the_device_answers_over_its_own_connection(device, change, number) -> None:
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"} | change
    reply = asyncio.run(m5stack_mcp.answer(device.sim, message))
    assert (reply and reply["id"]) == number


def test_led_color_reaches_telemetry(device: Device) -> None:
    device.call("set_led_color", red=168, blue=5)
    assert device.run(0.15)["leds"][0][0] in range(70, 110)  # fades in 0.3 s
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
    # The device does not escape the message.
    device.call("create_reminder", duration_seconds=1, message='say "hi"')
    assert device.call("get_reminders") == (
        '[{"id": 3, "duration_ms": 1000, "message": "say "hi"", "repeat": false}]'
    )
    device.call("create_reminder", message="")
    assert "Time's up!" in device.call("get_reminders")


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
    assert len(listed) == 18
    assert user == [
        "self.get_system_info",
        "self.reboot",
        "self.upgrade_firmware",
        "self.screen.get_info",
        "self.screen.snapshot",
        "self.screen.preview_image",
        "self.assets.set_download_url",
    ]


def test_system_info_names_the_device(device: Device) -> None:
    result = device.rpc(
        "tools/call", {"name": "self.get_system_info", "arguments": {}}
    )["result"]
    info = json.loads(result["content"][0]["text"])
    assert info["uuid"] == device.sim.memory.uuid
    assert info["flash_size"] == 16777216  # 16 MB in its sdkconfig.defaults
    assert info["display"] == {"monochrome": False, "width": 320, "height": 240}
    # The device calls a signal "strong" from -60 dBm on, as get_device_status does here.
    assert -60 <= info["board"]["rssi"] < 0
    assert _status(device)["network"]["signal"] == "strong"


def test_the_list_says_which_arguments_are_required(device: Device) -> None:
    tools = device.rpc("tools/list", {"withUserTools": True})["result"]["tools"]
    required = {t["name"]: t["inputSchema"].get("required") for t in tools}
    assert {name: names for name, names in required.items() if names is not None} == {
        "self.audio_speaker.set_volume": ["volume"],
        "self.screen.set_brightness": ["brightness"],
        "self.screen.set_theme": ["theme"],
        "self.camera.take_photo": ["question"],
        "self.screen.snapshot": ["url"],
        "self.screen.preview_image": ["url"],
        "self.assets.set_download_url": ["url"],
    }


@pytest.mark.parametrize("tool, arguments", [
    ("self.audio_speaker.set_volume", {"volume": 10}),
    ("self.screen.set_brightness", {"brightness": 10}),
    ("self.robot.set_head_angles", {"yaw": 10}),
    ("self.robot.set_led_color", {"red": 10}),
    ("self.robot.stop_reminder", {"id": 1}),
])
def test_tools_without_a_result_say_true(device: Device, tool: str, arguments: dict) -> None:
    result = device.rpc("tools/call", {"name": tool, "arguments": arguments})["result"]
    assert result["content"] == [{"type": "text", "text": "true"}]


def test_the_pages_are_told_at_once_what_a_tool_changed(device: Device, monkeypatch) -> None:
    messages = []

    async def keep(message: dict) -> None:
        messages.append(message)

    monkeypatch.setattr(device.sim, "_broadcast", keep)
    device.rpc("tools/call", {
        "name": "self.screen.set_brightness", "arguments": {"brightness": 37},
    })
    states = [m for m in messages if m["type"] == contract.MSG_STATE]
    assert [m["brightness"] for m in states] == [37]


# -- pictures ---------------------------------------------------------------- #
def _with_page(
    scenario: Callable[[SimLoop, str], Awaitable[None]], bodies: dict[str, bytes]
) -> list[dict]:
    """Run ``scenario`` with a page that draws and a web server; return what it showed."""
    shown: list[dict] = []

    async def main() -> None:
        async def page(message: dict) -> None:
            shown.append(message)
            if message["type"] == contract.MSG_TAKE_SNAPSHOT:
                sim.snapshot_taken(message["id"], b"\xff\xd8screen")

        async def web(reader, writer) -> None:
            head = await reader.readuntil(b"\r\n\r\n")
            path = head.split()[1].decode()
            if b"chunked" in head.lower():
                received = await reader.readuntil(b"\r\n0\r\n\r\n")
                bodies["received"] = received
            answer = bodies[path]
            writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\n")
            writer.write(b"Content-Length: %d\r\n\r\n" % len(answer) + answer)
            await writer.drain()
            writer.close()

        sim = SimLoop(page, profile="m5stack")
        server = await asyncio.start_server(web, "127.0.0.1", 0)
        async with server:
            port = server.sockets[0].getsockname()[1]
            await scenario(sim, f"http://127.0.0.1:{port}")

    run(main())
    return shown


async def _ask(sim: SimLoop, method: str, **params) -> dict:
    message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return await m5stack_mcp.answer(sim, message)


async def _use(sim: SimLoop, tool: str, **arguments) -> str:
    """The text of the result, or that of the error."""
    reply = await _ask(sim, "tools/call", name=tool, arguments=arguments)
    if "error" in reply:
        assert reply["error"]["code"] == m5stack_mcp.TOOL_FAILED
        return reply["error"]["message"]
    return reply["result"]["content"][0]["text"]


def test_photo_is_sent_to_the_vision_service() -> None:
    bodies = {"/vision": b'{"text": "bars"}', "/silent": b""}

    async def scenario(sim: SimLoop, web: str) -> None:
        tool = "self.camera.take_photo"
        assert "not set" in await _use(sim, tool, question="?")
        for path, answer in (
            ("/vision", '{"text": "bars"}'),
            ("/silent", "Empty image service response"),
        ):
            vision = {"url": web + path}
            await _ask(sim, "initialize", capabilities={"vision": vision})
            assert await _use(sim, tool, question="何?") == answer
            assert "何?".encode() in bodies["received"]
        await _ask(sim, "initialize", capabilities={"vision": {"url": "nowhere"}})
        assert "Failed to connect" in await _use(sim, tool, question="?")
        sim.reset()
        assert "not set" in await _use(sim, tool, question="?")

    shown = _with_page(scenario, bodies)
    assert contract.MSG_PREVIEW_IMAGE in [m["type"] for m in shown]


def test_an_answer_about_a_photo_may_not_take_too_long(monkeypatch) -> None:
    monkeypatch.setattr(m5stack_pictures, "_MAX_ANSWER_S", 0.0)

    async def scenario(sim: SimLoop, web: str) -> None:
        sim.vision_service = (web + "/vision", "")
        answer = await _use(sim, "self.camera.take_photo", question="?")
        assert answer == "Image service response timed out"

    _with_page(scenario, {"/vision": b"{}"})


def test_snapshot_is_uploaded() -> None:
    bodies = {"/": b""}

    async def scenario(sim: SimLoop, web: str) -> None:
        tool = "self.screen.snapshot"
        assert await _use(sim, tool, url=web + "/") == "true"
        assert b"\xff\xd8screen" in bodies["received"]
        assert "Failed to open URL" in await _use(sim, tool, url="file:///etc/hosts")

    _with_page(scenario, bodies)


def test_only_png_images_are_shown() -> None:
    png = io.BytesIO()
    Image.new("RGB", (8, 8)).save(png, "PNG")
    bodies = {"/png": png.getvalue(), "/jpeg": b"\xff\xd8\xff\xe0", "/empty": b""}

    async def scenario(sim: SimLoop, web: str) -> None:
        tool = "self.screen.preview_image"
        for path in ("/jpeg", "/empty"):
            assert "is invalid" in await _use(sim, tool, url=web + path)
        assert sim.state_message()["preview_shown"] is False
        assert await _use(sim, tool, url=web + "/png") == "true"
        assert sim.state_message()["preview_shown"] is True
        sim.reset()
        assert sim.state_message()["preview_shown"] is False

    shown = _with_page(scenario, bodies)
    images = [m["image"] for m in shown if m["type"] == contract.MSG_PREVIEW_IMAGE]
    assert images == ["data:image/png;base64," + base64.b64encode(png.getvalue()).decode()]


def test_pages_play_sound_effects() -> None:
    messages: list[dict] = []

    async def main() -> None:
        async def page(message: dict) -> None:
            messages.append(message)

        sim = SimLoop(page, profile="m5stack")
        sim.create_reminder(0, "お茶", False)
        await _use(sim, "self.camera.take_photo", question="?")
        running = asyncio.create_task(sim.run())
        await asyncio.sleep(0.2)
        running.cancel()

    run(main())
    sounds = [m for m in messages if m["type"] == contract.MSG_SOUND]
    assert sounds == [
        {"type": "sound", "name": "shutter", "volume": 70},
        {"type": "sound", "name": "notification", "volume": 70},
    ]


def test_list_starts_at_the_cursor(device: Device) -> None:
    def names(**params) -> list[str]:
        tools = device.rpc("tools/list", params)["result"]["tools"]
        return [t["name"] for t in tools]

    everything = names()
    assert names(cursor="") == names(cursor=3) == everything
    assert names(cursor="self.robot.get_reminders") == [
        "self.robot.get_reminders",
        "self.robot.stop_reminder",
    ]
    assert names(cursor="self.assets.set_download_url", withUserTools=True) == [
        "self.assets.set_download_url"
    ]
    for cursor in ("self.none", "self.reboot"):  # unknown; only user tools from there on
        assert device.rpc("tools/list", {"cursor": cursor})["error"] == {
            "code": -32603,
            "message": "Failed to add tool  because of payload size limit",
        }


@pytest.mark.parametrize("params, message", [
    (None, "Missing params"),
    ({}, "Missing tool name"),
    ({"name": 5}, "Missing tool name"),
    ({"name": "self.reboot", "arguments": []}, "Invalid arguments: expected object"),
    ({"name": "Self.reboot"}, "Unknown tool: Self.reboot"),
])
def test_calls_that_name_no_tool(device: Device, params, message: str) -> None:
    error = {"code": -32602, "message": message}
    assert device.rpc("tools/call", params)["error"] == error


@pytest.mark.parametrize("message", [
    {"id": True}, {"id": None}, {"id": 1.5}, {"params": []}, {"params": None},
    {"jsonrpc": "1.0"}, {"method": 5}, {"jsonrpc": None},
])
def test_messages_that_the_server_refuses(device: Device, message: dict) -> None:
    good = {"jsonrpc": "2.0", "id": "text", "method": "tools/list"}
    answer = device.http.post("/mcp", json=good)
    assert answer.status_code == 200 and answer.json()["id"] == "text"
    assert device.http.post("/mcp", json=good | message).status_code == 400


@pytest.mark.parametrize("origin, status", [
    ("http://127.0.0.1", 200), ("https://[::1]:5", 200), ("null", 403), ("http://[x", 403),
    ("http://localhost.evil.example", 403),
])
def test_origins(device: Device, origin: str, status: int) -> None:
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    answer = device.http.post("/mcp", json=message, headers={"Origin": origin})
    assert answer.status_code == status


def test_the_other_general_tools(device: Device) -> None:
    def call(tool: str, **arguments) -> str:
        params = {"name": f"self.{tool}", "arguments": arguments}
        return device.rpc("tools/call", params)["result"]["content"][0]["text"]

    assert [call("screen.set_theme", theme=t) for t in ("light", "dark", "red")] == [
        "true", "true", "false",
    ]
    assert json.loads(call("get_device_status"))["screen"]["theme"] == "light"
    assert json.loads(call("screen.get_info")) == {
        "width": 320, "height": 240, "monochrome": False,
    }
    assert call("assets.set_download_url", url="http://x/a") == "true"
    assert device.sim.memory["assets_url"] == "http://x/a"


@pytest.mark.parametrize("value, stored", [(100, 100), (0, 0), (99.9, 99), (-0.5, 0)])
def test_numbers_become_whole(device: Device, value: float, stored: int) -> None:
    params = {"name": "self.audio_speaker.set_volume", "arguments": {"volume": value}}
    assert device.rpc("tools/call", params)["result"]["isError"] is False
    assert device.sim.output_volume == stored
    for wrong in (-1, 101, 1e300):
        params["arguments"]["volume"] = wrong
        assert "volume" in device.rpc("tools/call", params)["error"]["message"]
    assert device.sim.output_volume == stored


def test_angles_lose_their_decimals(device: Device, monkeypatch) -> None:
    monkeypatch.setattr(m5stack_mcp, "read_head", lambda *_pose: (299, -19))
    assert json.loads(device.call("get_head_angles")) == {"yaw": 29, "pitch": -1}


def test_the_values_of_arguments_that_are_left_out(device: Device) -> None:
    """As the device announces them."""
    tools = device.rpc("tools/list", {"withUserTools": True})["result"]["tools"]
    found = {
        (tool["name"].rpartition(".")[2], name): kind["default"]
        for tool in tools
        for name, kind in tool["inputSchema"]["properties"].items()
        if "default" in kind
    }
    # The device gives its description of the address as its value; ours has other words.
    assert isinstance(found.pop(("upgrade_firmware", "url")), str)
    assert found == {
        ("set_head_angles", "yaw"): -9999, ("set_head_angles", "pitch"): -9999,
        ("set_head_angles", "speed"): 150, ("snapshot", "quality"): 80,
        ("set_led_color", "red"): 0, ("set_led_color", "green"): 0, ("set_led_color", "blue"): 0,
        ("create_reminder", "duration_seconds"): 60, ("create_reminder", "message"): "Time's up!",
        ("create_reminder", "repeat"): False, ("stop_reminder", "id"): -1,
    }
