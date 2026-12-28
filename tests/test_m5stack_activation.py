"""Tests for asking a configuration server for the conversation server."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable

import httpx
import pytest
from virtual_time import run

from stackchan_sim.web import contract, m5stack_activation, m5stack_agent, m5stack_firmware
from stackchan_sim.web.m5stack_agent import AgentClient
from stackchan_sim.web.simloop import SimLoop

pytestmark = pytest.mark.usefixtures("dead_proxy")


class Device:
    """A simulator whose configuration server gives ``answers``, the last one repeatedly."""

    def __init__(self, sim: SimLoop, agent: AgentClient, asked: list[str]):
        self.sim, self.agent, self.asked = sim, agent, asked

    async def wait(self, condition: Callable[[], bool]) -> None:
        async with asyncio.timeout(5):
            while not condition():
                await asyncio.sleep(0.01)

    async def ready(self) -> None:
        await self.wait(lambda: self.sim.conversation == contract.CONVERSATION_IDLE)

    async def press(self) -> None:
        self.agent._last_press = float("-inf")
        await self.agent.press()


def _boot(answers: list, scenario: Callable[[Device], Awaitable[None]], **options) -> None:
    async def noop(_message: dict) -> None:
        return None

    async def main() -> None:
        asked: list[str] = []

        async def answer(reader, writer) -> None:
            head = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
            size = int(head.split("content-length: ")[1].split("\r\n")[0])
            asked.append((await reader.readexactly(size)).decode())
            body = answers.pop(0) if len(answers) > 1 else answers[0]
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % len(data))
            writer.write(data)
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(answer, "127.0.0.1", 0)
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/ota/"
        sim = SimLoop(noop, profile="m5stack")
        agent = AgentClient(sim, config_url=url, **options)
        running = asyncio.create_task(agent.run())
        try:
            await scenario(Device(sim, agent, asked))
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
            server.close()

    run(main())


def test_settings_of_the_server_are_kept_and_its_token_is_not_shown() -> None:
    answer = {"websocket": {"url": "ws://127.0.0.1:1/x", "token": "secret", "version": 3, "on": True}}

    async def scenario(device: Device) -> None:
        assert device.sim.conversation == contract.CONVERSATION_ACTIVATING
        await device.ready()
        assert device.agent._settings == {
            "url": "ws://127.0.0.1:1/x", "token": "secret", "version": 3,
        }
        assert json.loads(device.asked[0])["board"]["name"] == "m5stack-stack-chan"
        shown = str(device.sim.traffic.entries)
        assert "ws://127.0.0.1:1/x" in shown
        assert "secret" not in shown

    _boot([answer], scenario)


@pytest.mark.parametrize("bad", [
    {"x": "\ud800"},
    b"<html>",
])
def test_an_unreadable_answer_is_a_failure(monkeypatch: pytest.MonkeyPatch, bad) -> None:
    monkeypatch.setattr(m5stack_agent, "_SECOND", 0.001)

    async def scenario(device: Device) -> None:
        await device.ready()
        assert len(device.asked) == 2
        assert device.agent._has_websocket

    _boot([bad, {"websocket": {"url": "ws://127.0.0.1:1"}}], scenario)


def test_odd_values_do_not_stop_the_device(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("_NOTICE_S", "_BEFORE_DOWNLOAD_S", "_AFTER_FAILURE_S"):
        monkeypatch.setattr(m5stack_firmware, name, 0.0)
    huge = b'{"firmware":{"version":"1","url":"http://127.0.0.1:1/","force":1e999}}'
    bad_port = {"firmware": {"version": "1", "url": "http://127.0.0.1:99999/", "force": 1}}
    empty = {"firmware": {"version": "1", "url": "", "force": 1}}

    async def scenario(device: Device) -> None:
        await device.ready()
        assert not device.sim.upgrading

    for answer in (huge, bad_port, empty):
        _boot([answer], scenario)


def test_an_odd_address_of_the_server_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario(device: Device) -> None:
        for url in ("http://127.0.0.1:99999/x", "http://xn--a/xyz", "short"):
            with pytest.raises(m5stack_activation.ConfigError):
                await m5stack_activation.fetch(device.sim, url)

    _boot([{}], scenario)


def test_secrets_in_other_places_are_not_shown() -> None:
    url = "ws://user:secret1@127.0.0.1:1/x?token=secret2"

    async def scenario(device: Device) -> None:
        await device.ready()
        await device.press()
        await device.wait(lambda: "Unable" in device.sim.speech_text)
        shown = str(device.sim.traffic.entries)
        assert "ws://127.0.0.1:1/x" in shown
        assert "secret" not in shown

    _boot([{"websocket": {"url": url, "access_token": "secret3"}}], scenario)


def test_the_last_address_is_kept_if_the_server_fails_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(m5stack_agent, "_SECOND", 0.0)
    first = {"websocket": {"url": "ws://127.0.0.1:1"}, "activation": {"challenge": "x"}}

    async def scenario(device: Device) -> None:
        await device.ready()
        assert device.agent._has_websocket
        assert device.agent._settings["url"] == "ws://127.0.0.1:1"

    # The second answer is the one to /activate, whose text does not matter.
    _boot([first, {}, b"<html>"], scenario)


def test_a_restart_asks_again() -> None:
    async def scenario(device: Device) -> None:
        await device.ready()
        device.sim.reset()
        assert device.sim.conversation == contract.CONVERSATION_ACTIVATING
        await device.ready()
        assert len(device.asked) == 2

    _boot([{"websocket": {"url": "ws://127.0.0.1:1"}}], scenario)


def test_a_press_after_the_registration_asks_again() -> None:
    answers = [
        {"activation": {"code": "123456", "message": "x"}},
        {"websocket": {"url": "ws://127.0.0.1:1"}},
    ]

    async def scenario(device: Device) -> None:
        await device.ready()
        await device.sim.main_task.settle(1)
        assert "123456" in device.sim.speech_text
        await device.press()
        await device.wait(lambda: device.agent._has_server)
        await device.ready()
        assert len(device.asked) == 2
        assert device.sim.speech_text == ""

    _boot(answers, scenario)


def test_a_forced_upgrade_that_works_restarts_the_device(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("_NOTICE_S", "_BEFORE_DOWNLOAD_S", "_BEFORE_RESTART_S", "_RESTART_S"):
        monkeypatch.setattr(m5stack_firmware, name, 0.0)

    async def download(_sim: SimLoop, _url: str) -> bytes:
        return b""

    monkeypatch.setattr(m5stack_firmware, "_download", download)
    monkeypatch.setattr(m5stack_firmware, "is_firmware", lambda _image: True)
    firmware = {"version": "9.0.0", "url": "http://127.0.0.1:1/x"}
    answers = [{"firmware": {**firmware, "force": 1}}, {"firmware": firmware, "websocket": {"url": "ws://x"}}]

    async def scenario(device: Device) -> None:
        await device.ready()
        assert len(device.asked) == 2
        assert device.agent._has_server
        assert not device.sim.upgrading

    _boot(answers, scenario)


def test_a_failed_upgrade_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("_NOTICE_S", "_BEFORE_DOWNLOAD_S", "_AFTER_FAILURE_S"):
        monkeypatch.setattr(m5stack_firmware, name, 0.0)
    answer = {
        "firmware": {"version": "9.0.0", "url": "http://127.0.0.1:1/x", "force": 1},
        "websocket": {"url": "ws://x"},
    }

    async def scenario(device: Device) -> None:
        await device.ready()
        assert len(device.asked) == 1
        assert device.agent._has_server
        assert not device.sim.upgrading

    _boot([answer], scenario)


def _ask(monkeypatch, answer: tuple[int, bytes] | Exception, work):
    """What ``work(sim)`` gives if the server answers so, and the request."""
    requests = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer[0], content=answer[1])

    def client(_url: str, timeout: float) -> httpx.AsyncClient:
        assert timeout == 15.0
        return httpx.AsyncClient(transport=httpx.MockTransport(handle))

    async def noop(_message: dict) -> None:
        return None

    monkeypatch.setattr(m5stack_activation, "http_client", client)
    sim = SimLoop(noop, profile="m5stack")
    return run(work(sim)), requests[0], sim


def _fetch(monkeypatch, answer: object, status: int = 200) -> m5stack_activation.Config:
    data = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
    return _ask(
        monkeypatch, (status, data), lambda sim: m5stack_activation.fetch(sim, "http://a/b")
    )[0]


def test_the_device_describes_itself(monkeypatch) -> None:
    _, request, sim = _ask(
        monkeypatch, (200, b"{}"), lambda sim: m5stack_activation.fetch(sim, "http://a/b")
    )
    assert (request.method, str(request.url)) == ("POST", "http://a/b")
    names = ("Activation-Version", "Client-Id", "Accept-Language", "Content-Type")
    assert [request.headers[name] for name in names] == [
        "1", sim.memory.uuid, "en-US", "application/json",
    ]
    assert request.headers["User-Agent"].startswith("m5stack-stack-chan/")


def test_the_shortest_address_has_ten_characters(monkeypatch) -> None:
    async def fetch(sim, url):
        return await m5stack_activation.fetch(sim, url)

    _ask(monkeypatch, (200, b"{}"), lambda sim: fetch(sim, "http://a/b"))
    with pytest.raises(m5stack_activation.ConfigError, match="too short"):
        _ask(monkeypatch, (200, b"{}"), lambda sim: fetch(sim, "http://a/"))


def test_what_the_device_takes_from_the_answer(monkeypatch) -> None:
    config = _fetch(monkeypatch, {
        "WebSocket": {"url": "ws://x", "version": 2.9, "on": True, "none": None},
        "mqtt": {}, "activation": {"code": "", "challenge": "abc", "message": 5},
        "firmware": {"version": "9", "url": "http://f", "force": 1.5},
    })
    assert config.websocket == {"url": "ws://x", "version": 2}
    assert config.has_mqtt and config.needs_binding
    assert (config.code, config.challenge) == ("", "abc")
    assert (config.firmware_url, config.firmware_version) == ("http://f", "9")


@pytest.mark.parametrize("firmware", [
    {"version": "9", "url": "http://f"},
    {"version": "9", "url": "http://f", "force": 0},
    {"version": "9", "url": "http://f", "force": 2},
    {"version": "9", "url": "http://f", "force": True},
    {"url": "http://f", "force": 1},
    {"version": "9", "force": 1},
    {"version": 9, "url": "http://f", "force": 1},
    "x",
])
def test_an_upgrade_is_done_only_if_it_is_ordered(monkeypatch, firmware) -> None:
    config = _fetch(monkeypatch, {"firmware": firmware, "websocket": "x", "mqtt": "x",
                                  "activation": {"code": 5}})
    assert (config.firmware_url, config.firmware_version) == (None, "")
    assert (config.websocket, config.has_mqtt, config.needs_binding) == (None, False, False)
    assert (config.code, config.challenge) == ("", None)


@pytest.mark.parametrize("answer, status, reason", [
    (b"{}", 201, "HTTP 201"), (b"{}", 500, "HTTP 500"), (b"<html>", 200, "not JSON"),
    (b"[" * 100_000, 200, "not JSON"),
])
def test_answers_that_are_failures(monkeypatch, answer, status, reason) -> None:
    with pytest.raises(m5stack_activation.ConfigError, match=reason):
        _fetch(monkeypatch, answer, status)


def test_bytes_that_are_no_text_do_no_harm(monkeypatch) -> None:
    config = _fetch(monkeypatch, b'{"activation": {"code": "\xff"}}')
    assert config.needs_binding and config.code == "\ufffd"


@pytest.mark.parametrize("answer, result", [
    ((200, b""), "activated"), ((202, b""), "waiting"), ((201, b""), "refused"),
    ((500, b""), "refused"), (httpx.ConnectError("x"), "refused"),
])
def test_the_challenge_is_answered_without_a_serial_number(monkeypatch, answer, result) -> None:
    for url in ("http://a/ota", "http://a/ota/"):
        got, request, _sim = _ask(
            monkeypatch, answer, lambda sim, url=url: m5stack_activation.activate(sim, url)
        )
        assert got == result
        assert str(request.url) == "http://a/ota/activate" and request.content == b"{}"
