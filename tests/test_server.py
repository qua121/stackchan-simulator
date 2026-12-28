"""The dashboard's server as pages and other programs meet it, on a simulated clock.
Expected: web/contract.py and the README."""

from __future__ import annotations

import asyncio
import base64
import errno
import json
import math
from collections.abc import Awaitable, Callable

import httpx
import pytest
from starlette.staticfiles import StaticFiles
from virtual_time import run

from stackchan_sim import params
from stackchan_sim.web import contract, server
from stackchan_sim.web.server import ConnectionManager, create_app
from stackchan_sim.web.simloop import SimLoop

LONG = 0.3  # s; enough for what the robot does at once


class Page:
    """A page of the dashboard, or another program, connected to ``/ws``."""

    def __init__(self, app, origin: str | None = None) -> None:
        self._inbox: asyncio.Queue[dict] = asyncio.Queue()
        self._inbox.put_nowait({"type": "websocket.connect"})
        self._got: list[dict] = []
        self.closed: int | None = None
        headers = [(b"host", b"robot:8000")]
        if origin is not None:
            headers.append((b"origin", origin.encode()))
        scope = {"type": "websocket", "path": "/ws", "query_string": b"", "headers": headers}
        self.served = asyncio.create_task(app(scope, self._inbox.get, self._send))

    async def _send(self, message: dict) -> None:
        if message["type"] == "websocket.send":
            self._got.append(json.loads(message["text"]))
        elif message["type"] == "websocket.close":
            self.closed = message["code"]
            self.leave()

    def send(self, type_: str, **fields) -> None:
        self.send_raw(text=json.dumps({"type": type_, **fields}))

    def send_raw(self, **content) -> None:
        self._inbox.put_nowait({"type": "websocket.receive", **content})

    def leave(self) -> None:
        self._inbox.put_nowait({"type": "websocket.disconnect", "code": 1001})

    async def got(self, *types: str) -> list[dict]:
        """The messages of these types (or all but telemetry) since the last call."""
        await asyncio.sleep(LONG)
        got, self._got = self._got, []
        return [
            m for m in got
            if (m["type"] in types if types else m["type"] != contract.MSG_TELEMETRY)
        ]

    async def state(self) -> dict:
        """The latest state, which has to have changed."""
        return (await self.got(contract.MSG_STATE))[-1]

    async def error(self) -> str:
        """The only answer, which has to be an error."""
        (answer,) = await self.got()
        assert answer["type"] == contract.MSG_ERROR
        return answer["message"]


class Dashboard:
    def __init__(self, profile: str = params.DEFAULT_PROFILE, **parts) -> None:
        manager = ConnectionManager()
        self.sim = SimLoop(manager.broadcast, profile=profile)
        parts = {name: part(self.sim) for name, part in parts.items()}
        self.app = create_app(self.sim, manager, **parts)
        transport = httpx.ASGITransport(self.app)
        self.http = httpx.AsyncClient(transport=transport, base_url="http://robot:8000")

    async def page(self) -> Page:
        page = Page(self.app)
        await page.got()
        return page


def play(scenario: Callable[[Dashboard], Awaitable[None]], *args, **parts) -> None:
    async def main() -> None:
        dashboard = Dashboard(*args, **parts)
        async with dashboard.app.router.lifespan_context(dashboard.app):
            await scenario(dashboard)

    run(main())


# -- connecting ------------------------------------------------------------------- #
def test_what_a_page_gets_first() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        sim = dashboard.sim
        page = Page(dashboard.app)
        got = await page.got()
        assert got == [sim.state_message(), contract.traffic_message([], everything=True)]
        sim.traffic.add("http", "/face")
        await sim.show_preview(b"P", "image/png")
        await sim.set_video_frame(b"V")
        await page.got()
        got = await Page(dashboard.app).got()
        assert [m["type"] for m in got] == [
            contract.MSG_STATE,
            contract.MSG_TRAFFIC,
            contract.MSG_PREVIEW_IMAGE,
            contract.MSG_VIDEO_FRAME,
        ]
        assert got[1]["all"] and [e["title"] for e in got[1]["entries"]] == ["/face"]
        assert got[2] == contract.preview_image(b"P", "image/png")
        assert got[3] == contract.video_frame(b"V")

    play(scenario, "m5stack")


