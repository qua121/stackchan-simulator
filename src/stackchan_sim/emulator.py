"""The simulated Stack-chan as a device on this computer, for apps and their tests.

    with Emulator() as stackchan:
        requests.get(f"{stackchan.api_url}/face?expression=1")
        assert stackchan.status().expression == "happy"

It runs in the background of the calling program and needs no screen; the dashboard is
served too. In pytest, use the ``stackchan`` fixture (see :mod:`.pytest_plugin`).
"""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TypeVar

import uvicorn

from . import params
from .web import contract, m5stack_apps, m5stack_mcp
from .web.ai import ChatBackend
from .web.ai_stackchan_ex import ExScreen, LiveRobot, LiveScreen, Robot, create_ex_app
from .web.ai_stackchan_screen import Screen
from .web.compat import create_compat_app
from .web.esp32_http import DeviceHttpProtocol
from .web.contract import FIRMWARES, Status
from .web.device_memory import DeviceMemory
from .web.server import ConnectionManager, create_app
from .web.simloop import SimLoop

_START_TIMEOUT_S = 30.0
_POLL_S = 0.01

_T = TypeVar("_T")


async def _echo(messages: list[dict[str, str]]) -> str:
    return messages[-1]["content"]


class Emulator:
    """A simulated robot serving its firmware's API, the MCP tools and the dashboard.

    A port of 0 takes a free one. ``speed`` is how many times faster than real time
    to simulate at most, so that speech and motion take less long. ``chat_backend``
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
    as in ``web.m5stack_wifi.WifiNetwork``.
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
        chat_backend: ChatBackend | None = None,
        memory_file: Path | None = None,
        live_url: str | None = None,
        product_app: str | None = None,
        espnow_role: str = contract.ESPNOW_RECEIVER,
        espnow_channel: int = 1,
        espnow_id: int = 1,
        wifi_networks: Iterable[tuple] = (),
    ) -> None:
        if firmware not in FIRMWARES:
            raise ValueError(f"unknown firmware: {firmware!r}")
        manager = ConnectionManager()
        self._sim = SimLoop(
            manager.broadcast,
            profile=profile,
            speed=speed,
            memory=DeviceMemory(memory_file),
            firmware=firmware,
        )
        if idle_motion:
            self._sim.set_mode(contract.MODE_IDLE)
        self._host = host
        self._ports = (dashboard_port, port)
        # The dashboard app runs the simulation, which the other app shares.
        chat = chat_backend or _echo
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
                sockets.append(_listen(self._host, port))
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
            target=lambda: asyncio.run(self._serve(sockets)),
            name="stackchan-emulator",
            daemon=True,
        )
        self._thread.start()
        deadline = time.monotonic() + _START_TIMEOUT_S
        while not all(server.started for server in self._servers):
            if not self._thread.is_alive() or time.monotonic() > deadline:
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
        # Listening on every address is not an address to connect to.
        host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(self._host, self._host)
        host = f"[{host}]" if ":" in host else host
        return f"http://{host}:{port}"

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

    def wait_until(
        self, condition: Callable[[Status], object], timeout: float = 10.0
    ) -> Status:
        """Wait until ``condition(status)`` holds, and return that status.

        Raises ``TimeoutError`` after ``timeout`` real seconds.
        """
        deadline = time.monotonic() + timeout
        while not condition(status := self.status()):
            if time.monotonic() > deadline:
                raise TimeoutError(
                    f"{timeout:g} 秒待っても条件を満たしませんでした。現在の状態: {status}"
                )
            time.sleep(_POLL_S)
        return status

    def traffic(self) -> list[dict]:
        """The messages exchanged so far, oldest first (see ``web/contract.py``)."""
        return self._read(lambda: self._sim.traffic.entries)


def _listen(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    return socket.create_server((host, port), family=family)
