"""Tests for the emulator as used in other projects' tests (emulator.py)."""

from __future__ import annotations

import contextlib
import json
import socket
import threading
import time

import httpx
import pytest
from websockets.sync.client import connect

from stackchan_sim import emulator
from stackchan_sim.emulator import Emulator
from stackchan_sim.web import llm
from stackchan_sim.web.simloop import SimLoop


@pytest.fixture
def stackchan_options() -> dict:
    return {"speed": 20}


def test_app_can_check_what_the_robot_did(stackchan) -> None:
    httpx.get(f"{stackchan.api_url}/speech", params={"say": "こんにちは"})
    assert stackchan.status().last_speech == "こんにちは"
    status = stackchan.wait_until(lambda status: not status.speaking)
    assert (status.speech_text, status.expression) == ("", "neutral")
    assert [e["title"] for e in stackchan.traffic()] == ["GET /speech?say=こんにちは"]


def test_mcp_moves_the_head_and_other_languages_can_read_it(stackchan) -> None:
    arguments = {"yaw": 30, "pitch": 20, "speed": 500}
    call = {"name": "self.robot.set_head_angles", "arguments": arguments}
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}
    assert "result" in httpx.post(stackchan.mcp_url, json=request).json()
    stackchan.wait_until(lambda status: abs(status.pan_deg + 30) < 1)
    status = httpx.get(f"{stackchan.dashboard_url}/api/status.json").json()
    assert status["pan_deg"] == pytest.approx(-30, abs=1.5)
    assert (status["expression"], status["leds"][0]) == ("neutral", [0, 0, 0])


def test_chat_never_uses_the_llm_of_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("STACKCHAN_LLM_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("STACKCHAN_LLM_API_KEY", "x")

    async def answer(messages) -> str:
        assert stackchan.status().speech_text == "考え中…"
        return f"{messages[-1]['content']}ですね"

    for backend, spoken in ((None, "晴れ"), (answer, "晴れですね")):
        with Emulator(speed=20, chat_backend=backend) as stackchan:
            httpx.get(f"{stackchan.api_url}/chat", params={"text": "晴れ"})
            assert stackchan.status().last_speech == spoken
            with connect(stackchan.dashboard_url.replace("http", "ws") + "/ws") as ws:
                ws.send(json.dumps({"type": "user_utterance", "text": "雨"}))
                expected = spoken.replace("晴れ", "雨")
                stackchan.wait_until(lambda status: status.last_speech == expected)


def test_urls_can_be_connected_to_when_serving_every_address() -> None:
    with Emulator(host="0.0.0.0") as stackchan:
        assert stackchan.api_url.startswith("http://127.0.0.1:")
        assert httpx.get(f"{stackchan.api_url}/inline").status_code == 200


def test_wait_gives_up_with_the_current_state(stackchan) -> None:
    with pytest.raises(TimeoutError, match="expression='neutral'"):
        stackchan.wait_until(lambda status: status.expression == "sad", timeout=0.05)


def test_port_in_use_is_reported_and_nothing_is_left_running() -> None:
    with socket.create_server(("127.0.0.1", 0)) as taken:
        emulator = Emulator(port=taken.getsockname()[1])
        with pytest.raises(OSError):
            emulator.start()
    with Emulator() as stackchan:
        url = stackchan.dashboard_url
        assert httpx.get(f"{url}/healthz").json() == {"ok": True}
    with pytest.raises(httpx.ConnectError):
        httpx.get(f"{url}/healthz")
    with pytest.raises(RuntimeError):
        stackchan.status()
    assert "stackchan-emulator" not in [t.name for t in threading.enumerate()]


@pytest.mark.parametrize("speed", [0, -1, 1.5])
def test_speed_must_be_a_whole_number(speed) -> None:
    with pytest.raises(ValueError):
        SimLoop(None, speed=speed)


def _raw_request(url: str, request: str) -> bytes:
    host, port = url.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port)), timeout=5) as sock:
        sock.sendall(request.encode())
        return b"".join(iter(lambda: sock.recv(4096), b""))


def test_requests_that_only_the_device_accepts_or_drops(stackchan) -> None:
    answer = _raw_request(
        stackchan.api_url, "GET /speech?say=こんにちは HTTP/1.1\r\nHost: x\r\n\r\n"
    )
    assert answer.startswith(b"HTTP/1.1 200") and answer.endswith(b"OK")
    assert stackchan.status().last_speech == "こんにちは"
    form = '--b\r\nContent-Disposition: form-data; name="say"\r\n\r\nx\r\n--b--\r\n'
    kind = 'Content-Type: multipart/form-data; boundary="b"'  # quotes are not removed
    head = f"POST /speech HTTP/1.1\r\nHost: x\r\n{kind}\r\nContent-Length: {len(form)}"
    assert _raw_request(stackchan.api_url, f"{head}\r\n\r\n{form}") == b""
    assert stackchan.status().last_speech == "こんにちは"
    assert "応答せずに切断" in stackchan.traffic()[-1]["result"]


