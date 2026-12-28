"""Tests for the conversation, the functions and the timer of AI_StackChan_Ex when it talks
in turns (ChatGPT.cpp, FunctionCall.cpp and AiStackChanMod.cpp of the device)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable

import httpx
import pytest
from virtual_time import run

from stackchan_sim.web import contract
from stackchan_sim.web.ai.base import UnreadableReply
from stackchan_sim.web.ai.llm_openai import OpenAICompatChat
from stackchan_sim.web.ai_stackchan_ex import Robot, tools
from stackchan_sim.web.ai_stackchan_ex.mcp_client import McpClient
from stackchan_sim.web.ai_stackchan_ex.robot import PoweredOff
from stackchan_sim.web.simloop import SimLoop

THINKING = ("doubt", "考え中…")
UNKNOWN, ERROR = "わかりません", "エラーです"


def _reply(message: object) -> str:
    return json.dumps({"choices": [{"message": message}]})


def _says(text: str) -> str:
    return _reply({"content": text})


def _calls(name: object, arguments: object = "{}") -> str:
    return _reply({"content": None, "function_call": {"name": name, "arguments": arguments}})


class Llm(OpenAICompatChat):
    """Gives one answer after the other: a text, or a status and a text."""

    def __init__(self, *answers: str | tuple[int, str] | Exception) -> None:
        super().__init__("http://llm.invalid", "k", "m")
        self.answers = list(answers)
        self.requests: list[dict] = []

    async def post(self, document, api_key=None) -> httpx.Response:
        self.requests.append(json.loads(json.dumps(document)))
        await asyncio.sleep(0.5)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, text = answer if isinstance(answer, tuple) else (200, answer)
        request = httpx.Request("POST", "http://llm.invalid")
        return httpx.Response(status, text=text, request=request)

    def history(self) -> list[tuple]:
        """What the last request tells after the three texts of the system."""
        messages = self.requests[-1]["messages"]
        assert [m["role"] for m in messages[:3]] == ["system"] * 3
        return [tuple(m.values()) for m in messages[3:]]


class Device:
    def __init__(self, chat) -> None:
        self.shown: list[tuple[str, str]] = []
        self.sounds: list[str] = []
        self.spoken: list[str] = []
        self.sim = SimLoop(self._keep)
        self.sim.watchers.append(self._look)
        self.robot = Robot(self.sim, chat)

    async def _keep(self, message: dict) -> None:
        if message["type"] == "sound":
            self.sounds.append(message["name"])

    def _look(self) -> None:
        seen = (contract.EXPRESSION_BY_INDEX[self.sim.expression], self.sim.speech_text)
        if seen not in self.shown[-1:]:
            self.shown.append(seen)
        if self.sim.speaking and self.sim.spoken_text not in self.spoken[-1:]:
            self.spoken.append(self.sim.spoken_text)


def _use(scenario: Callable[[Device], Awaitable[None]], chat=None) -> None:
    async def main() -> None:
        device = Device(chat)
        tasks = [asyncio.create_task(part.run()) for part in (device.sim, device.robot)]
        await asyncio.sleep(0.1)
        try:
            await scenario(device)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    run(main())


def _config(device: Device, **llm) -> None:
    device.robot.config.save({"ex": {"llm": llm}})
    device.sim.reset()


# -- conversation ---------------------------------------------------------- #
def test_it_thinks_and_then_speaks_without_showing_the_answer() -> None:
    llm = Llm(_says("はい\nどうぞ"))

    async def scenario(device: Device) -> None:
        await device.robot.chat("やあ")
        assert device.shown == [
            ("neutral", "AI Stack-chan"), THINKING, ("happy", ""), ("neutral", ""),
        ]
        assert device.spoken == ["はい どうぞ"]
        assert not device.sim.speaking and not device.sim.occupied
        assert device.sim.head_fixed

    _use(scenario, llm)
    assert llm.history() == [("user", "やあ")]
    assert llm.requests[0]["model"] == "m"
    assert llm.requests[0]["functions"] == tools.FUNCTIONS


@pytest.mark.parametrize(
    "answer, says",
    [
        ((500, _says("a")), UNKNOWN),
        ((301, _says("a")), UNKNOWN),
        ((200, ""), UNKNOWN),
        (httpx.ConnectError("x"), UNKNOWN),
        ("{", ERROR),
        ("<html>", ERROR),
        ((201, _says("a")), "a"),
    ],
)
def test_answers_that_cannot_be_used(answer, says) -> None:
    llm = Llm(answer, _says("b"))

    async def scenario(device: Device) -> None:
        await device.robot.chat("x")
        assert device.spoken == [says]
        failure = [("sad", says)] if says != "a" else []
        assert device.shown[1:] == [THINKING, *failure, ("happy", ""), ("neutral", "")]
        await device.robot.chat("y")

    _use(scenario, llm)
    assert llm.history() == [("user", "x"), ("assistant", says), ("user", "y")]


@pytest.mark.parametrize(
    "answer, says",
    [
        *[(text, ERROR) for text in ("{}", "[]", "5", '{"choices": []}', '{"choices": [{}]}')],
        *[(_reply(m), ERROR) for m in ("a", {}, {"content": 5}, {"function_call": "a"})],
        (_calls(5), ""),
        (_calls("", "{}"), ""),
        (_calls("", ""), ERROR),
    ],
)
def test_an_answer_with_neither_text_nor_a_function(answer, says) -> None:
    llm = Llm(answer)

    async def scenario(device: Device) -> None:
        await device.robot.chat("x")
        assert device.spoken == ([says] if says else [])
        assert len(llm.requests) == 1

    _use(scenario, llm)


@pytest.mark.parametrize(
    "answer, reason",
    [
        ("", "応答が空です"),
        ("<html>", "応答が JSON ではありません"),
        ('{"choices": []}', "応答に文も関数もありません"),
        (_calls("get_volume", "{"), "関数の引数が JSON ではありません"),
        ((500, "x"), "HTTP 500 が返りました: http://llm.invalid"),
        (httpx.InvalidURL("Invalid port: 'my-password'"), "LLM サーバーの住所が正しくありません"),
        (_says("a"), None),
        (_calls("get_volume"), None),
    ],
)
def test_the_reason_of_a_failure_is_told(answer, reason) -> None:
    async def scenario(device: Device) -> None:
        await device.robot.chat("x")
        told = [e["response"] for e in device.sim.traffic.entries if e["channel"] == "llm"]
        assert told == ([reason] if reason else [])

    _use(scenario, Llm(answer, _says("b")))


def test_a_text_goes_before_a_function() -> None:
    message = {"content": "", "function_call": {"name": "set_volume", "arguments": '{"volume":1}'}}

    async def scenario(device: Device) -> None:
        await device.robot.chat("x")
        assert (device.spoken, device.robot.volume) == ([], 120)

    _use(scenario, Llm(_reply(message)))


def test_the_result_of_a_function_goes_back_and_is_forgotten_then() -> None:
    llm = Llm(_calls("set_volume", '{"volume": 9}'), _says("a"), _says("b"))

    async def scenario(device: Device) -> None:
        await device.robot.chat("x")
        assert device.robot.volume == 9
        assert llm.history() == [
            ("user", "x"), ("function", "set_volume", "音量を9に設定しました。"),
        ]
        await device.robot.chat("y")

    _use(scenario, llm)
    assert llm.history() == [("user", "x"), ("assistant", "a"), ("user", "y")]


def test_arguments_that_cannot_be_read() -> None:
    llm = Llm(_calls("set_volume", "{"), _calls("get_volume", None), _says("a"))

    async def scenario(device: Device) -> None:
        await device.robot.chat("x")
        assert device.robot.volume == 120
        assert device.shown.count(("sad", ERROR)) == 2

    _use(scenario, llm)
    assert llm.history()[1:] == [
        ("function", "set_volume", ERROR), ("function", "get_volume", ERROR),
    ]


@pytest.mark.parametrize("answer, says", [((500, ""), UNKNOWN), ("{", ERROR)])
def test_a_failure_after_a_function_counts_as_its_result(answer, says) -> None:
    llm = Llm(_calls("get_volume"), answer, _says("a"))

    async def scenario(device: Device) -> None:
        await device.robot.chat("x")
        assert device.spoken == ["a"]

    _use(scenario, llm)
    assert llm.history()[-1] == ("function", "get_volume", says)


def test_ten_requests_for_one_question() -> None:
    llm = Llm(*[_calls("get_volume")] * 10, _says("a"))

    async def scenario(device: Device) -> None:
        await device.robot.chat("x")
        assert (len(llm.requests), device.spoken) == (10, [])
        await device.robot.chat("y")
        assert device.spoken == ["a"]

    _use(scenario, llm)
    assert llm.history() == [("user", "x"), ("user", "y")]


def test_the_history_keeps_twenty_messages() -> None:
    llm = Llm(*[_says(str(i)) for i in range(12)])

    async def scenario(device: Device) -> None:
        for i in range(12):
            await device.robot.chat(f"q{i}")

    _use(scenario, llm)
    history = llm.history()
    assert len(history) == 20
    assert (history[0], history[-1]) == (("assistant", "1"), ("user", "q11"))


def test_a_function_of_an_mcp_server_goes_first() -> None:
    class Server:
        tools = [{"name": "get_volume"}]
        calls: list[tuple] = []

        def has(self, name: str) -> bool:
            return name == "get_volume"

        async def call(self, name: str, args: object) -> str:
            self.calls.append((name, args))
            return "from the server"

    llm = Llm(_calls("get_volume", '{"a": 1}'), _calls("get_week"), _says("a"))

    async def scenario(device: Device) -> None:
        device.robot._servers = [Server()]
        await device.robot.chat("x")

    _use(scenario, llm)
    assert Server.calls == [("get_volume", {"a": 1})]
    assert llm.history()[1] == ("function", "get_volume", "from the server")
    assert llm.history()[2][2].endswith("曜日")
    assert llm.requests[0]["functions"] == [*Server.tools, *tools.FUNCTIONS]


def test_a_service_of_ones_own_lacks_a_model() -> None:
    llm = Llm()

    async def scenario(device: Device) -> None:
        _config(device, type=4)
        await asyncio.sleep(0.1)
        start = device.sim.t
        device.shown.clear()
        await device.robot.chat("x")
        assert device.shown[0] == ("sad", "モデル未設定")
        assert device.sim.t - start == pytest.approx(1.5, abs=0.1)
        assert (llm.requests, device.spoken) == ([], [])

    _use(scenario, llm)


def test_a_service_that_this_build_lacks() -> None:
    async def scenario(device: Device) -> None:
        _config(device, type=3)
        with pytest.raises(tools.Crash):
            await device.robot.chat("x")

    _use(scenario, Llm())


@pytest.mark.parametrize(
    "failure, says",
    [
        (UnreadableReply("x"), ERROR),
        (json.JSONDecodeError("x", "", 0), ERROR),
        (RuntimeError("x"), UNKNOWN),
        (None, None),
    ],
)
def test_a_function_of_the_developer_as_the_llm(failure, says) -> None:
    async def chat(messages: list[dict]) -> str | None:
        assert messages[-1] == {"role": "user", "content": "x"}
        if failure:
            raise failure
        return None

    async def scenario(device: Device) -> None:
        await device.robot.chat("x")
        assert device.spoken == ([says] if says else [])
        assert [text for face, text in device.shown if face == "sad"] == device.spoken
        failed = [e["title"] for e in device.sim.traffic.entries if not e["ok"]]
        assert failed == (["エラー"] if says else [])

    _use(scenario, chat)


# -- memory ---------------------------------------------------------------- #
def test_the_memory_reaches_the_llm_after_a_restart() -> None:
    llm = Llm(_calls("update_memory", '{"memory": "猫"}'), *[_says("a")] * 3)

    def info() -> str:
        return llm.requests[-1]["messages"][2]["content"]

    async def scenario(device: Device) -> None:
        device.robot.set_role("猫")
        _config(device, enableMemory=True)
        await device.robot.chat("x")
        assert llm.requests[-1]["messages"][0]["content"] == "猫"
        assert info() == "User Info: "
        await device.robot.chat("y")
        assert info() == "User Info: "
        device.sim.reset()
        await device.robot.chat("z")
        assert info() == "User Info: 猫"
        assert llm.history() == [("user", "z")]

    _use(scenario, llm)


# -- timer ------------------------------------------------------------------ #
def test_the_countdown_and_the_alarm() -> None:
    async def scenario(device: Device) -> None:
        robot, sim = device.robot, device.sim
        robot.start_timer(2.5, tools.ALARM)
        await asyncio.sleep(1)
        assert sim.speech_text == "残り1秒"
        await asyncio.sleep(1.6)
        assert (sim.speech_text, sim.occupied, robot.timer) == ("", True, None)
        await asyncio.sleep(5.7)
        assert sim.occupied
        await asyncio.sleep(0.5)
        assert not sim.occupied
        assert device.sounds == [contract.SOUND_ALARM]

    _use(scenario)


def test_the_countdown_does_not_replace_what_the_robot_thinks() -> None:
    async def scenario(device: Device) -> None:
        device.robot.start_timer(20, tools.ALARM)
        await device.robot.chat("x")
        assert THINKING in device.shown
        assert not [s for s in device.shown if s[0] != "neutral" and "残り" in s[1]]

    _use(scenario, Llm(_says("a")))


def test_the_alarm_waits_for_the_talk_page_and_silence() -> None:
    async def scenario(device: Device) -> None:
        robot, sim = device.robot, device.sim
        sim.page, sim.speech_text = contract.PAGE_STATUS, "s"
        robot.start_timer(1, tools.ALARM)
        await asyncio.sleep(1.5)
        assert (sim.speech_text, robot.timer, device.sounds) == ("s", None, [])
        robot.start_timer(20, tools.ALARM)  # another one does not matter
        speech = asyncio.create_task(robot.speech("こんにちは、こんにちは"))
        await asyncio.sleep(0.1)
        sim.page = contract.PAGE_TALK
        await asyncio.sleep(0.2)
        assert sim.speaking and not device.sounds
        await speech
        await asyncio.sleep(0.1)
        assert device.sounds == [contract.SOUND_ALARM]

    _use(scenario)


def test_the_robot_says_good_night_and_goes_off_even_while_it_speaks() -> None:
    async def scenario(device: Device) -> None:
        robot, sim = device.robot, device.sim
        robot.start_timer(1, tools.SHUTDOWN)
        speech = asyncio.create_task(robot.until_off(robot.speech("あ" * 200)))
        await asyncio.sleep(1.1)
        assert (sim.speech_text, robot.off, sim.speaking) == ("おやすみなさい。", False, True)
        await asyncio.sleep(1.8)
        assert not robot.off
        await asyncio.sleep(0.35)
        assert robot.off
        with pytest.raises(PoweredOff):
            await speech
        assert (robot.off, robot.brightness, sim.speech_text) == (True, 0, "")
        sim.reset()
        assert (robot.off, robot.brightness) == (False, 127)

    _use(scenario)


def test_a_reset_during_the_good_night_keeps_the_robot_on() -> None:
    async def scenario(device: Device) -> None:
        device.robot.start_timer(1, tools.SHUTDOWN)
        await asyncio.sleep(2)
        device.sim.reset()
        await asyncio.sleep(3)
        assert not device.robot.off
        assert device.robot.brightness == 127

    _use(scenario)


def test_work_that_ends_before_the_power_does() -> None:
    async def scenario(device: Device) -> None:
        async def work() -> int:
            await asyncio.sleep(0.1)
            return 5

        async def broken() -> None:
            raise tools.Crash("x")

        async def endless() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                ended.append(True)

        ended: list[bool] = []
        assert await device.robot.until_off(work()) == 5
        with pytest.raises(tools.Crash):
            await device.robot.until_off(broken())
        device.robot.start_timer(1, tools.SHUTDOWN)
        with pytest.raises(PoweredOff):
            await device.robot.until_off(endless())
        await asyncio.sleep(0.1)
        assert ended

    _use(scenario)


# -- restart --------------------------------------------------------------- #
def test_a_restart_takes_its_time() -> None:
    async def scenario(device: Device) -> None:
        for kind, seconds in ((0, 4.0), (3, 1.0)):  # without an LLM there is no MCP either
            device.robot.config.save({"ex": {"llm": {"type": kind}}})
            await device.robot.restart()
            assert not device.robot.started and device.sim.occupied
            await asyncio.sleep(seconds - 0.1)
            assert not device.robot.started
            await asyncio.sleep(0.3)
            assert device.robot.started and not device.sim.occupied

    _use(scenario)


def test_a_restart_during_a_restart_begins_again() -> None:
    async def scenario(device: Device) -> None:
        for before in (0.5, 2.0):  # while it connects, and while it waits after that
            await device.robot.restart()
            await asyncio.sleep(before)
            await device.robot.restart()
            await asyncio.sleep(3.9)
            assert not device.robot.started
            await asyncio.sleep(0.3)
            assert device.robot.started and not device.sim.occupied

    _use(scenario)


def test_a_restart_while_a_server_answers(monkeypatch) -> None:
    async def slow(_client: McpClient) -> None:
        await asyncio.sleep(2)

    monkeypatch.setattr(McpClient, "connect", slow)
    server = {"name": "m", "disabled": False, "url": "127.0.0.1", "port": 1}

    async def scenario(device: Device) -> None:
        device.robot.config.save({"ex": {"llm": {"mcpServers": [server]}}})
        await device.robot.restart()
        await asyncio.sleep(2)
        await device.robot.restart()  # the first connection takes another second
        await asyncio.sleep(1 + 1 + 2 + 3 - 0.2)
        assert not device.robot.started
        await asyncio.sleep(0.5)
        assert device.robot.started and not device.sim.occupied

    _use(scenario)


def test_only_servers_that_are_on_are_connected_and_none_without_an_llm() -> None:
    servers = [
        {"name": name, "disabled": name == "off", "url": "u", "port": 1} for name in ("on", "off")
    ]

    async def ignore(_message: dict) -> None:
        return None

    for kind, connected in ((0, 1), (3, 0)):
        robot = Robot(SimLoop(ignore), None)
        robot.config.save({"ex": {"llm": {"type": kind, "mcpServers": servers}}})
        robot.sim.reset()
        assert len(robot._servers) == connected


def test_the_pages_are_told_at_once_what_a_function_or_the_timer_changed() -> None:
    states = []

    async def scenario(device: Device) -> None:
        async def keep(message: dict) -> None:
            if message["type"] == contract.MSG_STATE:
                states.append(message["brightness"])

        device.sim._broadcast = keep
        await device.robot.chat("x")
        assert states[0] == 50
        device.robot.start_timer(0.5, tools.SHUTDOWN)
        await asyncio.sleep(3)
        assert states[-1] == 0

    _use(scenario, Llm(_calls("set_brightness", '{"brightness": 63}'), _says("はい")))
