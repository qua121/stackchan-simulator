"""The product's tools for photos and screenshots, against servers that answer oddly, on a
simulated clock. Expected: esp_video.cc and mcp_server.cc with the patch of the firmware."""

from __future__ import annotations

import asyncio
import io
import time
from collections.abc import Awaitable, Callable

import httpx
import pytest
from PIL import Image
from virtual_time import run

from stackchan_sim.m5stack_motion import read_head
from stackchan_sim.web import contract, m5stack_mcp, m5stack_pictures
from stackchan_sim.web.simloop import SimLoop

pytestmark = pytest.mark.usefixtures("dead_proxy")

PHOTO, SNAPSHOT, PREVIEW = (
    "self.camera.take_photo",
    "self.screen.snapshot",
    "self.screen.preview_image",
)
SCREEN = b"\xff\xd8screen"
KIB = 1024

Reply = Callable[[asyncio.StreamWriter], Awaitable[None]]


def _picture(kind: str = "PNG") -> bytes:
    data = io.BytesIO()
    Image.new("RGB", (8, 8)).save(data, kind)
    return data.getvalue()


def says(status: int, body: bytes = b"") -> Reply:
    async def reply(writer: asyncio.StreamWriter) -> None:
        writer.write(b"HTTP/1.1 %d X\r\nContent-Length: %d\r\n\r\n" % (status, len(body)))
        writer.write(body)
        await writer.drain()

    return reply


def says_in_parts(period_s: float, *parts: bytes, ends: bool = True) -> Reply:
    async def reply(writer: asyncio.StreamWriter) -> None:
        writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
        for part in parts:
            writer.write(b"%x\r\n%b\r\n" % (len(part), part))
            await writer.drain()
            await asyncio.sleep(period_s)
        if ends:
            writer.write(b"0\r\n\r\n")

    return reply


async def hangs_up(_writer: asyncio.StreamWriter) -> None:
    pass


async def is_silent(_writer: asyncio.StreamWriter) -> None:
    await asyncio.sleep(1000)


class Robot:
    """The robot, a page that draws its screen, and a web server."""

    def __init__(self, reply: Reply, screen: bytes | None = SCREEN) -> None:
        self.sim = SimLoop(self._page, profile="m5stack")
        self.shown: list[dict] = []
        self.head: list[str] = []  # of the last request
        self.chunks: list[bytes] = []
        self._reply = reply
        self._screen = screen

    async def _page(self, message: dict) -> None:
        self.shown.append(message)
        if message["type"] == contract.MSG_TAKE_SNAPSHOT and self._screen is not None:
            self.sim.snapshot_taken(message["id"], self._screen)

    async def _serve(self, reader, writer) -> None:
        try:
            self.head = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")[:-2]
            self.chunks = []
            while self.head[0].startswith("POST"):
                size = int(await reader.readline(), 16)
                self.chunks.append(await reader.readexactly(size))
                await reader.readexactly(2)
                if size == 0:
                    break
            await self._reply(writer)
        except ConnectionError:  # the robot did not want the rest
            pass
        finally:
            writer.close()

    def do(self, scenario: Callable[[str], Awaitable[None]]) -> None:
        async def main() -> None:
            server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            try:
                await scenario(f"http://127.0.0.1:{port}/x")
            finally:
                server.close()

        run(main())

    async def use(self, tool: str, url: str, **arguments) -> str:
        """The text of the result, or that of the error."""
        if tool == PHOTO:
            self.sim.vision_service = (url, "")
            arguments = {"question": "?", **arguments}
        else:
            arguments["url"] = url
        params = {"name": tool, "arguments": arguments}
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
        answer = await m5stack_mcp.answer(self.sim, message)
        if "error" in answer:
            assert answer["error"]["code"] == m5stack_mcp.TOOL_FAILED
            return answer["error"]["message"]
        return answer["result"]["content"][0]["text"]

    @property
    def headers(self) -> dict[str, str]:
        return {
            name.lower(): value
            for name, value in (line.split(": ", 1) for line in self.head[1:])
        }

    def pictures(self) -> list[str]:
        return [m["image"] for m in self.shown if m["type"] == contract.MSG_PREVIEW_IMAGE]


def ask(tool: str, reply: Reply, **arguments) -> tuple[str, float]:
    """What the tool answers, and after how many seconds."""
    robot, answers = Robot(reply), []

    async def scenario(url: str) -> None:
        start = time.perf_counter()
        answers.append(await robot.use(tool, url, **arguments))
        answers.append(time.perf_counter() - start)

    robot.do(scenario)
    return answers[0], answers[1]


