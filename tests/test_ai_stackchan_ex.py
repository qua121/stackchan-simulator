import asyncio

import httpx
import pytest
from virtual_time import run

from stackchan_sim.emulator import Emulator
from stackchan_sim.web import contract
from stackchan_sim.web.ai_stackchan_ex import ExScreen, Robot, tools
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
    assert status.speech_text == "AI Stack-chan"  # as at the start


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
    with pytest.raises(ValueError, match="firmware は ai-stackchan2、"):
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


def test_the_pages_never_show_a_screen_brighter_than_at_the_start(robot) -> None:
    for brightness, shown in ((255, 100), (127, 100), (63, 50)):
        robot.set_brightness(brightness)
        assert robot.sim.state_message()["brightness"] == shown


def test_a_restart_hides_the_window_and_tells_the_pages(robot) -> None:
    told = []

    async def keep(message: dict) -> None:
        told.append((message["type"], robot.sim.panel))

    robot.sim._broadcast = keep
    robot.sim.panel = "window"
    run(robot.restart())
    assert told == [(contract.MSG_STATE, "")]


def test_the_head_looks_around_only_while_it_speaks(robot) -> None:
    seen = []

    async def look() -> None:
        seen.append(robot.sim.head_fixed)

    robot.sim.wait_until_silent = look
    run(robot.speech("はい"))
    assert (seen, robot.sim.head_fixed) == ([False], True)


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

    run(start())


def test_a_page_ignores_the_areas_of_others(robot) -> None:
    screen = ExScreen(robot)
    run(screen.press(contract.AREA_VOLUME_UP))
    run(screen.press(contract.AREA_BATTERY))  # only on AI_StackChan2
    assert (robot.volume, robot.sim.occupied) == (120, False)
    with pytest.raises(ValueError, match="unknown screen area"):
        run(screen.press("x"))


def test_deleting_a_wake_word_frees_its_number(robot) -> None:
    robot.set_wake_words([0, 1, 2])
    tools.call(robot, "delete_wakeword", {"idx": 1})
    tools.call(robot, "delete_wakeword", {"idx": 7})  # there is none
    assert robot.wake_words == [0, 2]


def test_reset_returns_to_the_first_page(robot) -> None:
    screen = ExScreen(robot)
    run(screen.press(contract.AREA_NEXT_PAGE))
    assert robot.sim.state_message()["page"] == contract.PAGE_STATUS
    robot.sim.reset()
    assert robot.sim.state_message()["page"] == contract.PAGE_TALK


def test_the_code_stays_on_the_next_page(robot) -> None:
    async def scenario() -> None:
        screen = ExScreen(robot)
        robot.url = "http://x"
        await screen.press(contract.AREA_QR)
        await screen.press(contract.AREA_NEXT_PAGE)
        assert screen._panel() == "http://x"
        await screen.press(contract.AREA_PREVIOUS_PAGE)
        assert screen._panel() == ""
        await screen.press(contract.AREA_NEXT_PAGE)
        assert screen._panel().startswith("Firmware Version")

    run(scenario())


@pytest.mark.parametrize(
    ("kind", "center", "offset", "shift"),
    [
        ("PWM", (90, 90), (0, 0), (0, 0)),
        ("RT_DYN_XL330", (180, 5), (0, 3), (0, 3)),
        ("DYN_XL330", (190, 270), (0, 0), (10, 0)),
        ("M5_SCS", (150, 90), (0, 0), (0, 0)),
        ("M5_SCS", (155, 80), (0, 0), (5, -10)),
        ("SCS", (400, 40000), (0, 0), (150, -150)),  # 0-300 deg; not 16 bits: 0
        ("SCS", (5, 150), (-10, 0), (-150, 0)),
    ],
)
def test_saved_centre_shifts_the_head_from_the_next_start(
    robot, kind, center, offset, shift
) -> None:
    servo = {"center": dict(zip("xy", center)), "offset": dict(zip("xy", offset))}
    robot.config.save({"basic": {"servo": servo, "servo_type": kind}})
    assert robot.sim.head_shift == (0, 0)
    robot.sim.reset()
    assert robot.sim.head_shift == shift


def test_the_face_slides_out_before_the_page_changes(robot) -> None:
    screen = ExScreen(robot)

    async def turn() -> list[tuple[str, int]]:
        seen = []
        for area in (contract.AREA_NEXT_PAGE, contract.AREA_PREVIOUS_PAGE):
            press = asyncio.create_task(screen.press(area))
            await asyncio.sleep(0.1)
            state = robot.sim.state_message()
            seen.append((state["page"], state["page_turn"]))
            await press
        return seen

    assert run(turn()) == [("talk", 1), ("status", -1)]
    assert (robot.sim.page, robot.sim.page_turn) == ("talk", 0)
