"""Tests for asking a configuration server for the conversation server."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable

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
