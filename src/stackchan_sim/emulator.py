"""The simulated Stack-chan as a device on this computer, for apps and their tests.

    with Emulator() as stackchan:
        requests.get(f"{stackchan.api_url}/face?expression=1")
        assert stackchan.status().expression == "happy"

It runs in the background of the calling program and needs no screen; the dashboard is
served too. In pytest, use the ``stackchan`` fixture (see :mod:`.pytest_plugin`).
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import socket
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from typing import TypeVar

import uvicorn

from . import params
from .web import contract, m5stack_apps, m5stack_mcp
from .web.ai import ChatBackend
from .web.ai.llm_openai import OpenAICompatChat
from .web.ai_stackchan_ex import ExScreen, LiveRobot, LiveScreen, Robot, create_ex_app
from .web.ai_stackchan_screen import Screen
from .web.compat import create_compat_app
from .web.esp32_http import DeviceHttpProtocol
from .web.contract import FIRMWARES, Status
from .web.conversation import NotText
from .web.device_memory import DeviceMemory
from .web.listening import address, listen, run_precisely
from .web.m5stack_camera import Camera
from .web.server import ConnectionManager, create_app
from .web.simloop import SimLoop

_START_TIMEOUT_S = 30.0
_POLL_S = 0.01

_T = TypeVar("_T")


async def _echo(messages: list[dict[str, str]]) -> str:
    return messages[-1]["content"]


async def _in_thread(function: Callable, *args: object) -> object:
    """What ``function`` returns. Unlike ``asyncio.to_thread`` it does not keep the program
    from ending, and a ``StopIteration`` arrives, as the cause of a ``RuntimeError``."""
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def finish(result: object, error: BaseException | None) -> None:
        if future.done():  # nobody waits any more
            return
        if error is None:
            future.set_result(result)
        else:
            future.set_exception(error)

    def work() -> None:
        result, error = None, None
        try:
            result = function(*args)
        except StopIteration as exc:
            error = RuntimeError("StopIteration")  # a future cannot hold the original
            error.__cause__ = exc
        except BaseException as exc:
            error = exc
        with contextlib.suppress(RuntimeError):  # the emulator has stopped
            loop.call_soon_threadsafe(finish, result, error)

    threading.Thread(target=work, name="stackchan-chat", daemon=True).start()
    return await future


def _backend(chat: Callable | None) -> ChatBackend:
    """``chat`` as an async function; an ordinary one must not hold up the simulation."""
    if chat is None:
        return _echo
    if not callable(chat):
        raise TypeError(f"chat_backend には関数を渡してください: {chat!r}")
    is_async = inspect.iscoroutinefunction(chat) or inspect.iscoroutinefunction(
        type(chat).__call__
    )
    if isinstance(chat, OpenAICompatChat):
        return chat

    async def call(messages: list[dict[str, str]]) -> str | None:
        answer = chat(messages) if is_async else await _in_thread(chat, messages)
        if inspect.isawaitable(answer):
            answer = await answer
        if not isinstance(answer, (str, type(None))):
            raise NotText(type(answer).__name__)
        return answer

    return call


def _check_choice(name: str, value: str, choices: Iterable[str]) -> None:
    if value not in choices:
        raise ValueError(f"{name} は {'、'.join(choices)} のどれかです: {value!r}")


class _Changes:
    """Collects, in the simulation's thread, each status that is new but for the motion."""

    def __init__(self, sim: SimLoop) -> None:
        self._sim = sim
        self._last: Status | None = None
        self._statuses: list[Status] = []

    def __call__(self) -> None:
        status = self._sim.status()
        still = replace(status, t=0.0, pan_deg=0.0, tilt_deg=0.0)
        if still != self._last:
            self._last = still
            self._statuses.append(status)

    def take(self) -> list[Status]:
        """Those since the last call, in order, and the present one."""
        statuses, self._statuses = self._statuses, []
        return [*statuses, self._sim.status()]