@pytest.mark.parametrize("origin, is_welcome", [
    (None, True),
    ("http://robot:8000", True),
    ("https://robot:8000", True),
    ("http://localhost:3000", True),
    ("http://robot:8001", False),
    ("http://robot", False),
    ("https://example.com", False),
    ("null", False),
    ("", False),
])
def test_other_web_sites_are_refused(origin: str | None, is_welcome: bool) -> None:
    async def scenario(dashboard: Dashboard) -> None:
        page = Page(dashboard.app, origin)
        got = await page.got()
        assert bool(got) == is_welcome
        assert page.closed == (None if is_welcome else 1008)

    play(scenario)


# -- commands ----------------------------------------------------------------------- #
def test_every_page_sees_a_change() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        page, other = await dashboard.page(), await dashboard.page()
        page.send(contract.MSG_SET_MODE, mode=contract.MODE_GAZE)
        assert (await page.state())["mode"] == contract.MODE_GAZE
        assert await other.got() == [dashboard.sim.state_message()]
        page.leave()
        other.send(contract.MSG_SET_MODE, mode=contract.MODE_IDLE)
        assert (await other.state())["mode"] == contract.MODE_IDLE
        assert await page.got() == []

    play(scenario)


def test_servo_profile_and_gains() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        page = await dashboard.page()
        for servo in params.SERVOS:
            page.send(contract.MSG_SET_SERVO, servo=servo)
            assert (await page.state())["servo"] == servo
        for profile in params.MASS_PROFILES:
            page.send(contract.MSG_SET_PROFILE, profile=profile)
            assert (await page.state())["profile"] == profile
        page.send(contract.MSG_SET_GAINS, kp=2, kv=0.25)
        state = await page.state()
        assert (state["kp"], state["kv"]) == (2.0, 0.25)
        page.send(contract.MSG_RESET)
        state = await page.state()
        assert (state["kp"], state["profile"]) == (2.0, profile)
        assert dashboard.sim.t < 2 * LONG

    play(scenario)


@pytest.mark.parametrize("command", [
    {"type": "set_mode", "mode": "fast"},
    {"type": "set_mode"},
    {"type": "set_mode", "mode": ["idle"]},
    {"type": "set_servo", "servo": "SG90X"},
    {"type": "set_profile", "profile": ""},
    {"type": "set_target", "pan": 0.5, "tilt": "x"},
    {"type": "set_target", "pan": 0.5},
    {"type": "set_target", "pan": 0.5, "tilt": 0.5, "speed": "fast"},
    {"type": "set_target", "pan": 0.5, "tilt": 10**400},
    {"type": "set_gaze", "x": 1, "y": 1, "z": None},
    {"type": "set_gains", "kp": 9, "kv": "x"},
    {"type": "set_gains", "kp": 9, "kv": None},
    {"type": "set_gains", "kp": -0.1, "kv": 0.1},
    {"type": "set_gains", "kp": 9, "kv": -0.1},
    {"type": "set_gains", "kp": "nan", "kv": 0.1},
    {"type": "set_gains", "kp": 9, "kv": "inf"},
    {"type": "set_target", "pan": "nan", "tilt": 0.5},
    {"type": "set_target", "pan": 0.5, "tilt": "-inf"},
    {"type": "set_gaze", "x": 1, "y": 1, "z": "NaN"},
    {"type": "play"},
    {"type": "seek", "index": 0},
    {"type": "touch", "intensity": 3},
    {"type": "touch"},
    {"type": "hold_head", "pan": 0, "tilt": 0},  # not the official product
    {"type": "set_battery", "level": 101, "charging": True},
    {"type": "set_battery", "level": -1, "charging": True},
    {"type": "set_battery", "level": 50.5, "charging": True},
    {"type": "set_battery", "level": 50},
    {"type": "press", "area": "nowhere"},
    {"type": "press"},
    {"type": "press", "area": []},
    {"type": "nonsense"},
    {"type": None},
    {"type": []},
    {},
], ids=json.dumps)
def test_a_wrong_command_changes_nothing(command: dict) -> None:
    async def scenario(dashboard: Dashboard) -> None:
        sim = dashboard.sim
        page = await dashboard.page()
        before = sim.state_message(), sim.manual_pan, sim.manual_tilt, sim.gaze_target.tolist()
        page.send_raw(text=json.dumps(command))
        assert await page.error()
        after = sim.state_message(), sim.manual_pan, sim.manual_tilt, sim.gaze_target.tolist()
        assert after == before
        page.send(contract.MSG_SET_MODE, mode=contract.MODE_IDLE)
        assert (await page.state())["mode"] == contract.MODE_IDLE

    play(scenario)


