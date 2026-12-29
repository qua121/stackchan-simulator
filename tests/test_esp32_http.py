"""How the web server of the AI_StackChan2 device reads requests and treats connections
(web/esp32_http.py). Expected: what that module says about the library's behaviour."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

import pytest
import uvicorn
from virtual_time import run

from stackchan_sim.web.compat import create_compat_app
from stackchan_sim.web.esp32_http import DeviceHttpProtocol, Unreadable, read_args, url_decode
from stackchan_sim.web.listening import listen
from stackchan_sim.web.simloop import SimLoop

FORM = b"application/x-www-form-urlencoded"
BEFORE = [("old", "1")]


# -- the arguments ------------------------------------------------------------------- #
@pytest.mark.parametrize("data, decoded", [
    (b"a+b%20c", b"a b c"),
    (b"%41%zz%4g%", b"A\0\x04%"),  # what is no digit ends the number
    (b"%4", b"%4"),  # too short to be a code
    (b"%E7%8C%AB", "猫".encode()),
    (b"", b""),
])
def test_decoding(data: bytes, decoded: bytes) -> None:
    assert url_decode(data) == decoded


def _read(method: str, query: bytes, body: bytes = b"", kind: bytes | None = None, **more):
    headers = [(b"Content-Length", b"%d" % len(body))] if more.get("has_length", True) else []
    if kind is not None:
        headers.append((b"Content-Type", kind))
    return read_args(method, query, headers, body, BEFORE)


@pytest.mark.parametrize("args, expected", [
    (("GET", b"a=1&b&=2&c=x=y&a=3"), [("a", "1"), ("", "2"), ("c", "x=y"), ("a", "3")]),
    (("GET", b"a=1%26b=2"), [("a", "1"), ("b", "2")]),
    (("GET", b"a=%ff"), [("a", "\ufffd")]),
    (("GET", b"a=1", b"b=2", FORM), [("a", "1")]),  # its body does not count
    (("OPTIONS", b""), []),
    (("POST", b"a=1", b"b=2+3", FORM), [("a", "1"), ("b", "2 3")]),
    (("POST", b"a=1", b"b=2", FORM + b"; charset=utf-8"), [("a", "1"), ("b", "2")]),
    (("PUT", b"a=1", b"b=2\0c"), [("a", "1"), ("plain", "b=2")]),
    (("DELETE", b"a=1", b"{}", b"application/json"), [("a", "1"), ("plain", "{}")]),
    (("POST", b"a=1"), BEFORE),
    (("PATCH", b"a=1", b"", FORM), BEFORE),
])
def test_arguments(args: tuple, expected: list) -> None:
    assert _read(*args) == expected


def test_a_body_of_unknown_length_is_not_read() -> None:
    assert _read("POST", b"a=1", b"b=2", FORM, has_length=False) == BEFORE


def _part(head: str, content: str = "") -> bytes:
    return f"--b\r\nContent-Disposition: form-data; {head}\r\n\r\n{content}\r\n".encode()


@pytest.mark.parametrize("parts, expected", [
    ([_part('name="a"', "1"), _part('name="b"', "2\r\n\r\n3")], [("a", "1"), ("b", "2\n\n3")]),
    ([_part('name="a"', "\r\n\r\n1\r\n")], [("a", "1\n")]),
    ([_part('name="f"; filename="x"', "a\r\nb"), _part('name="a"', "1")], [("a", "1")]),
    ([_part('name="a"', "1"), _part('name="f"; filename="x"', "z")], [("a", "1")]),
    ([_part('name="a"\r\nContent-Type: text/plain', "1")], [("a", "1")]),
    ([b"--b\r\nX: y=\"z\"\r\ncontent-disposition: form-data; name=\"a\"\r\n\r\n1\r\n"], [("a", "1")]),
    ([b"--b\r\nContent-Disposition: form-data\r\n\r\nx\r\n", _part('name="a"', "1")],
     [("a", "1")]),
])
def test_forms(parts: list[bytes], expected: list) -> None:
    body = b"".join(parts) + b"--b--\r\n"
    kind = b"multipart/form-data; boundary=b"
    assert _read("POST", b"q=0", body, kind) == [*expected, ("q", "0")]


def test_a_form_has_no_more_than_32_arguments() -> None:
    body = b"".join(_part(f'name="{i}"', "x") for i in range(31)) + b"--b--\r\n"
    args = _read("POST", b"q=1&r=2", body, b"multipart/form-data; boundary=b")
    assert len(args) == 32 and args[-1] == ("q", "1")


@pytest.mark.parametrize("body", [
    b"",
    b"--c\r\n",
    b"--b",
    b"--b\r\n",
    _part('name="a"', "1").replace(b"--b", b"--c") + b"--b--\r\n",
    _part('name="a"', "1"),  # without an end
    _part('name="f"; filename="x"', "1"),
    _part('name="a"', "1") + _part('name="f"; filename="x"', "1"),
    _part('name="a"', "1") + b"--b--",  # without the end of the last line
])
def test_unreadable_forms(body: bytes) -> None:
    with pytest.raises(Unreadable):
        _read("POST", b"", body, b"multipart/form-data; boundary=b")
    with pytest.raises(Unreadable):  # no boundary at all
        _read("POST", b"", body, b"multipart/form-data")


def test_a_form_without_a_boundary() -> None:
    body = (_part('name="a"', "1") + b"--b--\r\n").replace(b"--b", b"--")
    with pytest.raises(Unreadable):
        _read("POST", b"", body, b"multipart/form-data")


# -- connections ------------------------------------------------------------------------- #
class Client:
    """A connection to the device and when it got its answer and its end."""

    async def open(self, port: int, *data: bytes, pause_s: float = 0.3) -> Client:
        self._start = time.perf_counter()
        self._reader, self._writer = await asyncio.open_connection("127.0.0.1", port)
        self.answer, self.answered, self.ended = b"", None, None
        self._reading = asyncio.create_task(self._read())
        for number, part in enumerate(data):
            await asyncio.sleep(pause_s if number else 0.01)
            self._writer.write(part)
        return self

    async def _read(self) -> None:
        while data := await self._reader.read(9999):
            self.answered = self.answered or time.perf_counter() - self._start
            self.answer += data
        self.ended = time.perf_counter() - self._start

    async def end(self) -> Client:
        await asyncio.wait_for(self._reading, 30)
        return self

    async def leave(self) -> None:
        self._writer.close()
        await self._reading


def _serve(
    scenario: Callable[[SimLoop, int, uvicorn.Server], Awaitable[None]], app: object = None
) -> None:
    async def noop(_message: dict) -> None:
        pass

    async def main() -> None:
        sim = SimLoop(noop)
        server = uvicorn.Server(uvicorn.Config(
            app or create_compat_app(sim), http=DeviceHttpProtocol, lifespan="off", log_config=None,
            timeout_graceful_shutdown=1, server_header=False, date_header=False,
        ))
        sock = listen("127.0.0.1", 0)
        serving = asyncio.create_task(server._serve([sock]))
        while not server.started:
            await asyncio.sleep(0.01)
        try:
            await scenario(sim, sock.getsockname()[1], server)
        finally:
            server.should_exit = True
            await serving

    run(main())


GET = b"GET /inline HTTP/1.1\r\nHost: x\r\n\r\n"


def test_the_client_closes_first_or_the_device_after_a_while() -> None:
    async def scenario(_sim: SimLoop, port: int, _server) -> None:
        client = await (await Client().open(port, GET)).end()
        assert client.answered < 0.2
        assert client.ended == pytest.approx(2 + client.answered, abs=0.1)
        head, _, body = client.answer.partition(b"\r\n\r\n")
        assert body == b"this works as well"
        assert head.split(b"\r\n") == [
            b"HTTP/1.1 200 OK", b"Content-Type: text/plain", b"Content-Length: 18",
            b"Connection: close",
        ]

    _serve(scenario)


def test_connections_take_turns() -> None:
    async def scenario(_sim: SimLoop, port: int, _server) -> None:
        silent = await Client().open(port)
        first = await Client().open(port, GET)
        second = await Client().open(port, GET)
        gone = await Client().open(port, GET)
        await gone.leave()
        await silent.end()
        assert silent.answer == b"" and silent.ended == pytest.approx(1, abs=0.1)
        await first.end()
        assert first.answered == pytest.approx(1, abs=0.1)
        await second.end()
        assert second.answered == pytest.approx(3, abs=0.2)
        fifth = await (await Client().open(port, GET)).end()
        assert fifth.answered < 0.2

    _serve(scenario)


def test_waiting_connections_are_not_dropped() -> None:
    async def scenario(_sim: SimLoop, port: int, _server) -> None:
        first = await Client().open(port, GET)
        silent = await Client().open(port, b"GE")
        await asyncio.sleep(1.5)
        assert first.answer and silent.ended is None
        gone = await Client().open(port)
        await asyncio.sleep(1)  # the turn of the silent one began at 2 s
        await gone.leave()  # which is no reason to begin it again
        await silent.end()
        assert silent.ended == pytest.approx(3, abs=0.1)

    _serve(scenario)


def test_only_the_head_of_an_answer_is_rewritten() -> None:
    async def scenario(_sim: SimLoop, port: int, _server) -> None:
        request = b"GET /none?x=1%0D%0Ab:c HTTP/1.1\r\nHost: x\r\n\r\n"
        client = await Client().open(port, request)
        await asyncio.sleep(0.2)
        assert client.answer.endswith(b" x: 1\r\nb:c\n</body>")
        await client.leave()

    _serve(scenario)


def test_a_request_in_pieces() -> None:
    async def scenario(_sim: SimLoop, port: int, _server) -> None:
        pieces = b"PROP", b"FIND /inline?", "x=猫 HTTP/1.1\r".encode(), b"\nHost: x\r\n", b"\r\n"
        # Each piece has to come within a second.
        slow = await Client().open(port, *pieces, pause_s=0.9)
        await asyncio.sleep(0.1)
        assert slow.answer.endswith(b"this works as well")
        await slow.leave()
        too_slow = await Client().open(port, *pieces[:2], pause_s=1.1)
        await too_slow.end()
        assert too_slow.answer == b"" and too_slow.ended == pytest.approx(1, abs=0.1)

    _serve(scenario)


@pytest.mark.parametrize("line, status", [
    ("HEAD /inline HTTP/1.1", b"HTTP/1.1 200"),
    ("PROPFIND /inline HTTP/1.1", b"HTTP/1.1 200"),
    ("get /inline HTTP/1.0", b"HTTP/1.0 200"),
    ("GET /猫、?x=猫、 HTTP/1.1", b"HTTP/1.1 404"),
])
def test_requests_of_other_kinds(line: str, status: bytes) -> None:
    async def scenario(_sim: SimLoop, port: int, _server) -> None:
        client = await Client().open(port, f"{line}\r\nHost: x\r\n\r\n".encode())
        await asyncio.sleep(0.2)
        assert client.answer.startswith(status)
        assert len(client.answer.partition(b"\r\n\r\n")[2]) >= 18
        await client.leave()

    _serve(scenario)


def test_nothing_happens_while_the_robot_speaks() -> None:
    async def scenario(sim: SimLoop, port: int, _server) -> None:
        silent = await Client().open(port)
        await asyncio.sleep(0.5)
        sim.speaking = True
        await asyncio.sleep(5)
        assert silent.ended is None
        waiting = await Client().open(port, GET)
        sim.speaking = False
        await silent.end()
        await asyncio.sleep(0.1)
        assert waiting.answer
        sim.speaking = True  # so it does not end that one either
        await asyncio.sleep(5)
        assert waiting.ended is None
        sim.speaking = False
        await asyncio.sleep(0.1)
        assert waiting.ended is not None

    _serve(scenario)


def test_the_server_can_stop_while_it_waits_for_a_client() -> None:
    async def scenario(_sim: SimLoop, port: int, server: uvicorn.Server) -> None:
        client = await Client().open(port, GET)
        await asyncio.sleep(0.2)
        assert client.answer and client.ended is None
        server.should_exit = True
        await client.end()
        assert client.ended < 0.6

    _serve(scenario)


def test_a_request_is_carried_out_even_if_its_sender_has_left() -> None:
    carried_out = []

    async def app(scope, _receive, send) -> None:
        await scope["extensions"]["stackchan.turn"]()
        await asyncio.sleep(3)
        carried_out.append(time.perf_counter())
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def scenario(_sim: SimLoop, port: int, _server) -> None:
        first = await Client().open(port, GET)
        await asyncio.sleep(0.1)
        await first.leave()
        second = await Client().open(port, GET)
        await asyncio.sleep(6.5)
        assert second.answer
        before, after = carried_out
        assert after - before == pytest.approx(3, abs=0.2)  # not at the same time

    _serve(scenario, app)


def test_which_methods_stay_as_they_are() -> None:
    seen = []

    async def app(scope, _receive, send) -> None:
        seen.append(scope["method"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def scenario(_sim: SimLoop, port: int, _server) -> None:
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD", "post"):
            client = await Client().open(port, f"{method} / HTTP/1.1\r\nHost: x\r\n\r\n".encode())
            await asyncio.sleep(0.1)
            await client.leave()

    _serve(scenario, app)
    assert seen == ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "GET", "GET"]


def test_a_form_that_cannot_be_read_ends_the_connection_without_an_answer() -> None:
    async def scenario(_sim: SimLoop, port: int, _server) -> None:
        request = (
            b"POST /setting HTTP/1.1\r\nHost: x\r\nContent-Length: 3\r\n"
            b"Content-Type: multipart/form-data; boundary=b\r\n\r\n--b"
        )
        client = await (await Client().open(port, request)).end()
        assert client.answer == b"" and client.ended < 0.5

    _serve(scenario)