# -- what is sent --------------------------------------------------------------- #
def test_the_request_with_a_photo() -> None:
    robot, views = Robot(says(200, "棒".encode())), []

    async def scenario(url: str) -> None:
        robot.sim.camera.take = lambda *view: views.append(view) or b"photo"
        params = {"capabilities": {"vision": {"url": url, "token": "secret"}}}
        message = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params}
        await m5stack_mcp.answer(robot.sim, message)
        assert robot.sim.vision_service == (url, "secret")
        call = {"name": PHOTO, "arguments": {"question": "何が\r\n見える?"}}
        message = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": call}
        answer = await m5stack_mcp.answer(robot.sim, message)
        assert answer["result"]["content"][0]["text"] == "棒"

    robot.do(scenario)
    yaw, pitch = read_head(*robot.sim.head_pose())
    assert views == [(robot.sim.t, yaw / 10, pitch / 10, 80)]
    line = "------ESP32_CAMERA_BOUNDARY"
    assert robot.head[0] == "POST /x HTTP/1.1"
    assert robot.chunks == [
        f'{line}\r\nContent-Disposition: form-data; name="question"\r\n\r\n'
        "何が\r\n見える?\r\n".encode(),
        f'{line}\r\nContent-Disposition: form-data; name="file"; filename="camera.jpg"\r\n'
        "Content-Type: image/jpeg\r\n\r\n".encode(),
        b"photo",
        f"\r\n{line}--\r\n".encode(),
        b"",
    ]
    headers = robot.headers
    assert headers["device-id"] == "00:00:00:00:00:00"
    assert headers["client-id"] == robot.sim.memory.uuid
    assert headers["authorization"] == "Bearer secret"
    assert headers["content-type"] == f"multipart/form-data; boundary={line[2:]}"
    assert headers["transfer-encoding"] == "chunked"
    assert robot.pictures() == [contract.preview_image(b"photo", "image/jpeg")["image"]]


def test_without_a_key_none_is_sent() -> None:
    robot = Robot(says(200, b"{}"))

    async def scenario(url: str) -> None:
        assert await robot.use(PHOTO, url) == "{}"

    robot.do(scenario)
    assert "authorization" not in robot.headers


def test_the_request_with_a_screenshot() -> None:
    robot = Robot(says(200, b"whatever"))

    async def scenario(url: str) -> None:
        assert await robot.use(SNAPSHOT, url) == "true"
        assert await robot.use(SNAPSHOT, url, quality=1) == "true"

    robot.do(scenario)
    line = "------ESP32_SCREEN_SNAPSHOT_BOUNDARY"
    assert robot.chunks == [
        f'{line}\r\nContent-Disposition: form-data; name="file"; '
        'filename="screenshot.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'.encode(),
        SCREEN,
        f"\r\n{line}--\r\n".encode(),
        b"",
    ]
    headers = robot.headers
    assert headers["content-type"] == f"multipart/form-data; boundary={line[2:]}"
    assert "device-id" not in headers and "client-id" not in headers
    asked = [m for m in robot.shown if m["type"] == contract.MSG_TAKE_SNAPSHOT]
    assert [m["quality"] for m in asked] == [80, 1]


@pytest.mark.parametrize("screen", [None, b""], ids=["no page", "an empty picture"])
def test_without_a_picture_of_the_screen_nothing_is_sent(screen: bytes | None) -> None:
    robot = Robot(says(200), screen)

    async def scenario(url: str) -> None:
        assert await robot.use(SNAPSHOT, url) == "Failed to snapshot screen"

    robot.do(scenario)
    assert robot.head == []


# -- odd answers ------------------------------------------------------------------ #
@pytest.mark.parametrize("status", [201, 204, 302, 404, 500])
@pytest.mark.parametrize("tool, text", [
    (PHOTO, "Failed to upload photo"),
    (SNAPSHOT, "Unexpected status code: {}"),
    (PREVIEW, "Unexpected status code: {}"),
], ids=["photo", "snapshot", "preview"])
def test_only_200_is_a_success(tool: str, text: str, status: int) -> None:
    assert ask(tool, says(status))[0] == text.format(status)


@pytest.mark.parametrize("tool, text", [
    (PHOTO, "Failed to upload photo"),
    (SNAPSHOT, "Failed to upload screenshot: "),
    (PREVIEW, "Failed to open URL: http://127.0.0.1:"),
], ids=["photo", "snapshot", "preview"])
def test_a_server_that_does_not_answer(tool: str, text: str) -> None:
    answer, seconds = ask(tool, hangs_up)
    assert answer.startswith(text) and seconds < 1
    answer, seconds = ask(tool, is_silent)
    assert answer.startswith(text)
    assert seconds == pytest.approx(15, abs=0.5)