@pytest.mark.parametrize("content", [
    {"text": ""},
    {"text": "{"},
    {"text": "[]"},
    {"text": "null"},
    {"text": "5"},
    {"text": '"reset"'},
    {"text": "[" * 100_000},
    {"text": '{"type": "set_gains", "kp": 1%s, "kv": 0}' % ("0" * 5000)},
    {"bytes": b'{"type": "reset"}'},
    {"bytes": b"\xff", "text": None},
], ids=lambda content: repr(content)[:30])
def test_what_is_no_object_is_reported(content: dict) -> None:
    async def scenario(dashboard: Dashboard) -> None:
        page = await dashboard.page()
        page.send_raw(**content)
        assert "JSON" in await page.error()
        page.send(contract.MSG_SET_MODE, mode=contract.MODE_IDLE)
        assert (await page.state())["mode"] == contract.MODE_IDLE

    play(scenario)


def test_targets() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        sim, page = dashboard.sim, await dashboard.page()
        page.send(contract.MSG_SET_TARGET, pan=0.5, tilt=0.6)
        page.send(contract.MSG_SET_TARGET, pan=None, tilt=0.7)
        assert await page.got() == []
        assert (sim.manual_pan, sim.manual_tilt) == (0.5, 0.7)
        page.send(contract.MSG_SET_TARGET, pan=100, tilt=-100, speed=None)
        await page.got()
        limits = params.LIMITS
        assert (sim.manual_pan, sim.manual_tilt) == (limits.pan_max, limits.tilt_min)
        page.send(contract.MSG_SET_GAZE, x=1, y=2.5, z=-3)
        assert await page.got() == []
        telemetry = (await page.got(contract.MSG_TELEMETRY))[-1]
        assert telemetry["gaze"] == [1.0, 2.5, -3.0]
        assert telemetry["manual"] == [limits.pan_max, limits.tilt_min]

    play(scenario)


def test_the_product_moves_as_fast_as_told() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        page = await dashboard.page()
        moved = []
        for speed in (None, 0, 1000):
            page.send(contract.MSG_RESET)
            page.send(contract.MSG_SET_TARGET, pan=1.0, tilt=0.5, speed=speed)
            await page.got()
            moved.append(dashboard.sim.head_pose()[0])
        default, slow, fast = moved
        assert slow < default < fast

    play(scenario, "m5stack")