class Emulator:
    """A simulated robot serving its firmware's API, the MCP tools and the dashboard.

    A port of 0 takes a free one. ``speed`` is how many times faster than real time
    to simulate at most, so that speech and motion take less long. ``chat_backend``,
    a function, async or not, that gets the ``messages`` and returns the answer,
    answers ``/chat`` and the dashboard's microphone; without it, and whatever the
    environment variables say, the input is echoed, so that tests are repeatable and
    call no outside service. ``memory_file`` keeps the volume, voice, role and name of
    the robot for the next start; without it every start is that of a new robot.
    ``firmware`` is one of ``contract.FIRMWARES``: whose HTTP API it
    serves, AI_StackChan2 or its successor AI_StackChan_Ex. The build of the latter that
    talks in real time connects to ``live_url``, a server of the Live API such as
    ``ws://localhost:9000``; without it, it never gets connected. ``product_app`` is one
    of ``contract.PRODUCT_APPS``: the app of the official product (``profile="m5stack"``)
    that is open, whose radio is a WebSocket of the dashboard's server. The
    ``espnow_...`` options are what its ESPNOW.REMOTE app asks for on its screen;
    ``wifi_networks`` are those that its setup app finds, each ``(ssid, password, fault)``
    as in ``web.m5stack_wifi.WifiNetwork``. The product's camera sees the picture in
    ``camera_file``, which may change meanwhile, or else a test picture.
    With ``like_device`` it also has the traits of an AI_StackChan2 that are a nuisance in
    development: it answers nothing until ``/role_set`` was called once, shows no bubble
    with what it says, calls the LLM server with the key of ``/apikey_set`` and records
    exactly 3.75 s of speech. AI_StackChan_Ex has only the last of them.
    """

    def __init__(
        self,
        *,
        profile: str = params.DEFAULT_PROFILE,
        firmware: str = FIRMWARES[0],
        idle_motion: bool = False,
        speed: int = 1,
        host: str = "127.0.0.1",
        port: int = 0,
        dashboard_port: int = 0,
        chat_backend: ChatBackend | Callable[[list[dict[str, str]]], str | None] | None = None,
        memory_file: Path | None = None,
        live_url: str | None = None,
        product_app: str | None = None,
        espnow_role: str = contract.ESPNOW_RECEIVER,
        espnow_channel: int = 1,
        espnow_id: int = 1,
        wifi_networks: Iterable[tuple] = (),
        camera_file: Path | str | None = None,
        like_device: bool = False,
    ) -> None:
        _check_choice("firmware", firmware, FIRMWARES)
        _check_choice("profile", profile, params.MASS_PROFILES)
        if product_app is not None:
            _check_choice("product_app", product_app, contract.PRODUCT_APPS)
        manager = ConnectionManager()
        self._sim = SimLoop(
            manager.broadcast,
            profile=profile,
            speed=speed,
            memory=DeviceMemory(memory_file),
            firmware=firmware,
        )
        self._sim.like_device = like_device
        if camera_file is not None:
            self._sim.camera = Camera(Path(camera_file))
        if idle_motion:
            self._sim.set_mode(contract.MODE_IDLE)
        self._host = host
        self._ports = (dashboard_port, port)
        # The dashboard app runs the simulation, which the other app shares.
        chat = _backend(chat_backend)
        self._robot: Robot | None = None
        if firmware == contract.FIRMWARE_EX:
            self._robot = Robot(self._sim, chat)
            screen = ExScreen(self._robot)
            device = create_ex_app(self._robot)
        elif firmware == contract.FIRMWARE_EX_LIVE:
            self._robot = LiveRobot(self._sim, live_url)
            screen = LiveScreen(self._robot)
            device = create_ex_app(self._robot)
        else:
            screen = Screen(self._sim, chat)
            device = create_compat_app(self._sim, chat)
        radio = None
        if product_app is not None:
            radio = m5stack_apps.create_app(
                self._sim,
                product_app,
                role=espnow_role,
                channel=espnow_channel,
                robot_id=espnow_id,
                networks=wifi_networks,
            )
        dashboard = create_app(sim=self._sim, manager=manager, screen=screen, radio=radio)
        self._apps = (dashboard, device)
        self._servers: list[uvicorn.Server] = []
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    # -- life cycle -------------------------------------------------------- #
    def start(self) -> None:
        """Start serving; returns once requests are answered."""
        if self._thread is not None:
            raise RuntimeError("エミュレータは一度だけ起動できます")
        sockets: list[socket.socket] = []
        try:
            for port in self._ports:
                sockets.append(listen(self._host, port))
        except OSError:
            for sock in sockets:
                sock.close()
            raise
        self._ports = tuple(sock.getsockname()[1] for sock in sockets)
        if self._robot is not None:
            self._robot.url = self.api_url
        self._servers = [
            uvicorn.Server(
                uvicorn.Config(
                    app,
                    http=http,
                    log_level="warning",
                    timeout_graceful_shutdown=1,
                    server_header=http == "auto",  # the device sends neither
                    date_header=http == "auto",
                )
            )
            for app, http in zip(self._apps, ("auto", DeviceHttpProtocol))
        ]
        self._thread = threading.Thread(
            target=lambda: run_precisely(self._serve(sockets)),
            name="stackchan-emulator",
            daemon=True,
        )
        self._thread.start()
        deadline = time.perf_counter() + _START_TIMEOUT_S
        while not all(server.started for server in self._servers):
            if not self._thread.is_alive() or time.perf_counter() > deadline:
                self.stop()
                raise RuntimeError("エミュレータを起動できませんでした")
            time.sleep(_POLL_S)

    async def _serve(self, sockets: list[socket.socket]) -> None:
        self._loop = asyncio.get_running_loop()
        await asyncio.gather(
            *(
                server.serve(sockets=[sock])
                for server, sock in zip(self._servers, sockets)
            )
        )

    def wait(self) -> None:
        """Wait until the emulator ends, which it does by itself only after a failure."""
        while self._thread is not None and self._thread.is_alive():
            self._thread.join(1)  # Windows does not deliver Ctrl+C in an endless wait

    def stop(self) -> None:
        """Stop serving. Does nothing if not running."""
        for server in self._servers:
            server.should_exit = True
        if self._thread is not None:
            self._thread.join()

    def __enter__(self) -> Emulator:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    # -- addresses --------------------------------------------------------- #
    def _url(self, port: int) -> str:
        return f"http://{address(self._host, port)}"

    @property
    def api_url(self) -> str:
        """Base URL of the firmware's HTTP API, without a final slash."""
        return self._url(self._ports[1])

    @property
    def dashboard_url(self) -> str:
        return self._url(self._ports[0])

    @property
    def mcp_url(self) -> str:
        """URL of the official product's MCP tools."""
        return self.dashboard_url + m5stack_mcp.PATH

    # -- observation ------------------------------------------------------- #
    def _read(self, read: Callable[[], _T]) -> _T:
        """Call ``read`` in the simulation's thread, between two of its steps."""

        if threading.current_thread() is self._thread:  # called by chat_backend
            return read()

        async def call() -> _T:
            return read()

        if self._loop is None or not self._thread.is_alive():
            raise RuntimeError("エミュレータは動いていません")
        return asyncio.run_coroutine_threadsafe(call(), self._loop).result(10)

    def status(self) -> Status:
        """What the robot is doing now."""
        return self._read(self._sim.status)

    def set_speech_fails(self, fails: bool) -> None:
        """Let the speech service of AI_StackChan2 give no sound from now on, or work again.

        After an answer that it could not speak, ``/chat`` gives "busy" until something
        else was spoken, such as by ``/speech``.
        """
        self._read(lambda: setattr(self._sim, "speech_fails", fails))

    def wait_until(
        self, condition: Callable[[Status], object], timeout: float = 10.0
    ) -> Status:
        """Wait until ``condition(status)`` holds, and return that status.

        It also sees what lasts only a moment, such as a short utterance in fast motion;
        only the head angles are not followed that closely. Raises ``TimeoutError`` after
        ``timeout`` real seconds.
        """
        deadline = time.perf_counter() + timeout
        changes = _Changes(self._sim)
        self._sim.watchers.append(changes)
        try:
            while True:
                seen = self._read(changes.take)
                for status in seen:
                    if condition(status):
                        return status
                if time.perf_counter() > deadline:
                    raise TimeoutError(
                        f"{timeout:g} 秒待っても条件を満たしませんでした。現在の状態: {seen[-1]}"
                    )
                time.sleep(_POLL_S)
        finally:
            self._sim.watchers.remove(changes)

    def traffic(self) -> list[dict]:
        """The messages exchanged so far, oldest first (see ``web/contract.py``)."""
        return self._read(lambda: self._sim.traffic.entries)