@pytest.mark.parametrize("tool, text", [
    (PHOTO, "Failed to connect to explain URL"),
    (SNAPSHOT, "Failed to open URL: {} ("),
    (PREVIEW, "Failed to open URL: {} ("),
], ids=["photo", "snapshot", "preview"])
def test_no_server(tool: str, text: str) -> None:
    robot = Robot(hangs_up)

    async def scenario(_url: str) -> None:
        for url in (
            "http://127.0.0.1:9/x",
            "ftp://127.0.0.1/x",
            "x",
            "http://",
            "http://:1:2/",
            "http://127.0.0.1:99999/x",
            "http://127.0.0.1:x/x",
            "http://127.0.0.1/\x01",
        ):
            assert (await robot.use(tool, url)).startswith(text.format(url))

    robot.do(scenario)


@pytest.mark.parametrize("tool, text", [
    (PHOTO, "Failed to connect to explain URL"),
    (SNAPSHOT, "Failed to open URL: http://192.0.2.1/ ("),
    (PREVIEW, "Failed to open URL: http://192.0.2.1/ ("),
], ids=["photo", "snapshot", "preview"])
def test_a_computer_that_does_not_exist(tool: str, text: str, monkeypatch) -> None:
    def time_out(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("nobody there")

    client = httpx.AsyncClient(transport=httpx.MockTransport(time_out))
    monkeypatch.setattr(m5stack_pictures, "http_client", lambda *_: client)
    robot = Robot(hangs_up)

    async def scenario(_url: str) -> None:
        assert (await robot.use(tool, "http://192.0.2.1/")).startswith(text)

    robot.do(scenario)


@pytest.mark.parametrize("reply, answer", [
    (says(200, b"x" * 64 * KIB), "x" * 64 * KIB),
    (says(200, b"x" * (64 * KIB + 1)), "Invalid or interrupted image service response"),
    (says(200, b"\xff{}"), "\ufffd{}"),
    (says(200), "Empty image service response"),
    (says_in_parts(0, b"{", b"}"), "{}"),
    (says_in_parts(0), "Empty image service response"),
    (says_in_parts(0, b"{}", ends=False), "Invalid or interrupted image service response"),
], ids=["longest", "too long", "no UTF-8", "empty", "in parts", "no part", "cut"])
def test_the_answer_about_a_photo(reply: Reply, answer: str) -> None:
    assert ask(PHOTO, reply)[0] == answer


def test_the_answer_about_a_photo_may_take_half_a_minute() -> None:
    answer, seconds = ask(PHOTO, says_in_parts(9.8, b"1", b"2", b"3"))
    assert answer == "123" and seconds == pytest.approx(29.4, abs=0.5)
    # What it waits for when the time is over still counts, if it is the end.
    answer, seconds = ask(PHOTO, says_in_parts(14, b"1", b"2", b"3"))
    assert answer == "123" and seconds == pytest.approx(42, abs=0.5)
    answer, seconds = ask(PHOTO, says_in_parts(11, b"1", b"2", b"3", b"4"))
    assert answer == "Image service response timed out"
    assert seconds == pytest.approx(33, abs=0.5)
    answer, seconds = ask(PHOTO, says_in_parts(16, b"1", b"2"))
    assert answer == "Invalid or interrupted image service response"
    assert seconds == pytest.approx(15, abs=0.5)


# -- pictures from a server ---------------------------------------------------------- #
def test_a_picture_is_shown_for_six_seconds() -> None:
    robot = Robot(says(200, _picture()))

    async def scenario(url: str) -> None:
        running = asyncio.create_task(robot.sim.run())
        assert await robot.use(PREVIEW, url) == "true"
        await asyncio.sleep(5.8)
        assert robot.sim.state_message()["preview_shown"] is True
        await asyncio.sleep(0.4)
        assert robot.sim.state_message()["preview_shown"] is False
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)

    robot.do(scenario)
    assert robot.head[0] == "GET /x HTTP/1.1"
    assert robot.pictures() == [contract.preview_image(_picture(), "image/png")["image"]]


@pytest.mark.parametrize("reply, text", [
    (says(200, bytes(8 * KIB * KIB)), "Downloaded image is invalid: "),
    (says(200, bytes(8 * KIB * KIB + 1)), "Failed to allocate memory for image: "),
    (says(200, _picture()[:20]), "Downloaded image is invalid: "),
    (says(200, _picture("JPEG")), "Downloaded image is invalid: "),
    (says_in_parts(0, _picture(), ends=False), "Failed to download image: "),
    (says_in_parts(16, _picture()[:20], _picture()[20:]), "Failed to download image: "),
], ids=["largest", "too large", "half a header", "JPEG", "cut", "too slow"])
def test_what_cannot_be_shown(reply: Reply, text: str) -> None:
    assert ask(PREVIEW, reply)[0].startswith(text + "http://127.0.0.1:")