def test_old_http_versions_and_head_get_a_body(stackchan) -> None:
    answer = _raw_request(stackchan.api_url, "HEAD /inline HTTP/1.0\r\n\r\n")
    assert answer.startswith(b"HTTP/1.0 200 OK\r\n")
    assert answer.endswith(b"this works as well")


def test_a_body_that_stops_is_given_up(stackchan) -> None:
    head = "POST /role_set HTTP/1.1\r\nHost: x\r\nContent-Length: 60\r\n\r\nshort"
    assert _raw_request(stackchan.api_url, head) == b""


def test_others_wait_for_a_connection_until_it_is_closed(stackchan) -> None:
    host, port = stackchan.api_url.removeprefix("http://").split(":")

    def answer_time() -> float:
        started = time.perf_counter()
        assert httpx.get(f"{stackchan.api_url}/inline", timeout=9).status_code == 200
        return time.perf_counter() - started

    assert answer_time() < 0.5
    with socket.create_connection((host, int(port)), timeout=5) as silent:
        time.sleep(0.05)
        assert 0.7 < answer_time() < 1.6
        assert silent.recv(10) == b""
    with socket.create_connection((host, int(port)), timeout=5) as partial:
        partial.sendall(b"GET /inline HTTP/1.1\r\nHost: x\r\n")
        assert 0.7 < answer_time() < 1.6
        assert partial.recv(10) == b""
    with socket.create_connection((host, int(port)), timeout=5) as open_after_answer:
        open_after_answer.sendall(b"GET /inline HTTP/1.1\r\nHost: x\r\n\r\n")
        assert open_after_answer.recv(4096)
        assert 1.6 < answer_time() < 2.6
    with socket.create_connection((host, int(port)), timeout=5):
        pass  # leaves at once
    assert answer_time() < 0.5


def test_a_request_is_handled_although_its_sender_gave_up(stackchan) -> None:
    httpx.get(f"{stackchan.api_url}/speech", params={"say": "長い話" * 20})
    with pytest.raises(httpx.ReadTimeout):
        httpx.get(f"{stackchan.api_url}/speech?say=next", timeout=0.05)
    stackchan.wait_until(lambda status: status.last_speech == "next")


def test_wait_until_sees_what_is_over_before_the_next_look(monkeypatch):
    monkeypatch.setattr(emulator, "_POLL_S", 0.3)  # a busy computer
    with Emulator(speed=100) as stackchan:
        httpx.get(f"{stackchan.api_url}/speech", params={"say": "はい"})  # 2.4 ms long
        stackchan.wait_until(lambda status: not status.speaking)
        talk = threading.Timer(0.1, httpx.get, [f"{stackchan.api_url}/speech?say=あ"])
        talk.start()
        assert stackchan.wait_until(lambda status: status.speaking, 2).last_speech == "あ"
        talk.join()
    assert not stackchan._sim.watchers


def test_wait_until_looks_in_the_order_of_time():
    times = []
    with Emulator(speed=100) as stackchan:
        sim = stackchan._sim
        sim.watchers.append(  # changes in every frame
            lambda: sim.show_face("neutral" if sim.expression else "sad")
        )
        stackchan.wait_until(lambda status: times.append(status.t) or status.t > 60)
    assert times == sorted(times)


def test_an_answer_that_cannot_be_spoken_keeps_it_busy() -> None:
    asked = []

    async def chat(messages: list[dict]) -> str:
        asked.append([(m["role"], m["content"]) for m in messages if m["content"]])
        return "はい"

    with Emulator(speed=20, chat_backend=chat) as robot:

        def ask(text: str) -> str:
            page = httpx.get(f"{robot.api_url}/chat", params={"text": text}).text
            return page.partition("<body>")[2].partition("</body>")[0]

        def say(text: str) -> str:
            return httpx.get(f"{robot.api_url}/speech", params={"say": text}).text

        robot.set_speech_fails(True)
        assert say("あ") == "OK"
        status = robot.status()
        assert (status.expression, status.speaking, status.last_speech) == ("happy", False, "")
        assert [ask("a"), ask("b")] == ["はい", "busy"]  # /speech alone does not block it
        robot.set_speech_fails(False)
        assert ask("c") == "busy"
        say("い")
        assert ask("d") == "はい"
    # Every other text counts as its own.
    assert asked[-1] == [
        ("user", "a"), ("assistant", "はい"), ("user", "b"), ("assistant", "c"), ("user", "d"),
    ]