def test_a_hand_on_the_product() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        sim, page = dashboard.sim, await dashboard.page()
        page.send(contract.MSG_HOLD_HEAD, pan=0.4, tilt=None)
        telemetry = await page.got()  # the telemetry shows it, so no state is sent
        assert telemetry == []
        telemetry = await page.got(contract.MSG_TELEMETRY)
        assert telemetry[-1]["hand"][0] == pytest.approx(0.4)
        page.send(contract.MSG_HOLD_HEAD, pan=None, tilt=None)
        assert (await page.got(contract.MSG_TELEMETRY))[-1]["hand"] in (None, [None, None])
        touched, shaken = [], []
        sim.touch, sim.shake = touched.append, lambda: shaken.append(1)
        page.send(contract.MSG_TOUCH, intensity=[0, 3, 0])
        page.send(contract.MSG_SHAKE)
        assert await page.got() == []
        assert (touched, shaken) == ([[0, 3, 0]], [1])
        page.leave()  # the finger is gone with the page
        await page.got()
        assert touched[1:] == [(0, 0, 0)]

        page = await dashboard.page()
        page.send(contract.MSG_TOUCH, intensity=[1, 0, 0])
        page.send(contract.MSG_TOUCH, intensity=[0, 0, 0])
        await page.got()
        page.leave()
        await page.got()
        assert touched[2:] == [[1, 0, 0], [0, 0, 0]]

    play(scenario, "m5stack")


@pytest.mark.parametrize("hand", [
    {"pan": "nan", "tilt": 0.5}, {"pan": 0.5, "tilt": "nan"}, {"pan": 0.5, "tilt": "x"},
    {"pan": "inf", "tilt": None}, {"pan": 0.5},
])
def test_a_hand_that_is_no_place_leaves_the_head_alone(hand: dict) -> None:
    async def scenario(dashboard: Dashboard) -> None:
        page = await dashboard.page()
        page.send(contract.MSG_HOLD_HEAD, pan=0.1, tilt=0.3)
        await page.got()
        page.send(contract.MSG_HOLD_HEAD, **hand)
        assert await page.error()
        telemetry = await page.got(contract.MSG_TELEMETRY)
        assert telemetry[0]["t"] < telemetry[-1]["t"]
        assert telemetry[-1]["hand"] == pytest.approx([0.1, 0.3])

    play(scenario, "m5stack")


def test_a_wrong_target_leaves_the_product_alone() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        sim, page = dashboard.sim, await dashboard.page()
        before = sim.manual_pan, sim.manual_tilt
        page.send(contract.MSG_SET_TARGET, pan="nan", tilt=0.5)
        assert await page.error()
        assert (sim.manual_pan, sim.manual_tilt) == before

    play(scenario, "m5stack")


def test_a_page_that_goes_lets_go_only_of_what_it_holds() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        sim = dashboard.sim
        first, second = await dashboard.page(), await dashboard.page()
        touched = []
        sim.touch = touched.append

        async def hand() -> list:
            return (await second.got(contract.MSG_TELEMETRY))[-1]["hand"]

        for page, pan in ((first, 0.1), (second, 0.2)):
            page.send(contract.MSG_HOLD_HEAD, pan=pan, tilt=0.3)
            page.send(contract.MSG_TOUCH, intensity=[1, 0, 0])
            await page.got()
        first.leave()  # the second page has taken over from it
        assert await hand() == pytest.approx([0.2, 0.3])
        assert touched == [[1, 0, 0]] * 2
        third = await dashboard.page()
        third.send(contract.MSG_HOLD_HEAD, pan=0.4, tilt=None)
        await third.got()
        third.leave()
        assert await hand() is None

        third = await dashboard.page()
        third.send(contract.MSG_HOLD_HEAD, pan=0.4, tilt=None)
        third.send(contract.MSG_SET_PROFILE, profile="report")  # which no hand can hold
        await third.got()
        third.leave()
        await second.got()
        second.send(contract.MSG_SET_MODE, mode=contract.MODE_IDLE)
        assert (await second.state())["profile"] == "report"

    play(scenario, "m5stack")


