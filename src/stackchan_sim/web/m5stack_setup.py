"""The Wi-Fi setup of the official M5Stack StackChan, done by a phone over Bluetooth.

Written for this project from the behaviour of ``m5stack/StackChan`` (0ba4c6b,
``WifiConfigServer`` in ``firmware/main/hal/hal_ble.cpp`` and
``firmware/main/apps/app_setup/workers/connectivity.cpp``).

Not simulated: the page with the links to the phone app, which comes first, and the
other pages of the setup app. The Wi-Fi password is neither stored nor logged.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Iterable
from typing import Any

from ..m5stack_avatar import Avatar
from . import arduino_json, contract
from .m5stack_control import ints, read_json
from .m5stack_pictures import MAC
from .m5stack_radio import CONFIG, SETUP_SERVICE, BleApp
from .m5stack_wifi import Failure, WifiNetwork, WifiStation
from .simloop import SimLoop

_TICK_S = 0.05  # one command is carried out in each
_HEART_S = 3.0
_LOWEST_5GHZ = 4900  # MHz
_COUNTDOWN = 3
_COUNT_S = 1.0
# What the published code answers to a handshake; M5Stack's own build may differ.
_HANDSHAKE_TOKEN = "hi-stack-chan"

# Types of a notification.
_CONNECTING = (0, "wifiConnecting")
_CONNECTED = (1, "wifiConnected")
_FAILED = (2, "wifiConnectFailed")
_DISCONNECTED = (3, "wifiDisconnected")
_HANDSHAKE = (4, _HANDSHAKE_TOKEN)

_BUSY = Failure(
    "busy",
    "The device is already connecting to Wi-Fi. Wait for the current attempt to finish.",
)
_INVALID = Failure(
    "invalid_configuration",
    "Wi-Fi configuration must contain an SSID and a password string (empty for an open "
    "network).",
)


class _Screen:
    """What the setup app shows: the robot's id, then a face that tells how it goes."""

    def __init__(self, sim: SimLoop, changed: Callable[[], None]):
        self._sim = sim
        self._changed = changed
        self._timers: list[tuple[float, Callable[[], None]]] = []
        self._silent_at: float | None = None  # None while the mouth is still
        self._next_count: float | None = None  # None until it is done
        self._count = _COUNTDOWN

    @property
    def _is_waiting(self) -> bool:
        return self._sim.setup_id is not None

    def _show(self, setup_id: str | None) -> None:
        self._sim.setup_id = setup_id
        self._sim.face_alive = setup_id is None and self._next_count is None
        self._changed()

    def _clear(self) -> None:
        """Forget what goes on; the face stays as it is, even in the middle of a move."""
        self._timers.clear()
        self._silent_at = None
        self._sim.avatar.freeze()
        self._sim.speech_text = ""

    def wait(self) -> None:
        self._clear()
        self._next_count, self._count = None, _COUNTDOWN
        self._show(MAC.replace(":", ""))
        self._sim.avatar.show_affection(_HEART_S, blush=False)

    def app_connected(self, now: float) -> None:
        if self._is_waiting:
            self._show(None)
            self._sim.speech_text = "Ready to Configure ~"
            self._feel("happy", 4.0, now)
            self._talk(2.0, now)

    def app_disconnected(self, _now: float) -> None:
        if self._next_count is None:
            self.wait()

    def try_wifi(self, now: float) -> None:
        if self._is_talking_to_app:
            self._sim.speech_text = "Verifying..."
            self._talk(2.0, now)

    def failed(self, now: float) -> None:
        if self._is_talking_to_app:
            self._feel("sad", 4.0, now)
            self._sim.speech_text = "Connect Failed. Try again?"
            self._timers.append((now + 6.0, self._hush))
            self._talk(3.0, now)

    def connected(self, now: float) -> None:
        if self._is_talking_to_app:
            self._clear()
            self._next_count = now
            self._show(None)
            self._sim.set_expression(contract.EXPRESSION_BY_INDEX.index("happy"))
            self._talk(1.5, now)

    @property
    def _is_talking_to_app(self) -> bool:
        return not self._is_waiting and self._next_count is None

    def _hush(self) -> None:
        self._sim.speech_text = ""

    def _talk(self, seconds: float, now: float) -> None:
        self._silent_at = max(self._silent_at or 0.0, now + seconds)
        self._sim.avatar.talkers = 1

    def _feel(self, expression: str, seconds: float, now: float) -> None:
        """Show the expression for a while, then the one before it."""
        before = self._sim.expression
        self._sim.set_expression(contract.EXPRESSION_BY_INDEX.index(expression))
        self._timers.append((now + seconds, lambda: self._sim.set_expression(before)))

    def update(self, now: float) -> bool:
        """Go on with what is shown; returns whether the robot restarts now."""
        due = [timer for timer in self._timers if now >= timer[0]]
        for timer in due:
            self._timers.remove(timer)
            timer[1]()
        if self._silent_at is not None and now >= self._silent_at:
            self._silent_at = None
            self._sim.avatar.talkers = 0
        if self._next_count is None or now < self._next_count:
            return False
        if self._count < 0:
            return True
        self._sim.speech_text = f"Done!  Reboot in {self._count}s."
        self._count -= 1
        self._next_count = now + _COUNT_S
        return False

    def close(self) -> None:
        """The robot restarts, with a new face."""
        self._clear()
        self._sim.avatar = Avatar()
        self._sim.setup_id = None
        self._sim.set_expression(contract.EXPRESSION_NEUTRAL)


