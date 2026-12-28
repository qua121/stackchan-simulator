"""The web server that the AI_StackChan firmwares share (web/device_http.py), as an app."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import WebSocket
from fastapi.testclient import TestClient
from virtual_time import run

from stackchan_sim.web.device_http import HEAD, create_device_app, to_int
from stackchan_sim.web.esp32_http import CLOSE
from stackchan_sim.web.simloop import SimLoop


async def _noop(_msg: dict) -> None:
    return None


@pytest.fixture
def sim() -> SimLoop:
    return SimLoop(_noop)


@pytest.mark.parametrize(
    "text, number",
    [("5", 5), (" \t-12x", -12), ("+3", 3), ("", 0), ("x5", 0), ("4.9", 4), ("- 1", 0),
     ("2147483648", 2147483647), ("9" * 5000, 2147483647), ("-" + "9" * 5000, -2147483648),
     ("0" * 5000 + "3", 3)],
)
def test_numbers_are_read_as_far_as_they_go(text, number) -> None:
    assert to_int(text) == number


def _request(path: str = "/inline", method: str = "GET", **more) -> dict:
    return {
        "type": "http", "method": method, "path": path, "raw_path": path.encode(),
        "query_string": b"", "headers": [], **more,
    }


class _Sender:
    """Sends a request to the app without a network; ``parts`` are (time, body, more)."""

    def __init__(self, app, scope: dict, parts=((0, b"", False),)) -> None:
        self.answer: list[dict] = []
        self.closed = asyncio.Event()
        self._parts = list(parts)
        self._start = asyncio.get_running_loop().time()
        self.scope = {**scope, "extensions": {CLOSE: self.closed.set}}
        self.done = asyncio.ensure_future(app(self.scope, self._receive, self._send))

    async def _receive(self) -> dict:
        if not self._parts:
            await self.closed.wait()
            return {"type": "http.disconnect"}
        moment, body, more = self._parts[0]
        await asyncio.sleep(max(0, self._start + moment - asyncio.get_running_loop().time()))
        self._parts.pop(0)
        if body is None:
            return {"type": "http.disconnect"}
        return {"type": "http.request", "body": body, "more_body": more}

    async def _send(self, message: dict) -> None:
        self.answer.append(message)

    @property
    def text(self) -> str:
        return b"".join(m.get("body", b"") for m in self.answer).decode()


def test_requests_are_handled_one_at_a_time_and_after_the_speech(sim) -> None:
    done = []

    async def scenario() -> None:
        app = create_device_app(sim, "x")

        @app.get("/slow")
        async def slow() -> dict:
            await asyncio.sleep(0.5)
            done.append("slow")
            return {}

        task = asyncio.ensure_future(sim.run())
        await asyncio.sleep(0.02)
        sim.speak("あ")
        first = _Sender(app, _request("/slow"))
        second = _Sender(app, _request("/face", query_string=b"expression=4"))
        await asyncio.sleep(0.5)
        assert not done and sim.speaking
        await asyncio.sleep(0.5)
        assert not done and sim.expression == 0
        await asyncio.gather(first.done, second.done)
        assert done == ["slow"] and sim.expression == 4
        head = dict(first.answer[0]["headers"])
        assert head[b"connection"] == b"close"
        task.cancel()

    run(scenario())


def test_a_body_may_come_in_parts_but_not_after_a_second_of_silence(sim) -> None:
    async def scenario() -> None:
        app = create_device_app(sim, "x")
        head = _request("/face", "POST")
        kind = (b"content-type", b"application/x-www-form-urlencoded")

        def headers(size: int) -> dict:
            return {**head, "headers": [kind, (b"content-length", b"%d" % size)]}

        parts = ((0, b"expres", True), (0.9, b"sion", True), (1.8, b"=4", False))
        whole = _Sender(app, headers(12), parts)
        await whole.done
        assert (whole.text, sim.expression) == ("OK", 4)
        sim.set_expression(0)
        late = _Sender(app, headers(12), ((0, b"expression", True), (1.5, b"=4", False)))
        await late.done
        assert (late.text, sim.expression) == ("OK", 4)
        # It tries twice, before and after its turn.
        for parts in (((0, b"expression=2", True), (2.1, b"", False)), ((0, b"e", True), (0, None, 0))):
            broken = _Sender(app, headers(12), parts)
            await broken.done
            assert broken.closed.is_set() and broken.answer == []
            assert broken.scope["device.dropped"] is True
        assert sim.expression == 4

    run(scenario())


def test_a_device_that_is_off_does_not_answer(sim) -> None:
    off = True

    async def scenario() -> None:
        nonlocal off
        app = create_device_app(sim, "x", lambda: off)
        dropped = _Sender(app, _request())
        await dropped.done
        assert dropped.closed.is_set() and not dropped.answer
        off = False
        answered = _Sender(app, _request())
        await answered.done
        assert answered.text == "this works as well"

    run(scenario())


def test_without_its_own_protocol_the_reason_is_told(sim) -> None:
    client = TestClient(create_device_app(sim, "x", lambda: True))
    answer = client.get("/inline")
    assert (answer.status_code, answer.text) == (400, "no answer from the device: the device is off")


def test_unknown_methods_paths_and_the_last_arguments(sim) -> None:
    client = TestClient(create_device_app(sim, "x"))
    assert client.request("BREW", "/inline").text == "this works as well"
    assert client.get("/face/").status_code == 404
    assert client.get("/%66ace?expression=4").status_code == 404  # not decoded
    assert sim.expression == 0
    page = client.get("/none?a=1&b=")
    assert page.status_code == 404
    assert "File Not Found\n\nURI: /none\nMethod: GET\nArguments: 2\n a: 1\n b: \n<" in page.text
    assert page.headers["content-security-policy"] == "sandbox"
    assert "Method: GET" in client.request("BREW", "/none").text
    assert "Method: POST" in client.put("/none").text


def test_a_path_that_is_no_text_is_shown_as_far_as_possible(sim) -> None:
    async def scenario() -> str:
        sender = _Sender(create_device_app(sim, "x"), _request(raw_path=b"/a\xff"))
        await sender.done
        return sender.text

    assert "URI: /a\ufffd\n" in run(scenario())


def test_expressions_out_of_range_change_nothing(sim) -> None:
    client = TestClient(create_device_app(sim, "x"))
    for value in ("5", "6", "-1", "99"):
        assert client.get("/face", params={"expression": value}).text == "OK"
        assert sim.expression == 5


def test_other_protocols_get_through(sim) -> None:
    app = create_device_app(sim, "x")

    @app.websocket("/ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()
        await socket.send_text("hi")

    with TestClient(app).websocket_connect("/ws") as socket:
        assert socket.receive_text() == "hi"


def test_the_start_of_the_pages_is_that_of_the_device_to_the_letter() -> None:
    assert HEAD == (
        '\n<!DOCTYPE html>\n<html lang="ja">\n<head>\n  <meta charset="UTF-8">\n'
        "  <title>AIｽﾀｯｸﾁｬﾝ</title>\n</head>"
    )
