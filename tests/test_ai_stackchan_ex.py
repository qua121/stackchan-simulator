import asyncio

import httpx
import pytest

from stackchan_sim.emulator import Emulator
from stackchan_sim.web.ai_stackchan_ex import Robot, tools
from stackchan_sim.web.simloop import SimLoop


async def _ignore(_message: dict) -> None:
    pass


async def _echo(messages: list[dict[str, str]]) -> str:
    return messages[-1]["content"]


@pytest.fixture
def robot() -> Robot:
    return Robot(SimLoop(_ignore), _echo)


@pytest.fixture
def stackchan_options(tmp_path) -> dict:
    return {
        "firmware": "ai-stackchan-ex",
        "speed": 50,
        "memory_file": tmp_path / "memory.json",
    }


def test_speech_answers_when_it_is_over(stackchan) -> None:
    answer = httpx.get(f"{stackchan.api_url}/speech", params={"say": "こんにちは"})
    status = stackchan.status()
    assert (answer.text, status.speaking, status.last_speech) == ("OK", False, "こんにちは")
    assert status.speech_text == ""


def test_chat_hides_the_answer(stackchan) -> None:
    answer = httpx.get(f"{stackchan.api_url}/chat", params={"text": "やあ"})
    assert answer.text.endswith("<body></body>")
    assert stackchan.status().last_speech == "やあ"


def test_secrets_stay_out_of_the_file(stackchan, stackchan_options) -> None:
    given = {
        "sec": {"wifi": {"ssid": "home", "password": "pass-1"}, "apikey": {"aiservice": "key-1"}},
        "ex": {"llm": {"enableMemory": True}},
    }
    assert httpx.post(f"{stackchan.api_url}/config", json=given).json() == {"status": "ok"}
    config = httpx.get(f"{stackchan.api_url}/config").json()
    assert config["sec"]["apikey"]["aiservice"] == "key-1"
    assert not any("key-1" in str(entry) for entry in stackchan.traffic())
    stored = stackchan_options["memory_file"].read_text(encoding="utf-8")
    assert "enableMemory" in stored
    assert "pass-1" not in stored and "key-1" not in stored and "home" not in stored


def test_chat_without_an_llm_crashes_the_device(stackchan) -> None:
    url = stackchan.api_url
    httpx.post(f"{url}/config", json={"ex": {"llm": {"type": 3}}})
    httpx.post(f"{url}/config/restart")
    with pytest.raises(httpx.RemoteProtocolError):
        httpx.get(f"{url}/chat", params={"text": "x"})
    assert httpx.get(f"{url}/role_get").status_code == 503


def test_unknown_firmware() -> None:
    with pytest.raises(ValueError, match="unknown firmware"):
        Emulator(firmware="x")


def test_functions_are_all_implemented(robot) -> None:
    for function in tools.FUNCTIONS:
        if not function["name"].startswith("timer"):
            assert tools.call(robot, function["name"], {})
    assert tools.call(robot, "unknown", {}) == ""


def test_timer(robot) -> None:
    with pytest.raises(tools.Crash):
        tools.call(robot, "timer_change", {"time": 5})
    with pytest.raises(tools.Crash):
        tools.call(robot, "timer", {"time": 0, "action": "alarm"})
    tools.call(robot, "timer", {"time": "90", "action": "shutdown"})
    assert robot.timer == (90, "shutdown")
    tools.call(robot, "timer_change", {"time": 5.9})
    assert robot.timer == (5, "shutdown")
    tools.call(robot, "timer_change", {"time": 0})
    assert robot.timer is None


def test_dark_screen_and_reset(robot) -> None:
    tools.call(robot, "set_brightness", {"brightness": 0})
    assert robot.sim.state_message()["brightness"] == 0
    robot.sim.reset()
    assert (robot.brightness, robot.sim.state_message()["brightness"]) == (127, 100)


def test_requests_wait_for_the_mcp_servers(robot) -> None:
    server = {"name": "m", "disabled": False, "url": "127.0.0.1", "port": 1}
    robot.config.save({"ex": {"llm": {"mcpServers": [server]}}})
    assert not robot.sim.occupied

    async def start() -> None:
        robot.sim.reset()
        assert robot.sim.occupied
        robot.sim.reset()  # again, before the connection is made
        task = asyncio.create_task(robot.run())
        async with asyncio.timeout(5):
            while robot.sim.occupied:
                await asyncio.sleep(0.01)
        task.cancel()

    asyncio.run(start())