def test_battery_speech_and_reminder() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        sim, page = dashboard.sim, await dashboard.page()
        for level, charging in ((0, True), (100, False)):
            page.send(contract.MSG_SET_BATTERY, level=level, charging=charging)
            state = await page.state()
            assert (state["battery_level"], state["battery_charging"]) == (level, charging)
        for on in (True, False):
            page.send(contract.MSG_SET_SPEECH_FAILS, on=on)
            assert (await page.state())["speech_fails"] is on
        sim.create_reminder(0, "tea", False)
        assert (await page.got(contract.MSG_TELEMETRY))[-1]["reminder"] is not None
        page.send(contract.MSG_DISMISS_REMINDER)
        assert await page.got() == []
        assert (await page.got(contract.MSG_TELEMETRY))[-1]["reminder"] is None

    play(scenario, "m5stack")


# -- the recording ------------------------------------------------------------------- #
def test_recordings_that_overlap_with_other_commands() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        page = await dashboard.page()

        async def do(type_: str, **fields) -> tuple[str, int]:
            page.send(type_, **fields)
            state = await page.state()
            return state["rec_state"], state["rec_len"]

        await do(contract.MSG_REC_START)
        for index in (None, "x"):
            page.send(contract.MSG_SEEK, index=index)
            assert await page.error()
        page.send(contract.MSG_SEEK)
        assert await page.error()
        state, length = await do(contract.MSG_PLAY)  # ends the recording
        assert state == contract.REC_PLAYING and length > 20
        await do(contract.MSG_SEEK, index=length - 1)
        state, again = await do(contract.MSG_REC_START)
        assert state == contract.REC_RECORDING and again < length  # a new one
        await page.got()
        state, length = await do(contract.MSG_REC_STOP)
        assert state == contract.REC_IDLE
        page.send(contract.MSG_PLAY)
        frames = await page.got(contract.MSG_TELEMETRY)
        first = next(f["frame_idx"] for f in frames if f["rec_state"] == contract.REC_PLAYING)
        assert first < 5  # from its start

    play(scenario)


def test_a_reset_ends_the_recording_because_its_time_starts_again() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        page = await dashboard.page()
        page.send(contract.MSG_REC_START)
        await page.got()
        page.send(contract.MSG_RESET)
        state = await page.state()
        assert state["rec_state"] == contract.REC_IDLE and state["rec_len"] > 10
        await page.got()
        rows = (await dashboard.http.get("/api/recording.csv")).text.splitlines()[1:]
        times = [float(row.split(",")[0]) for row in rows]
        assert len(times) == state["rec_len"] and times == sorted(times)

    play(scenario)


def test_recording() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        page = await dashboard.page()

        async def do(type_: str, **fields) -> tuple[str, int]:
            page.send(type_, **fields)
            state = await page.state()
            return state["rec_state"], state["rec_len"]

        assert (await do(contract.MSG_REC_START))[0] == contract.REC_RECORDING
        page.send(contract.MSG_SET_TARGET, pan=0.5, tilt=0.5)
        await page.got()
        state, length = await do(contract.MSG_REC_STOP)
        assert state == contract.REC_IDLE and length > 20
        answer = await dashboard.http.get("/api/recording.csv")
        assert 'filename="recording.csv"' in answer.headers["content-disposition"]
        rows = answer.text.splitlines()
        assert len(rows) == 1 + length
        times = [float(row.split(",")[0]) for row in rows[1:]]
        assert times == sorted(times)
        assert await do(contract.MSG_SEEK, index=length + 5) == (contract.REC_PAUSED, length)
        frame = (await page.got(contract.MSG_TELEMETRY))[-1]
        assert frame["frame_idx"] == length - 1
        assert frame["pan"] == pytest.approx(float(rows[-1].split(",")[1]))
        await do(contract.MSG_SEEK, index=-1)
        assert (await page.got(contract.MSG_TELEMETRY))[-1]["frame_idx"] == 0
        assert (await do(contract.MSG_PLAY))[0] == contract.REC_PLAYING
        assert (await do(contract.MSG_PAUSE))[0] == contract.REC_PAUSED
        frames = await page.got(contract.MSG_TELEMETRY)
        first, last = frames[0]["frame_idx"], frames[-1]["frame_idx"]
        assert 0 < first == last < length
        page.send(contract.MSG_SET_TARGET, pan=0.1, tilt="x")
        assert await page.error()
        assert dashboard.sim.rec_state == contract.REC_PAUSED
        assert (await do(contract.MSG_REC_STOP))[0] == contract.REC_IDLE

    play(scenario)