class SetupApp(BleApp):
    """SETUP: gets the Wi-Fi settings from a phone, tries them and restarts the robot."""

    service = SETUP_SERVICE

    def __init__(self, sim: SimLoop, networks: Iterable[tuple] = ()):
        """``networks`` holds the ``WifiNetwork`` around the robot, or their values."""
        super().__init__(sim)
        self._station = WifiStation([WifiNetwork(*network) for network in networks])
        self._screen = _Screen(sim, self._mode_changed)
        self._commands: deque[bytes] = deque()
        self._connecting = False
        self._failure: tuple[str, Failure] | None = None  # of the last attempt
        self._was_connected = False
        self._now = 0.0  # simulated time that a reset does not turn back

    async def _work(self) -> None:
        self._sim.on_reset.append(self._show_again)
        self._screen.wait()
        last_t = self._sim.t
        next_tick = self._now
        try:
            while not self._screen.update(self._now):
                await asyncio.sleep(0.005)
                t = self._sim.t
                self._now += max(t - last_t, 0.0)
                last_t = t
                while self._now >= next_tick:
                    next_tick += _TICK_S
                    await self._tick()
            self._screen.close()
            await self._switch_off()
        finally:
            self._sim.on_reset.remove(self._show_again)
            self._screen.close()
            self._mode_changed()

    def _show_again(self) -> None:
        """The simulation was started again, with a new face."""
        self._screen.wait()
        self._was_connected = False

    def _obey(self, name: str, message: bytes) -> None:
        if name == CONFIG and message:
            self._commands.append(message)

    async def _tick(self) -> None:
        result = self._station.poll(self._now)
        event = None  # the screen sees the last one of a tick only
        if result is True:
            self._connecting = False
            self._failure = None
            self._sim.wifi_ssid = self._station.ssid
            await self._notify_state(*_CONNECTED)
            event = self._screen.connected
        elif result is not None:
            self._connecting = False
            self._failure = (self._station.ssid, result)
            await self._notify_failure(*self._failure)
            event = self._screen.failed
        if self.is_connected != self._was_connected:
            self._was_connected = self.is_connected
            if self.is_connected:
                # A real phone is not so fast that it sends a command in this tick too.
                self._screen.app_connected(self._now)
            else:
                event = self._screen.app_disconnected
        if self._commands:
            if await self._carry_out(self._commands.popleft()):
                event = self._screen.try_wifi
        if event is not None:
            event(self._now)

    async def _carry_out(self, message: bytes) -> bool:
        """Carry out a command; returns whether it starts to connect."""
        try:
            command = read_json(message)
        except (ValueError, RecursionError):
            return False
        name = command.get("cmd") if isinstance(command, dict) else None
        if name == "setWifi":
            return await self._set_wifi(command.get("data"))
        if name == "getWifiStatus":
            if self._station.connected:
                await self._notify_state(*_CONNECTED)
            elif self._connecting:
                await self._notify_state(*_CONNECTING)
            elif self._failure is not None:
                await self._notify_failure(*self._failure)
            else:
                await self._notify_state(*_DISCONNECTED)
        elif name == "handshake":
            await self._notify_state(*_HANDSHAKE)
        return False

    async def _set_wifi(self, data: Any) -> bool:
        if self._connecting:
            await self._notify_failure("", _BUSY)
            return False
        data = data if isinstance(data, dict) else {}
        ssid, password = data.get("ssid"), data.get("password")
        if not isinstance(ssid, str) or not isinstance(password, str):
            await self._notify_failure("", _INVALID)
            return False
        frequency = ints(data, "frequency").get("frequency", 0)
        self._connecting = True
        self._failure = None
        self._sim.wifi_ssid = ""
        await self._notify_state(*_CONNECTING)
        self._station.connect(
            ssid, password, reported_5ghz=frequency >= _LOWEST_5GHZ, now=self._now
        )
        return True

    async def _notify_failure(self, ssid: str, failure: Failure) -> None:
        await self._notify_state(
            *_FAILED,
            errorCode=failure.code,
            errorMessage=failure.message,
            reason=failure.reason,
            sdkError=failure.sdk_error,
            ssid=ssid,
        )

    async def _notify_state(self, number: int, state: str, **more: Any) -> None:
        data = {"type": number, "state": state, **more}
        text = arduino_json.dumps({"cmd": "notifyState", "data": data})
        await self._notify(CONFIG, text.encode())