def _chat(robot: Emulator, text: str) -> str:
    page = httpx.get(f"{robot.api_url}/chat", params={"text": text}).text
    return page.partition("<body>")[2].partition("</body>")[0]


def test_an_ordinary_function_can_answer() -> None:
    robot = None
    seen = []

    def answer(messages: list[dict]) -> str:
        seen.append(robot.status().expression)  # the simulation goes on meanwhile
        return "はい、" + messages[-1]["content"]

    with Emulator(speed=20, chat_backend=answer) as robot:
        assert _chat(robot, "a") == "はい、a"
    assert seen == ["doubt"]


def test_the_reason_of_a_failed_answer_is_told(capsys) -> None:
    def broken(messages: list[dict]) -> str:
        raise RuntimeError("my-secret-key")

    with Emulator(speed=20, chat_backend=broken) as robot:
        assert _chat(robot, "a") == "わかりません"
        entry = next(e for e in robot.traffic() if e["channel"] == "llm")
    assert (entry["ok"], entry["response"]) == (False, "RuntimeError が起きました")
    assert "in broken" in capsys.readouterr().err  # its place in the function


@pytest.mark.parametrize("firmware", ["ai-stackchan2", "ai-stackchan-ex"])
@pytest.mark.parametrize(
    "answer, reason",
    [
        (lambda _messages: next(iter([])), "StopIteration"),
        (lambda _messages: 5, "int"),
        (lambda _messages: {"content": "a"}, "dict"),
        (lambda _messages: b"a", "bytes"),
    ],
)
def test_functions_that_do_not_give_a_text(firmware, answer, reason) -> None:
    with Emulator(speed=20, firmware=firmware, chat_backend=answer) as robot:
        page = httpx.get(f"{robot.api_url}/chat", params={"text": "a"}, timeout=5)
        assert page.status_code == 200
        told = [e["response"] for e in robot.traffic() if e["channel"] == "llm"]
        assert len(told) == 1 and reason in told[0]


def test_a_function_that_never_answers_does_not_keep_the_emulator() -> None:
    begun, release = threading.Event(), threading.Event()

    def answer(_messages: list[dict]) -> str:
        begun.set()
        release.wait(20)
        return "a"

    robot = Emulator(speed=20, chat_backend=answer)
    robot.start()

    def ask() -> None:
        with contextlib.suppress(httpx.HTTPError):
            _chat(robot, "a")

    asking = threading.Thread(target=ask, daemon=True)
    asking.start()
    assert begun.wait(5)
    stopping = time.perf_counter()
    try:
        robot.stop()
        assert time.perf_counter() - stopping < 10
    finally:
        release.set()
    asking.join(5)


def test_a_failure_of_the_function_is_told_without_secrets(capsys) -> None:
    def broken(_messages: list[dict]) -> str:
        request = httpx.Request("POST", "http://me:my-password@h/x?key=my-key")
        httpx.Response(500, request=request).raise_for_status()
        return ""

    with Emulator(speed=20, chat_backend=broken) as robot:
        assert _chat(robot, "a") == "わかりません"
        log = str(robot.traffic())
    terminal = capsys.readouterr().err
    assert "in broken" in terminal
    assert "my-" not in log + terminal


@pytest.mark.parametrize(
    "options, message",
    [
        ({"profile": "m5"}, "profile は .*m5stack.*'m5'"),
        ({"firmware": "foo"}, "firmware は ai-stackchan2.*'foo'"),
        ({"product_app": "dancing"}, "product_app は .*dance.*'dancing'"),
        ({"chat_backend": "x"}, "chat_backend には関数"),
    ],
)
def test_a_wrong_option_is_told_with_the_right_ones(options, message) -> None:
    with pytest.raises((ValueError, TypeError), match=message):
        Emulator(**options)


@pytest.mark.parametrize("firmware", ["ai-stackchan2", "ai-stackchan-ex"])
def test_the_address_of_a_failed_request_is_told_without_secrets(
    monkeypatch, capsys, firmware
) -> None:
    with Emulator() as other:  # answers 404 on the dashboard's port
        port = other.dashboard_url.rpartition(":")[2]
        monkeypatch.setenv("STACKCHAN_LLM_BASE_URL", f"http://me:my-password@127.0.0.1:{port}/v1")
        monkeypatch.setenv("STACKCHAN_LLM_API_KEY", "my-secret-key")
        with Emulator(speed=20, firmware=firmware, chat_backend=llm.from_env()) as robot:
            _chat(robot, "a")
            log = robot.traffic()
    reason = next(e["response"] for e in log if e["channel"] == "llm")
    assert f"が返りました: http://127.0.0.1:{port}/v1/v1/chat/completions" in reason
    assert "/v1 は要りません" in reason
    terminal = capsys.readouterr().err
    assert reason in terminal
    assert "my-" not in str(log) + terminal