# -- the log ------------------------------------------------------------------------- #
def test_the_log_of_messages() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        page = await dashboard.page()
        call = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        assert (await dashboard.http.post("/mcp", json=call)).status_code == 200
        (news,) = await page.got(contract.MSG_TRAFFIC)
        assert not news["all"]
        assert [e["channel"] for e in news["entries"]] == ["mcp"]
        answer = await dashboard.http.get("/api/traffic.json")
        assert answer.json() == {"entries": news["entries"]}
        assert 'filename="traffic.json"' in answer.headers["content-disposition"]
        other = await dashboard.page()
        page.send(contract.MSG_CLEAR_TRAFFIC)
        empty = [contract.traffic_message([], everything=True)]
        assert await page.got() == await other.got() == empty
        assert (await dashboard.http.get("/api/traffic.json")).json() == {"entries": []}

    play(scenario)


# -- microphone, presses and pictures --------------------------------------------------- #
class Listener:
    """Stands in for a screen, a remote control client or a conversation."""

    def __init__(self, _sim: SimLoop) -> None:
        self.did: list = []

    async def run(self) -> None:
        await asyncio.Event().wait()

    async def press(self, area: str = "(no name)") -> None:
        if area == "slow":
            try:
                await asyncio.sleep(1000)
            finally:
                self.did.append("stopped")
        if area == "bad":
            raise ValueError("not there")
        self.did.append(area)

    async def _hear(self, sound: object) -> None:
        self.did.append(sound)

    hear = _hear

    def hear_pcm(self, sound: bytes) -> None:
        self.did.append(sound)

    def recorded(self) -> None:
        self.did.append("recorded")


def _listeners(*names: str) -> tuple[dict[str, Listener], dict]:
    listeners = {name: Listener(None) for name in names}
    return listeners, {name: lambda _sim, it=it: it for name, it in listeners.items()}


def test_sound_and_text_of_the_microphone() -> None:
    listeners, parts = _listeners("screen", "agent")
    screen, agent = listeners.values()

    async def scenario(dashboard: Dashboard) -> None:
        page = await dashboard.page()
        sound = base64.b64encode(b"\0\xff").decode()
        page.send(contract.MSG_MIC_AUDIO, opus=sound)
        page.send(contract.MSG_MIC_PCM, pcm=sound)
        page.send(contract.MSG_RECORDED)
        for bad in ({}, {"opus": 5, "pcm": 5}, {"opus": "a", "pcm": "a"}, {"opus": "あ", "pcm": "あ"}):
            page.send(contract.MSG_MIC_AUDIO, **bad)
            page.send(contract.MSG_MIC_PCM, **bad)
        assert await page.got() == []
        assert agent.did == [b"\0\xff"]
        assert screen.did == [b"\0\xff", "recorded"]
        screen.did.clear()
        for fields in ({"text": "やあ"}, {"text": ""}, {}, {"text": None}):
            page.send(contract.MSG_USER_UTTERANCE, **fields)
        assert await page.got() == []
        assert screen.did == ["やあ", "", "", ""]

    play(scenario, **parts)


def test_sound_without_a_conversation_is_passed_over() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        page = await dashboard.page()
        page.send(contract.MSG_MIC_AUDIO, opus="AAAA")
        assert await page.got() == []
        assert page.closed is None

    play(scenario)


