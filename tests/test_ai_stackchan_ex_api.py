"""The HTTP API, the settings and the functions for the LLM, as in the firmware's
WebAPI.cpp, StackchanExConfig.cpp and FunctionCall.cpp."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from virtual_time import run

from stackchan_sim.web import contract
from stackchan_sim.web.ai_stackchan_ex import LiveRobot, Robot, create_ex_app, tools
from stackchan_sim.web.ai_stackchan_ex.config import Config
from stackchan_sim.web.device_http import HEAD
from stackchan_sim.web.device_memory import DeviceMemory
from stackchan_sim.web.simloop import SimLoop

SERVER = {"name": "m", "disabled": False, "url": "u", "port": 1}
DEFAULT_ROLE = "You are an AI robot named Stack-chan. Please speak in Japanese."


async def _ignore(_message: dict) -> None:
    pass


async def _echo(messages: list[dict[str, str]]) -> str:
    return messages[-1]["content"]


def _robot(memory: DeviceMemory | None = None) -> Robot:
    return Robot(SimLoop(_ignore, memory=memory), _echo)


@pytest.fixture
def robot() -> Robot:
    return _robot()


def _use(robot: Robot, scenario: Callable[[httpx.AsyncClient], Awaitable[None]]) -> None:
    """Without a socket, "no answer" is an answer with the code 400 that says so."""

    async def main() -> None:
        tasks = [asyncio.create_task(part.run()) for part in (robot.sim, robot)]
        transport = httpx.ASGITransport(app=create_ex_app(robot))
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://robot") as client:
                await scenario(client)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    run(main())


def _parts(answer: httpx.Response) -> tuple[int, str, str]:
    return answer.status_code, answer.headers["content-type"], answer.text


def _text(body: str, code: int = 200) -> tuple[int, str, str]:
    return code, "text/plain", body


# -- pages ----------------------------------------------------------------- #
@pytest.mark.parametrize(
    "path, kind, holds",
    [
        ("/", "text/html", 'href="/config.html"'),
        ("/config.html", "text/html", 'src="/config.js"'),
        ("/config.js", "application/javascript", "/config/restart"),
        ("/personalize.html", "text/html", 'src="/personalize.js"'),
        ("/personalize.js", "application/javascript", "/role_set"),
    ],
)
def test_the_settings_pages(robot, path, kind, holds) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        for method in ("GET", "POST"):  # registered without a method
            code, content_type, body = _parts(await client.request(method, path))
            assert (code, content_type) == (200, kind)
            assert holds in body

    _use(robot, scenario)


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/role_set"),
        ("PUT", "/config"),
        ("GET", "/config/restart"),
        ("GET", "/config/"),
        ("GET", "/role"),  # of AI_StackChan2, like the others
        ("GET", "/setting"),
        ("POST", "/apikey_set"),
    ],
)
def test_what_is_not_there(robot, method, path) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        code, kind, body = _parts(await client.request(method, path))
        assert (code, kind) == (404, "text/html")
        shown = "GET" if method == "GET" else "POST"
        assert body.startswith(f"{HEAD}<body>File Not Found\n\nURI: {path}\nMethod: {shown}\n")

    _use(robot, scenario)


# -- speech and conversation ------------------------------------------------ #
def test_speech_and_chat_accept_any_method_and_nothing_to_say(robot) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        for method in ("GET", "POST"):
            answer = await client.request(method, "/speech", params={"say": "あ", "voice": "9"})
            assert _parts(answer) == _text("OK")
            answer = await client.request(method, "/chat", params={"text": "い", "voice": "9"})
            assert _parts(answer) == (200, "text/html", f"{HEAD}<body></body>")
            assert robot.sim.last_speech == "い"
        assert _parts(await client.get("/speech")) == _text("OK")
        assert robot.sim.last_speech == "い"

    _use(robot, scenario)


def test_a_touch_cannot_begin_anything_during_a_speech(robot) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        speech = asyncio.create_task(client.get("/speech", params={"say": "こんにちは"}))
        async with asyncio.timeout(5):
            while not robot.sim.speaking:
                await asyncio.sleep(0.01)
        assert robot.sim.occupied
        await speech
        assert not robot.sim.occupied

    _use(robot, scenario)


def test_the_build_for_real_time_does_not_speak_for_others() -> None:
    robot = LiveRobot(SimLoop(_ignore), None)

    async def scenario(client: httpx.AsyncClient) -> None:
        refusal = "Speech API is disabled in the full-duplex experiment"
        assert _parts(await client.get("/speech", params={"say": "a"})) == _text(refusal, 503)
        ui = (await client.get("/config")).json()["ui"]
        assert ui == {"openaiServiceLabel": "OpenAI GPT-Live"}

    _use(robot, scenario)


@pytest.mark.parametrize("path", ["/speech?say=a", "/chat?text=a"])
def test_no_answer_when_the_power_goes_meanwhile(robot, path) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        tools.call(robot, "timer", {"time": 1, "action": "shutdown"})
        first = asyncio.create_task(client.get(path.replace("=a", "=" + "a" * 200)))
        answer = await first
        assert (answer.status_code, robot.off) == (400, True)
        assert "no answer from the device" in answer.text
        assert "the device is off" in (await client.get("/inline")).text

    _use(robot, scenario)


@pytest.mark.parametrize("path", ["/speech?say=", "/chat?text="])
def test_it_finishes_what_it_says_when_nobody_waits_for_the_answer(robot, path) -> None:
    async def scenario(_client: httpx.AsyncClient) -> None:
        gone = asyncio.Event()
        parts = [{"type": "http.request", "body": b"", "more_body": False}]

        async def receive() -> dict:
            if parts:
                return parts.pop()
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(_message: dict) -> None:
            pass

        path_, query = path.split("?")
        request = asyncio.create_task(create_ex_app(robot)({
            "type": "http", "method": "GET", "path": path_, "raw_path": path_.encode(),
            "query_string": (query + "a" * 20).encode(), "headers": [],
        }, receive, send))
        async with asyncio.timeout(5):
            while not robot.sim.speaking:
                await asyncio.sleep(0.01)
        gone.set()
        await asyncio.sleep(0.1)
        assert robot.sim.speaking and robot.sim.occupied
        await request
        assert robot.sim.last_speech == "a" * 20
        assert not robot.sim.speaking and not robot.sim.occupied

    _use(robot, scenario)


def test_an_empty_question_is_asked_too() -> None:
    asked = []

    async def answer(messages: list[dict[str, str]]) -> str:
        asked.append(messages[-1])
        return "はい"

    robot = Robot(SimLoop(_ignore), answer)

    async def scenario(client: httpx.AsyncClient) -> None:
        assert (await client.get("/chat")).status_code == 200
        assert asked == [{"role": "user", "content": ""}]

    _use(robot, scenario)


# -- role and memory --------------------------------------------------------- #
def test_the_role(robot) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        assert _parts(await client.get("/role_get")) == _text(DEFAULT_ROLE)
        text = 'あなたは "猫" です。\n<b>'
        kind = {"content-type": "text/plain"}
        answer = await client.post("/role_set", content=text.encode(), headers=kind)
        assert _parts(answer) == _text("Role set successful")
        assert _parts(await client.post("/role_get")) == _text(text)
        await client.post("/role_set")  # without a body the device takes the one before
        assert _parts(await client.get("/role_get")) == _text(text)
        assert _parts(await client.post("/role_set")) == _text("Role set successful")
        assert _parts(await client.get("/role_get")) == _text(DEFAULT_ROLE)
        await client.post("/role_set", data={"plain": "犬"})  # as a form
        assert _parts(await client.get("/role_get")) == _text("犬")
        await client.post("/role_set", data={"role": "鳥"})  # which it does not know
        assert _parts(await client.get("/role_get")) == _text(DEFAULT_ROLE)

    _use(robot, scenario)


def test_settings_never_get_into_the_file_or_the_log_by_a_detour(tmp_path) -> None:
    """Without a body the device takes the one before, also that of another page."""
    file = tmp_path / "memory.json"
    robot = _robot(DeviceMemory(file))
    settings = json.dumps(
        {"sec": {"wifi": {"password": "wifi-secret"}, "apikey": {"aiservice": "key-secret"}}}
    )
    only_wifi = json.dumps({"sec": {"wifi": {"ssid": "home", "password": "wifi-secret"}}})
    kind = {"content-type": "application/json"}

    async def scenario(client: httpx.AsyncClient) -> None:
        for body in (settings, only_wifi):
            assert (await client.post("/config", content=body, headers=kind)).status_code == 200
            assert _parts(await client.post("/role_set")) == _text("Role set successful")
            assert _parts(await client.get("/role_get")) == _text(body)
            await client.post("/config", content=body, headers=kind)
            assert (await client.post("/nothing")).status_code == 404
            assert (await client.post("/config/", content=body, headers=kind)).status_code == 404

    _use(robot, scenario)
    assert "servo" in file.read_text("utf-8")
    assert "secret" not in file.read_text("utf-8")
    assert "secret" not in json.dumps(robot.sim.traffic.entries)
    assert "secret" not in str(DeviceMemory(file)["ex_role"])


def test_the_memory(robot) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        assert _parts(await client.get("/memory_get")) == _text("User Info: ")
        robot.set_user_info("猫が好き")
        assert _parts(await client.get("/memory_get")) == _text("User Info: 猫が好き")
        assert _parts(await client.get("/memory_clear")) == _text("Memory clear successful")
        assert _parts(await client.get("/memory_get")) == _text("User Info: ")

    _use(robot, scenario)


def test_without_an_llm(robot) -> None:
    robot.config.save({"ex": {"llm": {"type": 1}}})
    robot.sim.reset()

    async def scenario(client: httpx.AsyncClient) -> None:
        for method, path in (
            ("POST", "/role_set"),
            ("GET", "/role_get"),
            ("GET", "/memory_get"),
            ("GET", "/memory_clear"),
        ):
            answer = await client.request(method, path, content=b"x" if method == "POST" else None)
            assert _parts(answer) == _text("LLM is not ready", 503)
        starts = robot.start_count
        assert "the device crashed" in (await client.get("/chat", params={"text": "a"})).text
        assert robot.start_count > starts
        assert _parts(await client.get("/speech", params={"say": "a"})) == _text("OK")

    _use(robot, scenario)
    assert robot.role == DEFAULT_ROLE


# -- settings ---------------------------------------------------------------- #
def test_the_settings_before_and_after_the_first_save(robot) -> None:
    axes = {
        "pin": {"x": 33, "y": 32},
        "offset": {"x": 0, "y": 0},
        "center": {"x": 90, "y": 90},
        "lower_limit": {"x": 0, "y": 60},
        "upper_limit": {"x": 180, "y": 90},
    }
    want = {
        "source": "none",
        "complete": False,
        "ui": {"openaiServiceLabel": "OpenAI Realtime"},
        "sec": {
            "wifi": {"ssid": "********", "password": "********"},  # of the file that comes with it
            "apikey": {"aiservice": "********", "tts": "********", "stt": "********"},
        },
        "basic": {"servo": axes, "takao_base": False, "servo_type": "PWM"},
        "ex": {"llm": {"type": 0, "enableMemory": False, "mcpServers": []}},
    }

    async def scenario(client: httpx.AsyncClient) -> None:
        code, kind, body = _parts(await client.get("/config"))
        assert (code, kind) == (200, "application/json")
        assert body == json.dumps(want, ensure_ascii=False, separators=(",", ":"))  # in this order
        assert _parts(await client.post("/config", content=b"{}")) == (
            200, "application/json", '{"status":"ok"}'
        )
        empty = {group: dict.fromkeys(names, "") for group, names in want["sec"].items()}
        saved = {**want, "source": "spiffs", "complete": True, "sec": empty}
        assert (await client.get("/config")).json() == saved

    _use(robot, scenario)


@pytest.mark.parametrize(
    "body, reason",
    [
        (b"", "JSON parse error: EmptyInput"),
        (b"{", "JSON parse error: IncompleteInput"),
        (b"{]", "JSON parse error: InvalidInput"),
        (b"[" * 101 + b"]" * 101, "JSON parse error: TooDeep"),
        (b'{"ex":{"llm":{"mcpServers":{}}}}', "llm.mcpServers must be an array"),
        (b'{"ex":{"llm":{"mcpServers":false}}}', "llm.mcpServers must be an array"),
    ],
)
def test_refused_settings_change_nothing(robot, body, reason) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        before = (await client.get("/config")).text
        kind = {"content-type": "application/json"}
        answer = await client.post("/config", content=body, headers=kind)
        assert _parts(answer) == _text(reason, 400)
        assert (await client.get("/config")).text == before

    _use(robot, scenario)


def test_the_settings_count_after_the_restart(robot) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        await client.post("/config", json={"ex": {"llm": {"type": 3}}})
        assert (await client.get("/role_get")).status_code == 200
        started, clock = robot.sim.t, asyncio.get_running_loop().time
        asked, restarts = clock(), []
        robot.sim.on_reset.append(lambda: restarts.append(clock() - asked))
        assert _parts(await client.post("/config/restart")) == _text("Restarting")
        assert restarts == [pytest.approx(0.2, abs=0.03)]  # time for the answer to arrive
        assert (await client.get("/role_get")).status_code == 503
        assert robot.sim.t < started + 5  # it began again

    _use(robot, scenario)


def _refusal(robot: Robot, servers: list) -> str:
    before = robot.config.document()
    with pytest.raises(ValueError) as caught:
        robot.config.save({"ex": {"llm": {"mcpServers": servers}}})
    assert robot.config.document() == before
    return str(caught.value)


@pytest.mark.parametrize(
    "change, reason",
    [
        (None, " must be an object"),
        ({"name": None}, ".name is required"),
        ({"name": ""}, ".name is required"),
        ({"name": 5}, ".name is required"),
        ({"name": "\0x"}, ".name is required"),
        ({"disabled": None}, ".disabled must be true or false"),
        ({"disabled": 0}, ".disabled must be true or false"),
        ({"url": None}, ".url is required"),
        ({"url": ""}, ".url is required"),
        ({"port": "80"}, ".port must be an integer"),
        ({"port": 80.0}, ".port must be an integer"),
        ({"port": True}, ".port must be an integer"),
        ({"port": 2**31}, ".port must be an integer"),
        ({"port": 0}, ".port must be from 1 to 65535"),
        ({"port": 65536}, ".port must be from 1 to 65535"),
        ({"name": "", "disabled": 0, "url": "", "port": 0}, ".name is required"),
        ({"disabled": 0, "url": "", "port": 0}, ".disabled must be true or false"),
        ({"url": "", "port": 0}, ".url is required"),
    ],
)
def test_refused_mcp_servers(robot, change, reason) -> None:
    wrong = "x" if change is None else {**SERVER, **change}
    assert _refusal(robot, [SERVER, wrong]) == f"llm.mcpServers[1]{reason}"


def test_at_most_five_mcp_servers(robot) -> None:
    servers = [{**SERVER, "port": port} for port in (1, 2, 3, 4, 65535)]
    robot.config.save({"ex": {"llm": {"mcpServers": servers}}})
    assert robot.config.llm["mcpServers"] == servers
    reason = "llm.mcpServers must contain at most 5 servers"
    assert _refusal(robot, [*servers, "x"]) == reason  # before the servers are looked at


def test_settings_may_be_nested_a_hundred_times(robot) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        kind = {"content-type": "application/json"}
        answer = await client.post("/config", content=b"[" * 100 + b"]" * 100, headers=kind)
        assert answer.status_code == 200

    _use(robot, scenario)


@pytest.mark.parametrize("given, kept", [
    (7, 7), (-(2**31), -(2**31)), (2**31 - 1, 2**31 - 1),
    (2**31, 33), ("10", 33), (True, 33), (1.5, 33), (None, 33),
])
def test_a_number_of_the_servos(robot, given, kept) -> None:
    robot.config.save({"basic": {"servo": {"pin": {"x": given}}}})
    assert robot.config.document()["basic"]["servo"]["pin"] == {"x": kept, "y": 32}


@pytest.mark.parametrize("given, kept", [
    (-1, -1), (5, 5), (99, 99), ("3", 0), (1.0, 0), (2**31, 0), (True, 0),
])
def test_the_number_of_the_llm(robot, given, kept) -> None:
    robot.config.save({"ex": {"llm": {"type": given}}})
    assert robot.config.document()["ex"]["llm"]["type"] == kept


@pytest.mark.parametrize("given", [1, "true", None, [True]])
def test_what_is_not_true_is_false(robot, given) -> None:
    robot.config.save({"basic": {"takao_base": given}, "ex": {"llm": {"enableMemory": given}}})
    document = robot.config.document()
    assert document["basic"]["takao_base"] is document["ex"]["llm"]["enableMemory"] is False


@pytest.mark.parametrize("given", [None, [], "x", 5, {"sec": 1, "basic": [], "ex": "x"}])
def test_settings_of_another_kind_give_the_defaults(robot, given) -> None:
    robot.config.save({"basic": {"takao_base": True}, "ex": {"llm": {"type": 3}}})
    robot.config.save(given)
    document = robot.config.document()
    assert document["basic"]["takao_base"] is False
    assert document["basic"]["servo"]["pin"] == {"x": 33, "y": 32}
    assert document["ex"]["llm"] == {"type": 0, "enableMemory": False, "mcpServers": []}


@pytest.mark.parametrize(
    "given, kept",
    [
        ('a "b" \\n: #', 'a "b" \\n: #'),
        ("007", "007"),
        ("true", "true"),
        (" a\t", " a\t"),
        ("a\nb", "a b"),
        ("a \r\n\t b", "a b"),
        ("a\n\n\rb", "a\n\nb"),
        ("a\n", "a "),
        # Unicode has three more line breaks, of which two stay.
        ("a\u0085b", "a b"),
        ("a \u2028 b", "a\u2028b"),
        ("a\u2029\nb", "a\u2029\nb"),
        ("a\n\u2028b", "a\u2028b"),
        ("a\0b", "a"),
        ("\n---", " ---"),  # not a line of its own, as the quotation mark follows
        ("\n---a", " ---a"),
        ("\n ---\n", " --- "),
        (5, ""),
        (None, ""),
    ],
)
def test_strings_as_they_come_back_from_the_file(robot, given, kept) -> None:
    robot.config.save(
        {"sec": {"wifi": {"ssid": given}, "apikey": {"stt": given}}, "basic": {"servo_type": given}}
    )
    document = robot.config.document()
    assert document["sec"]["wifi"] == {"ssid": kept, "password": ""}
    assert document["sec"]["apikey"] == {"aiservice": "", "tts": "", "stt": kept}
    assert document["basic"]["servo_type"] == (kept or "PWM")


@pytest.mark.parametrize(
    "place, text",
    [
        ("sec", "\x01"), ("sec", "a\x7f"), ("sec", "\x9f"), ("sec", "\ufffe"),
        ("sec", "a\n---\nb"), ("sec", "a\r... b"), ("basic", "\x01"), ("ex", "\x01"),
    ],
)
def test_text_that_the_file_cannot_hold_crashes_the_device(robot, place, text) -> None:
    given = {
        "sec": {"sec": {"apikey": {"aiservice": text}}},
        "basic": {"basic": {"servo_type": text}},
        "ex": {"ex": {"llm": {"mcpServers": [{**SERVER, "name": text}]}}},
    }[place]

    async def scenario(client: httpx.AsyncClient) -> None:
        before, starts = (await client.get("/config")).text, robot.start_count
        assert "the device crashed" in (await client.post("/config", json=given)).text
        assert robot.start_count > starts
        assert (await client.get("/config")).text == before

    _use(robot, scenario)


def test_the_reason_of_that_crash_is_told_without_the_text(robot, server_log) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        await client.post("/config", json={"sec": {"apikey": {"aiservice": "key-1\x01"}}})
        entries = str(robot.sim.traffic.entries)
        assert "設定ファイルを壊す文字" in entries
        assert "設定ファイルを壊す文字" in server_log.text
        assert "key-1" not in entries

    _use(robot, scenario)


@pytest.mark.parametrize(
    "stored", ["{", "[1", '{"llm":{"mcpServers":5}}', '{"llm":{"mcpServers":[{}]}}']
)
def test_a_broken_file_counts_as_none(stored) -> None:
    memory = DeviceMemory()
    memory.store(ex_config=stored)
    document = Config(memory).document()
    assert (document["source"], document["complete"]) == ("none", False)
    assert document["ex"]["llm"] == {"type": 0, "enableMemory": False, "mcpServers": []}


def test_the_settings_outlast_the_simulator_but_for_the_secrets(tmp_path) -> None:
    given = {
        "sec": {"wifi": {"ssid": "home"}},
        "basic": {"servo": {"pin": {"x": 1}}, "takao_base": True, "servo_type": "SCS"},
        "ex": {"llm": {"type": 4, "enableMemory": True, "mcpServers": [SERVER]}},
    }
    first = Config(DeviceMemory(tmp_path / "m.json"))
    first.save(given)
    again = Config(DeviceMemory(tmp_path / "m.json")).document()
    assert again["sec"]["wifi"]["ssid"] == ""
    assert {**again, "sec": None} == {**first.document(), "sec": None}
    assert again["basic"]["servo"]["pin"] == {"x": 1, "y": 32}


def test_lines_are_joined_only_once() -> None:
    memory = DeviceMemory()
    config = Config(memory)
    config.save({"basic": {"servo_type": "a\n\n\nb"}})
    assert config.document()["basic"]["servo_type"] == "a\n\nb"
    assert Config(memory).document()["basic"]["servo_type"] == "a\n\nb"


def test_the_document_is_a_copy(robot) -> None:
    robot.config.document()["ex"]["llm"]["type"] = 3
    assert robot.config.document()["ex"]["llm"]["type"] == 0


# -- functions --------------------------------------------------------------- #
@pytest.mark.parametrize(
    "value, level",
    [
        (0, 0), (255, 255), (-1, 0), (256, 255), (99.9, 99), (True, 1), (False, 0),
        (2**31 - 1, 255), (2**31, 0), (-(2**31) - 1, 0),
        ("42", 42), ("+7", 7), ("4.9", 4), ("1e2", 100), (".5e1", 5),
        ("", 0), (".", 0), ("x", 0), ("42px", 0), (" 42", 0), ("42 ", 0), ("1_0", 0), ("４２", 0),
        ("0x10", 0), ("nan", 0), ("inf", 0), ("1e999", 0), ("9999999999", 0), ("9" * 5000, 0),
        (None, 0), ([5], 0), ({"a": 5}, 0),
    ],
)
def test_the_levels_and_how_numbers_are_read(robot, value, level) -> None:
    said = tools.call(robot, "set_volume", {"volume": value})
    assert (said, robot.volume) == (f"音量を{level}に設定しました。", level)
    said = tools.call(robot, "set_brightness", {"brightness": value})
    assert (said, robot.brightness) == (f"画面の明るさを{level}に設定しました。", level)
    said = tools.call(robot, "get_volume", {})
    assert said == f"Current speaker volume is {level} (0-255)."
    said = tools.call(robot, "get_brightness", {})
    assert said == f"Current display brightness is {level} (0-255)."


@pytest.mark.parametrize("args", [None, [], "x", 5, {}])
def test_without_arguments_numbers_are_zero(robot, args) -> None:
    assert tools.call(robot, "set_volume", args) == "音量を0に設定しました。"


def test_the_long_memory(robot) -> None:
    call = {"memory": "猫が好き"}
    assert tools.call(robot, "update_memory", call) == "Memory is disabled."
    assert robot.user_info == "User Info: "
    robot.config.save({"ex": {"llm": {"enableMemory": True}}})
    assert tools.call(robot, "update_memory", call) == "Memory is disabled."  # until a restart
    robot.sim.reset()
    assert tools.call(robot, "update_memory", call) == "Memory update successful."
    assert robot.user_info == "User Info: 猫が好き"
    assert tools.call(robot, "update_memory", {"memory": 5}) == "Memory update successful."
    assert robot.user_info == "User Info: "


def test_the_timer_and_its_answers(robot) -> None:
    alarm = {"time": 90, "action": "alarm"}
    assert tools.call(robot, "timer", {"time": 5, "action": "dance"}) == ""
    assert robot.timer is None
    assert tools.call(robot, "timer", alarm) == "アラーム設定成功。"
    for other in (alarm, {}):  # the action is not even looked at
        assert tools.call(robot, "timer", other) == "別のタイマーを実行中です。"
    said = tools.call(robot, "timer_change", {"time": 30})
    assert (said, robot.timer) == ("タイマーの設定時間を30秒に変更しました。", (30, "alarm"))
    assert tools.call(robot, "timer_change", {}) == "タイマーをキャンセルしました。"
    said = tools.call(robot, "timer", {"time": 60, "action": "shutdown"})
    assert (said, robot.timer) == ("60秒後にパワーオフします。", (60, "shutdown"))


@pytest.mark.parametrize(
    "seconds, period",
    [(1, 1), (-1, 4294966.296), (4294967, 4294967), (4294968, 0.704), (2**31 - 1, 4294966.296)],
)
def test_the_timer_counts_milliseconds_in_32_bits(robot, seconds, period) -> None:
    tools.call(robot, "timer", {"time": seconds, "action": "alarm"})
    assert robot.timer.end == pytest.approx(period)


@pytest.mark.parametrize(
    "name, args",
    [
        ("timer", {"time": 5}),
        ("timer", {"time": 5, "action": 1}),
        ("timer", {"time": 0, "action": "shutdown"}),
        ("timer", {"time": 536870912, "action": "alarm"}),  # 0 in 32 bits
        ("timer", {"time": -(2**31) - 1, "action": "alarm"}),  # no int: 0
        ("timer_change", {"time": 0}),
    ],
)
def test_timers_that_crash_the_device(robot, name, args) -> None:
    with pytest.raises(tools.Crash):
        tools.call(robot, name, args)
    assert robot.timer is None


def test_a_running_timer_cannot_get_a_time_of_zero(robot) -> None:
    tools.call(robot, "timer", {"time": 5, "action": "alarm"})
    with pytest.raises(tools.Crash):
        tools.call(robot, "timer_change", {"time": 536870912})


def test_the_time_is_that_of_japan(robot, monkeypatch) -> None:
    now = datetime(2027, 1, 2, 20, 5, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(tools, "datetime", Clock)
    said = [tools.call(robot, name, {}) for name in ("get_date", "get_time", "get_week")]
    assert said == ["2027年1月3日", "5時5分", "日曜日"]
    now += timedelta(days=1)
    assert tools.call(robot, "get_week", {}) == "月曜日"


def test_the_functions_for_the_wake_word(robot) -> None:
    robot.set_wake_words([0, 1])
    said = tools.call(robot, "register_wakeword", {})
    assert said == "ウェイクワードを登録します。合図の後にウェイクワードを発声してください。"
    assert tools.call(robot, "wakeword_enable", {}) == "ウェイクワードを有効化しました。"
    assert robot.wake_word_tools == {contract.AREA_WAKEWORD, contract.AREA_WAKEWORD_NEW}
    said = tools.call(robot, "delete_wakeword", {"idx": 1})
    assert (said, robot.wake_words) == ("ウェイクワード#1を削除しました。", [0])
    assert tools.call(robot, "delete_wakeword", {"idx": -1}) == "ウェイクワード#-1を削除しました。"


@pytest.mark.parametrize("name", ["neutral", "happy", "sleepy", "doubt", "sad", "angry"])
def test_the_face_of_the_build_for_real_time(name) -> None:
    robot = LiveRobot(SimLoop(_ignore), None)
    said = tools.call(robot, "set_avatar_expression", {"expression": name.upper()})
    assert said == f"Avatar expression set to {name}."
    assert contract.EXPRESSION_BY_INDEX[robot.sim.expression] == name


def test_faces_that_there_are_not(robot) -> None:
    live = LiveRobot(SimLoop(_ignore), None)
    live.sim.set_expression(1)
    call = {"expression": "Wink"}
    assert tools.call(live, "set_avatar_expression", call) == "Unknown avatar expression: wink"
    for args in ({}, {"expression": 5}):
        said = tools.call(live, "set_avatar_expression", args)
        assert said == "Avatar expression is missing."
    assert live.sim.expression == 1
    assert tools.call(robot, "set_avatar_expression", {"expression": "happy"}) == ""
