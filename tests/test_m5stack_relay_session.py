"""The local remote control server as devices and phone apps meet it, on a simulated clock.
Expected: web_socket.go, socket_task.go, cron.go and web_socket_model.go of the server."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from virtual_time import run

from stackchan_sim.web import m5stack_relay
from stackchan_sim.web.m5stack_relay import DEFAULT_MAC, create_app
from stackchan_sim.web.m5stack_remote import PATH, DataType, encode

A, B = "AABBCCDDEEFF", "112233445566"
PING = encode(DataType.PING)
ONLINE = encode(DataType.DEVICE_ONLINE, b"Your StackChan has been launched.")
OFFLINE = encode(DataType.DEVICE_OFFLINE, b"Your StackChan is offline.")
START_CAMERA, STOP_CAMERA, START_AUDIO, STOP_AUDIO = (
    encode(kind)
    for kind in (
        DataType.START_CAMERA,
        DataType.STOP_CAMERA,
        DataType.START_AUDIO,
        DataType.STOP_AUDIO,
    )
)
PICTURE, SOUND = encode(DataType.JPEG, b"J"), encode(DataType.OPUS, b"S")


def to(mac: str, kind: int, payload: bytes = b"") -> bytes:
    return encode(kind, mac.encode() + payload)


class Client:
    """A device or an app, connected to the server."""

    def __init__(self, server, query: str, origin: str | None = None) -> None:
        self._inbox: asyncio.Queue[dict] = asyncio.Queue()
        self._inbox.put_nowait({"type": "websocket.connect"})
        self._got: list[bytes | str] = []
        self.accepted = False
        self.closed = False
        self.is_stuck = False  # does not read what it gets
        self.is_broken = False  # sending to it fails
        self.on_accept: Callable[[], None] = lambda: None
        headers = [(b"origin", origin.encode())] if origin else []
        scope = {
            "type": "websocket",
            "path": PATH,
            "query_string": query.encode(),
            "headers": headers,
        }
        self.served = asyncio.create_task(server(scope, self._inbox.get, self._send))

    async def _send(self, message: dict) -> None:
        if message["type"] == "websocket.accept":
            self.accepted = True
            self.on_accept()
        elif message["type"] == "websocket.close":
            self.closed = True
            self.leave()
        else:
            while self.is_stuck:
                await asyncio.sleep(0.01)
            if self.is_broken:
                raise OSError("gone")
            data = message.get("bytes")
            assert not isinstance(data, str)
            self._got.append(message["text"] if data is None else data)

    def send(self, *messages: bytes | str) -> None:
        for message in messages:
            kind = "bytes" if isinstance(message, bytes) else "text"
            self._inbox.put_nowait({"type": "websocket.receive", kind: message})

    def leave(self) -> None:
        self._inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})

    async def got(self) -> list[bytes | str]:
        """What has come since the last call, once everything has been passed on."""
        await asyncio.sleep(0.02)
        got, self._got = self._got, []
        return got

    async def pings(self) -> int:
        got = await self.got()
        assert set(got) <= {PING}
        return len(got)


class Server:
    def __init__(self) -> None:
        self.app = create_app()

    async def connect(self, query: str, origin: str | None = None) -> Client:
        client = Client(self.app, query, origin)
        await asyncio.sleep(0.01)
        return client

    async def device(self, mac: str = A) -> Client:
        return await self.connect(f"deviceType=StackChan&mac={mac}")

    async def phone(self, mac: str = A, name: str = "a") -> Client:
        phone = await self.connect(f"deviceType=App&deviceId={name}&mac={mac}")
        assert await phone.got() in ([ONLINE], [OFFLINE])
        return phone


def play(scenario: Callable[[Server], Awaitable[None]]) -> None:
    async def main() -> None:
        server = Server()
        async with server.app.router.lifespan_context(server.app):
            await scenario(server)

    run(main())


# -- connecting -------------------------------------------------------------- #
def test_an_app_learns_whether_its_device_is_there() -> None:
    async def scenario(server: Server) -> None:
        app = await server.connect(f"deviceType=App&deviceId=a&mac={A}")
        assert await app.got() == [OFFLINE]
        other = await server.phone(B)
        device = await server.device()
        assert await app.got() == [ONLINE]
        assert await other.got() == await device.got() == []
        second = await server.connect(f"deviceType=App&deviceId=b&mac={A}")
        assert await second.got() == [ONLINE]
        device.leave()
        assert await app.got() == []  # only the clean-up tells it
        third = await server.connect(f"deviceType=App&deviceId=c&mac={A}")
        assert await third.got() == [OFFLINE]

    play(scenario)


@pytest.mark.parametrize("query", [
    "",
    "deviceType=",
    "deviceType=stackchan",
    "deviceType=App",
    "deviceType=App&deviceId=",
    "deviceType=Phone&deviceId=a",
    f"deviceType=StackChan&mac={A[:11]}",
    f"deviceType=StackChan&mac={A}0",
    "deviceType=StackChan&mac=",
])
def test_a_wrong_address_is_refused(query: str) -> None:
    async def scenario(server: Server) -> None:
        client = await server.connect(query)
        assert client.closed and not client.accepted

    play(scenario)


@pytest.mark.parametrize("origin, is_welcome", [
    ("http://localhost:8000", True),
    ("http://127.0.0.1", True),
    ("https://example.com", False),
    ("null", False),
])
def test_only_pages_of_this_computer_may_connect(origin: str, is_welcome: bool) -> None:
    async def scenario(server: Server) -> None:
        client = await server.connect("deviceType=StackChan", origin)
        assert (client.accepted, client.closed) == (is_welcome, not is_welcome)

    play(scenario)


def test_without_a_number_everybody_has_the_same() -> None:
    async def scenario(server: Server) -> None:
        device = await server.connect("deviceType=StackChan")
        app = await server.connect("deviceType=App&deviceId=a")
        assert await app.got() == [ONLINE]
        app.send(to(DEFAULT_MAC, DataType.CONTROL_AVATAR, b"{}"))
        assert await device.got() == [encode(DataType.CONTROL_AVATAR, b"{}")]

    play(scenario)


def test_a_new_connection_takes_the_place_of_the_old_one() -> None:
    async def scenario(server: Server) -> None:
        old, app = await server.device(), await server.phone()
        new = await server.device()
        assert await app.got() == [ONLINE]
        assert old.closed and not new.closed
        app.send(encode(DataType.DANCE, b"[]"))
        assert await new.got() == [encode(DataType.DANCE, b"[]")]
        assert await old.got() == []
        again = await server.phone()
        assert app.closed and not again.closed
        new.send("hello")
        assert await again.got() == ["hello"]  # once: it is the same app
        assert await app.got() == []

    play(scenario)


def test_a_device_that_comes_back_goes_on_with_its_call() -> None:
    async def scenario(server: Server) -> None:
        device, app = await server.device(), await server.phone()
        app.send(to(A, DataType.REQUEST_CALL))
        await device.got()
        device.send(encode(DataType.ACCEPT_CALL))
        assert await device.got() == [START_CAMERA, START_AUDIO]
        device.leave()
        await device.got()
        back = await server.device()
        assert await back.got() == [
            encode(DataType.TEXT_MESSAGE, b"The equipment has been reconnected."),
            START_CAMERA,
            START_AUDIO,
        ]
        back.send(SOUND)
        assert await app.got() == [encode(DataType.ACCEPT_CALL), ONLINE, SOUND]

    play(scenario)


def test_a_device_that_comes_back_only_starts_what_is_wanted() -> None:
    async def scenario(server: Server) -> None:
        device, app = await server.device(), await server.phone()
        app.send(to(A, DataType.START_AUDIO))
        assert await device.got() == [to(A, DataType.START_AUDIO)]
        assert await (await server.device()).got() == [START_AUDIO]
        app.send(to(A, DataType.STOP_AUDIO))
        await app.got()
        assert await (await server.device()).got() == []

    play(scenario)


# -- heartbeat ---------------------------------------------------------------- #
def test_who_answers_the_heartbeat_stays() -> None:
    async def scenario(server: Server) -> None:
        clients = [await server.device(), await server.phone()]
        await clients[1].got()
        for _ in range(12):
            await asyncio.sleep(5)
            for client in clients:
                assert await client.pings() == 1
                client.send(encode(DataType.PONG))
        assert not any(client.closed for client in clients)

    play(scenario)


def test_a_silent_client_is_dropped_within_two_rounds() -> None:
    async def scenario(server: Server) -> None:
        device, app = await server.device(), await server.phone()
        await app.got()
        await asyncio.sleep(14.8)
        app.send(encode(DataType.PONG))
        await asyncio.sleep(14.8)  # just before the second round
        app.send(encode(DataType.PONG))
        assert not device.closed
        assert await device.pings() == await app.pings() == 5
        await asyncio.sleep(1)
        assert device.closed and not app.closed
        assert (await app.got()).count(OFFLINE) == 1
        app.send(encode(DataType.DANCE, b"[]"))
        await asyncio.sleep(14)
        app.send(encode(DataType.PONG))
        await asyncio.sleep(14)
        assert set(await app.got()) == {PING}  # it is told only once
        await asyncio.sleep(20)
        assert app.closed
        # Both can come back as new clients.
        app, device = await server.phone(), await server.device()
        assert await app.got() == [ONLINE]

    play(scenario)


def test_a_lost_app_no_longer_gets_pictures_or_blocks_the_line() -> None:
    async def scenario(server: Server) -> None:
        device, app, other = [
            await server.device(), await server.phone(B), await server.phone(B, "b")
        ]
        app.send(to(A, DataType.REQUEST_CALL))
        await device.got()
        device.send(encode(DataType.ACCEPT_CALL))
        assert await device.got() == [START_CAMERA, START_AUDIO]
        other.send(to(A, DataType.START_AUDIO))
        app.leave()
        for _ in range(6):
            await asyncio.sleep(5)
            for client in (device, other):
                client.send(encode(DataType.PONG))
        # The other one still listens, so the sound goes on.
        got = [m for m in await device.got() if m != PING]
        assert got == [to(A, DataType.START_AUDIO), STOP_CAMERA]
        other.send(to(A, DataType.REQUEST_CALL))
        assert await device.got() == [encode(DataType.REQUEST_CALL)]

    play(scenario)


def test_a_client_that_comes_back_during_the_cleaning_is_kept(monkeypatch) -> None:
    relays = []

    class Seen(m5stack_relay.Relay):
        def __init__(self) -> None:
            super().__init__()
            relays.append(self)

    monkeypatch.setattr(m5stack_relay, "Relay", Seen)

    async def scenario(server: Server) -> None:
        device = await server.device()
        device.leave()
        phone = await server.phone()
        phone.leave()
        await asyncio.sleep(15.5)  # silent too long, but not cleaned up yet
        for query in ("StackChan", "App&deviceId=a"):
            client = Client(server.app, f"deviceType={query}&mac={A}")
            client.on_accept = relays[0].drop_expired
            await client.got()
        assert client.accepted
        client.send(encode(DataType.DANCE, b"[]"))
        await client.got()
        app = await server.connect(f"deviceType=App&deviceId=b&mac={A}")
        assert await app.got() == [ONLINE]
        app.send(to(A, DataType.TEXT_MESSAGE, b"{}"))
        assert await client.got() == [encode(DataType.TEXT_MESSAGE, b"{}")]

    play(scenario)


# -- passing messages on -------------------------------------------------------- #
def test_text_goes_to_the_other_side() -> None:
    async def scenario(server: Server) -> None:
        app = await server.phone()
        app.send("nobody there")
        device, second = await server.device(), await server.phone(name="b")
        stranger = await server.phone(B)
        await app.got()
        app.send("to the device")
        assert await device.got() == ["to the device"]
        device.send("to the apps", "")
        assert await app.got() == await second.got() == ["to the apps", ""]
        assert await stranger.got() == []

    play(scenario)


@pytest.mark.parametrize("kind", [
    DataType.TEXT_MESSAGE,
    DataType.REQUEST_CALL,
    DataType.SET_DEVICE_NAME,
    DataType.IN_CALL,
    DataType.PING,
    DataType.VIDEO_MODE_ON,
    DataType.VIDEO_MODE_OFF,
    DataType.DANCE,
    0x15,  # the pose of the avatar
    DataType.START_AUDIO,
    DataType.STOP_AUDIO,
    0x08,
    0xFF,
], ids=int)
def test_the_apps_get_what_the_device_sends(kind: int) -> None:
    async def scenario(server: Server) -> None:
        device, app, stranger = [
            await server.device(), await server.phone(), await server.phone(B)
        ]
        device.send(encode(kind, b"x"))
        assert await app.got() == [encode(kind, b"x")]
        assert await stranger.got() == await device.got() == []

    play(scenario)


@pytest.mark.parametrize("kind", [
    DataType.PONG,
    DataType.CONTROL_AVATAR,
    DataType.CONTROL_MOTION,
    DataType.START_CAMERA,
    DataType.STOP_CAMERA,
    DataType.DECLINE_CALL,  # nobody has called
    DataType.ACCEPT_CALL,
    DataType.END_CALL,
    DataType.GET_DEVICE_NAME,  # it has none
    DataType.AIMED_PHOTO,  # nobody has asked for it
], ids=int)
def test_the_apps_do_not_get_the_rest(kind: int) -> None:
    async def scenario(server: Server) -> None:
        device, app = await server.device(), await server.phone()
        device.send(encode(kind, b"x"))
        assert await app.got() == await device.got() == []

    play(scenario)


@pytest.mark.parametrize("kind", [
    DataType.DECLINE_CALL,
    DataType.ACCEPT_CALL,
    DataType.IN_CALL,
    DataType.PING,
    DataType.DANCE,
    0x15,  # the pose of the avatar
    DataType.AIMED_PHOTO,
    DataType.DEVICE_ONLINE,
    0x08,
    0xFF,
], ids=int)
def test_the_own_device_gets_what_an_app_sends(kind: int) -> None:
    async def scenario(server: Server) -> None:
        alone = await server.phone(B)
        alone.send(encode(kind, b"x"))  # has no device
        device, app, second = [
            await server.device(), await server.phone(), await server.phone(name="b")
        ]
        app.send(encode(kind, b"x"))
        assert await device.got() == [encode(kind, b"x")]
        assert await second.got() == await alone.got() == []

    play(scenario)


@pytest.mark.parametrize("kind", [
    DataType.OPUS,
    DataType.CONTROL_AVATAR,
    DataType.CONTROL_MOTION,
    DataType.TEXT_MESSAGE,
    DataType.REQUEST_CALL,
], ids=int)
def test_the_named_device_gets_what_any_app_sends(kind: int) -> None:
    async def scenario(server: Server) -> None:
        device, own, app = [
            await server.device(), await server.device(B), await server.phone(B)
        ]
        app.send(to(A, kind), to(A, kind, b"\x00x"), encode(kind, A[:11].encode()))
        assert await device.got() == [encode(kind), encode(kind, b"\x00x")]
        app.send(to("9" * 12, kind))  # not there
        assert await own.got() == await app.got() == []

    play(scenario)


def test_text_for_a_device_reaches_its_apps_even_if_it_is_not_there() -> None:
    async def scenario(server: Server) -> None:
        app, sender = await server.phone(), await server.phone(B)
        sender.send(to(A, DataType.TEXT_MESSAGE, b"hi"))
        assert await app.got() == [encode(DataType.TEXT_MESSAGE, b"hi")]
        assert await sender.got() == []

    play(scenario)


def test_an_app_that_calls_two_devices_hangs_up_one_after_the_other() -> None:
    async def scenario(server: Server) -> None:
        devices = [await server.device(A), await server.device(B)]
        app = await server.phone("9" * 12)
        app.send(to(A, DataType.REQUEST_CALL), to(B, DataType.REQUEST_CALL))
        for device in devices:
            assert await device.got() == [encode(DataType.REQUEST_CALL)]
        ended = []
        for _ in devices:
            app.send(encode(DataType.END_CALL))
            got = [await device.got() for device in devices]
            ended.append([encode(DataType.END_CALL) in messages for messages in got])
        assert sorted(ended) == [[False, True], [True, False]]

    play(scenario)


def test_a_call_while_the_device_is_away() -> None:
    async def scenario(server: Server) -> None:
        device, app = await server.device(), await server.phone(B)
        other = await server.phone(B, "b")
        device.leave()
        await device.got()
        app.send(to(A, DataType.REQUEST_CALL, b"Ann"))
        assert await app.got() == []
        other.send(to(A, DataType.REQUEST_CALL))
        (busy,) = await other.got()
        assert busy[0] == DataType.IN_CALL
        device = await server.device()
        got = await device.got()
        assert [message[0] for message in got] == [DataType.TEXT_MESSAGE]  # only that it is back

    play(scenario)


def test_a_device_that_was_given_up_begins_without_its_call() -> None:
    async def scenario(server: Server) -> None:
        device, app = await server.device(), await server.phone(B)
        app.send(to(A, DataType.REQUEST_CALL))
        await device.got()
        device.send(encode(DataType.ACCEPT_CALL))
        await device.got()
        device.leave()
        for _ in range(7):
            await asyncio.sleep(5)
            app.send(encode(DataType.PONG))
        await app.got()
        device = await server.device()
        assert await device.got() == []
        device.send(PICTURE)
        assert PICTURE not in await app.got()

    play(scenario)


def test_the_photo_goes_to_who_asked_last() -> None:
    async def scenario(server: Server) -> None:
        device, first, second = [
            await server.device(), await server.phone(), await server.phone(name="b")
        ]
        first.send(encode(DataType.AIMED_PHOTO, b"{}"))
        await device.got()
        second.send(encode(DataType.AIMED_PHOTO, b"{}"))
        await device.got()
        photo = encode(DataType.AIMED_PHOTO, b"J")
        device.send(photo, photo)
        assert await second.got() == [photo, photo]
        assert await first.got() == []

    play(scenario)


def test_the_name() -> None:
    async def scenario(server: Server) -> None:
        app = await server.phone()
        name = encode(DataType.SET_DEVICE_NAME, "ロボ".encode())
        app.send(name)  # the device is not there
        assert await app.got() == [name]
        device, second = await server.device(), await server.phone(name="b")
        await app.got()
        for client in (device, second):
            client.send(encode(DataType.GET_DEVICE_NAME))
            assert await client.got() == [encode(DataType.GET_DEVICE_NAME, "ロボ".encode())]
        assert await app.got() == []
        second.send(encode(DataType.SET_DEVICE_NAME))
        assert await device.got() == await app.got() == [encode(DataType.SET_DEVICE_NAME)]
        app.send(encode(DataType.GET_DEVICE_NAME))
        assert await app.got() == []  # an empty name is none

    play(scenario)


# -- pictures and sound --------------------------------------------------------- #
@pytest.mark.parametrize("start, stop, message", [
    (DataType.START_CAMERA, DataType.STOP_CAMERA, PICTURE),
    (DataType.START_AUDIO, DataType.STOP_AUDIO, SOUND),
], ids=["camera", "audio"])
def test_a_stream_runs_while_somebody_wants_it(start: int, stop: int, message: bytes) -> None:
    async def scenario(server: Server) -> None:
        device, first, second = [
            await server.device(), await server.phone(B), await server.phone(B, "b")
        ]
        device.send(message)
        assert await device.got() == [encode(stop)]
        first.send(to(A, stop))  # had not started it
        assert await device.got() == []
        first.send(to(A, start))
        assert await device.got() == [to(A, start)]
        second.send(to(A, start))
        assert await device.got() == [to(A, start)]
        device.send(message)
        assert await first.got() == await second.got() == [message]
        first.send(to(A, stop))
        assert await device.got() == []
        device.send(message)
        assert (await first.got(), await second.got()) == ([], [message])
        second.leave()
        await second.got()
        device.send(message)  # nobody is connected any more
        assert await device.got() == [encode(stop)]
        first.send(to(A, start), to("9" * 12, start), to(A, stop))
        assert await device.got() == [to(A, start)]  # the lost one still counts

    play(scenario)


def test_whoever_asks_for_sound_twice_gets_it_twice() -> None:
    async def scenario(server: Server) -> None:
        device, app = await server.device(), await server.phone()
        app.send(to(A, DataType.START_AUDIO), to(A, DataType.START_AUDIO))
        assert await device.got() == [to(A, DataType.START_AUDIO)]
        device.send(SOUND)
        assert await app.got() == [SOUND, SOUND]
        app.send(to(A, DataType.STOP_AUDIO))
        assert await device.got() == [to(A, DataType.STOP_AUDIO)]
        device.send(SOUND)
        assert await app.got() == []
        app.send(to(A, DataType.START_CAMERA), to(A, DataType.START_CAMERA))
        device.send(PICTURE)
        assert await app.got() == [PICTURE]

    play(scenario)


def test_a_caller_who_already_watched_gets_every_picture_twice() -> None:
    async def scenario(server: Server) -> None:
        device, app = await server.device(), await server.phone()
        app.send(to(A, DataType.START_CAMERA), to(A, DataType.START_AUDIO))
        app.send(to(A, DataType.REQUEST_CALL))
        await device.got()
        device.send(encode(DataType.ACCEPT_CALL))
        assert await device.got() == []  # both run already
        device.send(PICTURE, SOUND)
        assert await app.got() == [encode(DataType.ACCEPT_CALL), PICTURE, PICTURE, SOUND]
        app.send(encode(DataType.END_CALL))
        assert await device.got() == [encode(DataType.END_CALL), STOP_CAMERA, STOP_AUDIO]
        device.send(PICTURE)
        assert await app.got() == []

    play(scenario)


def test_a_caller_joins_who_listens_already() -> None:
    async def scenario(server: Server) -> None:
        device, app, listener = [
            await server.device(), await server.phone(), await server.phone(name="b")
        ]
        listener.send(to(A, DataType.START_CAMERA), to(A, DataType.START_AUDIO))
        app.send(to(A, DataType.REQUEST_CALL))
        await device.got()
        device.send(encode(DataType.ACCEPT_CALL))
        assert await device.got() == []  # both run already
        device.send(PICTURE, SOUND)
        assert await listener.got() == [PICTURE, SOUND]
        assert await app.got() == [encode(DataType.ACCEPT_CALL), PICTURE, SOUND]

    play(scenario)


def test_the_robot_gets_the_phones_pictures_only_while_it_shows_them() -> None:
    async def scenario(server: Server) -> None:
        device, app = await server.device(), await server.phone(B)
        on, off = to(A, DataType.VIDEO_MODE_ON), to(A, DataType.VIDEO_MODE_OFF)
        picture = to(A, DataType.JPEG, b"J")
        app.send(off, picture)
        assert await device.got() == []
        app.send(on, on, picture)
        assert await device.got() == [on, PICTURE]
        app.send(off, off, picture)
        assert await device.got() == [off]

    play(scenario)


# -- calls ------------------------------------------------------------------------ #
def test_a_declined_call_frees_the_line() -> None:
    async def scenario(server: Server) -> None:
        device, app, other = [
            await server.device(), await server.phone(B), await server.phone(B, "b")
        ]
        call, busy = to(A, DataType.REQUEST_CALL), encode(
            DataType.IN_CALL, b"The other party is currently in a call"
        )
        app.send(call, call)  # the same caller may ring again
        assert await device.got() == [encode(DataType.REQUEST_CALL)] * 2
        other.send(call)
        assert await other.got() == [busy]
        device.send(encode(DataType.DECLINE_CALL, b"x"))
        assert await app.got() == [encode(DataType.DECLINE_CALL, b"x")]
        device.send(encode(DataType.DECLINE_CALL))
        assert await app.got() == []
        other.send(call)
        assert await device.got() == [encode(DataType.REQUEST_CALL)]

    play(scenario)


def test_after_the_robot_hangs_up_the_line_stays_busy() -> None:
    async def scenario(server: Server) -> None:
        device, app, other = [
            await server.device(), await server.phone(B), await server.phone(B, "b")
        ]
        app.send(to(A, DataType.REQUEST_CALL))
        await device.got()
        device.send(encode(DataType.ACCEPT_CALL))
        other.send(to(A, DataType.START_CAMERA))
        await device.got()
        device.send(encode(DataType.END_CALL, b"x"))
        assert (await app.got())[-1] == encode(DataType.END_CALL, b"x")
        assert await device.got() == [STOP_AUDIO]  # the other one still watches
        other.send(to(A, DataType.REQUEST_CALL))
        assert (await other.got())[0][0] == DataType.IN_CALL
        other.send(encode(DataType.END_CALL))  # is not in the call
        assert await device.got() == []
        app.send(encode(DataType.END_CALL))
        assert await device.got() == [encode(DataType.END_CALL), STOP_AUDIO]
        other.send(to(A, DataType.REQUEST_CALL))
        assert await device.got() == [encode(DataType.REQUEST_CALL)]

    play(scenario)


# -- broken messages and connections ------------------------------------------------ #
@pytest.mark.parametrize("message", [
    b"",
    b"\x14\0\0\0",
    b"\x14\xff\xff",  # no length yet, however large
    b"\x14\0\0\0\x02abc",  # says too little
    b"\x14\0\0\0\x04abc",  # says too much
    b"\x14\0\0\x01\xfbabc",  # as much as fits into the server's buffer
])
def test_a_wrong_length_is_passed_over(message: bytes) -> None:
    async def scenario(server: Server) -> None:
        for sender, receiver in (
            (await server.device(), await server.phone()),
            (await server.phone(B), await server.device(B)),
        ):
            sender.send(message, "next")
            assert await receiver.got() == ["next"]

    play(scenario)


@pytest.mark.parametrize("message", [
    b"\x14\0\0\x01\xfcabc",
    b"\x14\x03\0\0\0abc",  # the bytes in the wrong order
    b"\x14\0\0\x10\0" + bytes(1000),
])
def test_a_far_too_large_length_ends_the_connection(message: bytes, server_log) -> None:
    async def scenario(server: Server) -> None:
        for sender, receiver in (
            (await server.device(), await server.phone()),
            (await server.phone(B), await server.device(B)),
        ):
            sender.send(message, "next")
            assert await receiver.got() == []
            assert sender.closed and not receiver.closed

    play(scenario)
    assert "長さ" in server_log.text
    assert "Traceback" not in server_log.text


def test_a_client_that_does_not_read_delays_no_other() -> None:
    async def scenario(server: Server) -> None:
        device, slow, app = [
            await server.device(), await server.phone(), await server.phone(name="b")
        ]
        slow.is_stuck = True
        numbers = [str(n) for n in range(150)]
        for number in numbers:
            device.send(number)
            await asyncio.sleep(0)
        assert await app.got() == numbers
        slow.is_stuck = False
        assert await slow.got() == numbers[:101]  # one on its way, 100 waiting
        device.send("later")
        assert await slow.got() == ["later"]

    play(scenario)


def test_a_client_that_vanishes_ends_quietly(server_log) -> None:
    async def scenario(server: Server) -> None:
        device, app = await server.device(), await server.phone()
        app.is_broken = True
        device.send("x")
        await device.got()
        await app.served
        again = await server.phone()
        device.send("y")
        assert await again.got() == ["y"]

    play(scenario)
    assert "Traceback" not in server_log.text


def test_a_long_message_is_passed_on() -> None:
    async def scenario(server: Server) -> None:
        device, app = await server.device(), await server.phone()
        message = encode(DataType.DANCE, bytes(100_000))
        app.send(message)
        assert await device.got() == [message]

    play(scenario)


def test_the_server_stops_with_clients_connected() -> None:
    async def main() -> None:
        server = Server()
        async with server.app.router.lifespan_context(server.app):
            device = await server.device()
        await asyncio.sleep(20)
        assert await device.pings() == 0
        device.served.cancel()
        with pytest.raises(asyncio.CancelledError):
            await device.served

    run(main())


def test_answers_that_nobody_asked_for_change_nothing() -> None:
    async def scenario(server: Server) -> None:
        device, app = await server.device(), await server.phone()
        for kind in (
            DataType.ACCEPT_CALL, DataType.DECLINE_CALL, DataType.END_CALL, DataType.AIMED_PHOTO,
        ):
            device.send(encode(kind))
        device.send("next")
        assert await app.got() == ["next"]
        assert await device.got() == []

    play(scenario)


def test_the_line_stays_busy_when_somebody_else_is_lost() -> None:
    async def scenario(server: Server) -> None:
        device, app, other, lost = [
            await server.device(), *[await server.phone(B, name) for name in "abc"]
        ]
        app.send(to(A, DataType.REQUEST_CALL))
        for _ in range(6):
            await asyncio.sleep(5)
            for client in (device, app, other):
                client.send(encode(DataType.PONG))
        await asyncio.sleep(1)
        assert lost.closed
        await other.got()
        other.send(to(A, DataType.REQUEST_CALL))
        assert (await other.got())[0][0] == DataType.IN_CALL

    play(scenario)


def test_other_commands_do_not_take_the_photo_from_who_asked() -> None:
    async def scenario(server: Server) -> None:
        device, app, other = [
            await server.device(), await server.phone(), await server.phone(name="b")
        ]
        app.send(encode(DataType.AIMED_PHOTO))
        await device.got()
        other.send(encode(DataType.DANCE, b"[]"))
        await device.got()
        device.send(encode(DataType.AIMED_PHOTO, b"J"))
        assert await app.got() == [encode(DataType.AIMED_PHOTO, b"J")]
        assert await other.got() == []

    play(scenario)