@pytest.mark.parametrize("names, area, who, what", [
    (("screen", "remote", "agent"), "accept", "remote", "accept"),
    (("screen", "remote", "agent"), "face", "remote", "face"),
    (("screen", "remote"), "toast", "remote", "toast"),
    (("screen", "agent"), "face", "agent", "(no name)"),
    (("screen", "agent"), "accept", "screen", "accept"),
    (("screen", "remote", "agent"), "listen", "screen", "listen"),
    (("screen",), "face", "screen", "face"),
])
def test_who_gets_a_press(names, area: str, who: str, what: str) -> None:
    listeners, parts = _listeners(*names)

    async def scenario(dashboard: Dashboard) -> None:
        page = await dashboard.page()
        page.send(contract.MSG_PRESS, area=area)
        assert await page.got() == []

    play(scenario, **parts)
    assert {name: it.did for name, it in listeners.items() if it.did} == {who: [what]}


def test_a_long_action_delays_nothing_and_ends_with_the_server() -> None:
    listeners, parts = _listeners("screen")

    async def scenario(dashboard: Dashboard) -> None:
        page, other = await dashboard.page(), await dashboard.page()
        for area in ("slow", "bad", "head"):
            page.send(contract.MSG_PRESS, area=area)
        assert await page.error() == "not there"
        assert await other.got() == []  # only who pressed is told
        assert listeners["screen"].did == ["head"]

    async def main() -> None:
        dashboard = Dashboard(**parts)
        async with dashboard.app.router.lifespan_context(dashboard.app):
            await scenario(dashboard)
        assert listeners["screen"].did == ["head", "stopped"]

    run(main())


def test_an_unexpected_failure_ends_only_this_connection(server_log) -> None:
    listeners, parts = _listeners("screen")

    def fail() -> None:
        raise RuntimeError("unexpected")

    listeners["screen"].recorded = fail

    async def scenario(dashboard: Dashboard) -> None:
        page, other = await dashboard.page(), await dashboard.page()
        page.send(contract.MSG_RECORDED)
        await page.got()
        assert page.closed == 1013 and other.closed is None

    play(scenario, **parts)
    assert "unexpected" in server_log.text


def test_a_picture_of_the_screen() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        page = await dashboard.page()
        asked = asyncio.create_task(dashboard.sim.take_snapshot(70))
        (request,) = await page.got()
        assert request == contract.take_snapshot(request["id"], 70)
        jpeg = base64.b64encode(b"J").decode()
        for bad in (
            {}, {"id": request["id"]}, {"id": request["id"], "jpeg": 5}, {"id": [], "jpeg": jpeg},
            {"id": request["id"] + 1, "jpeg": jpeg},
        ):
            page.send(contract.MSG_SNAPSHOT, **bad)
        assert await page.got() == [] and not asked.done()
        page.send(contract.MSG_SNAPSHOT, id=request["id"], jpeg=jpeg)
        page.send(contract.MSG_SNAPSHOT, id=request["id"], jpeg="")  # too late
        assert await page.got() == []
        assert await asked == b"J"

    play(scenario, "m5stack")


# -- starting and stopping --------------------------------------------------------------- #
def test_a_part_that_has_failed_does_not_keep_the_others(server_log) -> None:
    listeners, parts = _listeners("remote", "agent", "radio", "screen")
    ended = []

    def running(name: str):
        async def work() -> None:
            if name == "remote":
                raise RuntimeError("broken part")
            try:
                await asyncio.Event().wait()
            finally:
                ended.append(name)

        return work

    for name, listener in listeners.items():
        listener.run = running(name)

    async def scenario(dashboard: Dashboard) -> None:
        await (await dashboard.page()).got()
        assert ended == []

    play(scenario, **parts)
    assert sorted(ended) == ["agent", "radio", "screen"]
    assert "broken part" in server_log.text
    assert server_log.text.count("途中で止まっていた") == 1


# -- other addresses ------------------------------------------------------------------------ #
def test_status() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        page = await dashboard.page()
        page.send(contract.MSG_SET_TARGET, pan=0.3, tilt=0.6)
        for _ in range(8):
            await page.got()
        dashboard.sim.set_expression(1)
        status = (await dashboard.http.get("/api/status.json")).json()
        assert set(status) == set(contract.Status.__dataclass_fields__)
        assert status["pan_deg"] == pytest.approx(math.degrees(0.3), abs=1)
        assert status["tilt_deg"] == pytest.approx(math.degrees(0.6), abs=1)
        assert (status["mode"], status["expression"]) == ("manual", "happy")

    play(scenario)


@pytest.mark.parametrize("name", [
    "%00.stl", "x" * 300 + ".stl", "..%5c..%5cstackchan.xml", "%2e%2e%2fstackchan.xml",
    "feet_SCS0009.stl%2f", "feet_SCS0009", ".stl", "C:%5cx.stl", "%ff.stl",
])
def test_what_is_no_mesh(name: str) -> None:
    async def scenario(dashboard: Dashboard) -> None:
        assert (await dashboard.http.get(f"/meshes/{name}")).status_code == 404

    play(scenario)


@pytest.mark.parametrize("path", ["/%00", "/" + "x" * 300, "/%2e%2e/server.py", "/nowhere"])
def test_what_is_no_page(path: str) -> None:
    async def scenario(dashboard: Dashboard) -> None:
        assert (await dashboard.http.get(path)).status_code == 404

    play(scenario)


def test_a_name_that_windows_does_not_take(monkeypatch) -> None:
    def refuse(_self: StaticFiles, path: str) -> tuple:
        raise OSError(errno.EINVAL, "The filename syntax is incorrect", path)

    monkeypatch.setattr(StaticFiles, "lookup_path", refuse)

    async def scenario(dashboard: Dashboard) -> None:
        assert (await dashboard.http.get("/a:b")).status_code == 404

    play(scenario)


def test_the_page_itself() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        answer = await dashboard.http.get("/")
        assert answer.status_code == 200 and "text/html" in answer.headers["content-type"]

    play(scenario)


def test_a_page_that_is_gone_is_forgotten() -> None:
    class Gone:
        async def accept(self) -> None:
            pass

        async def send_text(self, _text: str) -> None:
            raise RuntimeError("gone")

    async def main() -> None:
        manager = server.ConnectionManager()
        page = Gone()
        await manager.connect(page)
        await manager.broadcast({"n": 1})
        await asyncio.sleep(0)
        assert not manager._queues
        manager.send(page, {"n": 2})
        manager.disconnect(page)

    run(main())


def test_a_page_that_held_what_can_no_longer_be_held(server_log) -> None:
    async def scenario(dashboard: Dashboard) -> None:
        page = await dashboard.page()
        page.send(contract.MSG_HOLD_HEAD, pan=0.4, tilt=None)
        page.send(contract.MSG_SET_PROFILE, profile="report")
        await page.got()
        page.leave()
        await page.served
        assert (await (await dashboard.page()).got()) == []

    play(scenario, "m5stack")
    assert "Traceback" not in server_log.text


def test_an_unknown_command_is_named() -> None:
    async def scenario(dashboard: Dashboard) -> None:
        page = await dashboard.page()
        page.send("fly")
        assert await page.error() == "unknown message type: 'fly'"

    play(scenario)


def test_the_given_function_answers_what_is_said() -> None:
    async def chat(messages: list[dict]) -> str:
        return messages[-1]["content"] + "!"

    async def scenario(dashboard: Dashboard) -> None:
        page = await dashboard.page()
        page.send(contract.MSG_USER_UTTERANCE, text="やあ")
        await asyncio.sleep(1)
        assert dashboard.sim.last_speech == "やあ!"

    play(scenario, chat=lambda _sim: chat)
