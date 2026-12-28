"""What the start scripts make of their options, in this process and without their servers.
Expected: the README and the help of the scripts."""

from __future__ import annotations

import importlib.util
import io
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from PIL import Image

from stackchan_sim import console, params, sim
from stackchan_sim.web import contract, listening, m5stack_relay
from stackchan_sim.web.m5stack_radio import BleApp, EspNowApp
from stackchan_sim.web.m5stack_wifi import WifiNetwork

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


@pytest.fixture
def start(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Runs the ``main`` of a script with these options."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [*sys.path])

    def run(name: str, *options: str, **replaced) -> ModuleType:
        spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        for key, value in replaced.items():
            monkeypatch.setattr(script, key, value)
        monkeypatch.setattr(sys, "argv", [name, *options])
        script.main()
        return script

    return run


# -- the output ------------------------------------------------------------------------ #
@pytest.mark.parametrize("encoding, expected", [
    ("cp1252", "utf-8"), ("ascii", "utf-8"), ("cp932", "cp932"), ("euc-jp", "euc-jp"),
    ("utf-8-sig", "utf-8-sig"), ("utf-16", "utf-16"),
])
def test_the_output_can_hold_japanese(monkeypatch, encoding: str, expected: str) -> None:
    streams = [io.TextIOWrapper(io.BytesIO(), encoding=encoding) for _ in range(2)]
    monkeypatch.setattr(sys, "stdout", streams[0])
    monkeypatch.setattr(sys, "stderr", streams[1])
    console.print_safely()
    assert [stream.encoding for stream in streams] == [expected] * 2
    print("首", flush=True)
    assert "首" in streams[0].buffer.getvalue().decode(expected)


def test_without_an_output_there_is_nothing_to_do(monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdout", None)  # as in a program without a window
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    console.print_safely()


# -- the dashboard ------------------------------------------------------------------------ #
class Dashboard:
    """What run_web_dashboard.py would have served."""

    def __init__(self, start, monkeypatch, *options: str) -> None:
        self.opened: list[str] = []
        monkeypatch.setattr(listening, "run", self._run)

        def create_app(sim, manager, remote, *, agent, radio) -> str:
            self.sim, self.remote, self.agent, self.radio = sim, remote, agent, radio
            return "app"

        timer = lambda delay, work: SimpleNamespace(start=work)  # noqa: E731
        start(
            "run_web_dashboard", "--port", "0", *options, create_app=create_app,
            threading=SimpleNamespace(Timer=timer),
            webbrowser=SimpleNamespace(open=self.opened.append),
        )

    def _run(self, app: str, sock, **_options) -> None:
        assert app == "app"
        self.port = sock.getsockname()[1]
        sock.close()


@pytest.fixture
def dashboard(start, monkeypatch):
    return lambda *options: Dashboard(start, monkeypatch, "--no-memory", *options)


def test_the_dashboard_without_options(dashboard, capsys) -> None:
    it = dashboard()
    assert it.sim.profile == "report"
    assert (it.remote, it.agent, it.radio) == (None, None, None)
    url = f"http://127.0.0.1:{it.port}"
    assert it.opened == [url]
    output = capsys.readouterr().out
    assert f"{url}\n" in output and f"{url}/mcp\n" in output
    assert "注意" not in output and "電波" not in output
    assert dashboard("--no-browser").opened == []


@pytest.mark.parametrize("options, profile", [
    (["--profile", "cad"], "cad"),
    (["--server-url", "http://x"], "m5stack"),
    (["--server-url", "WS://x"], "m5stack"),
    (["--chat-url", "wss://x"], "m5stack"),
    (["--chat-config-url", "https://x"], "m5stack"),
    (["--app", "dance"], "m5stack"),
    (["--server-url", "http://x", "--profile", "report"], "report"),
])
def test_the_configuration_of_the_robot(dashboard, options, profile: str) -> None:
    it = dashboard(*options)
    assert it.sim.profile == profile
    given = {name for name in ("remote", "agent", "radio") if getattr(it, name) is not None}
    expected = {"--server-url": "remote", "--app": "radio", "--profile": None}
    assert given == {expected.get(options[0], "agent")} - {None}


def test_the_radio_apps(dashboard, capsys) -> None:
    it = dashboard("--app", "espnow", "--espnow-role", "sender", "--espnow-id", "0",
                   "--espnow-channel", "13")
    assert isinstance(it.radio, EspNowApp)
    assert (it.radio._id, it.radio._channel, it.radio._is_receiver) == (0, 13, False)
    assert f"ws://127.0.0.1:{it.port}{contract.ESPNOW_PATH}\n" in capsys.readouterr().out
    it = dashboard("--app", "dance")
    assert isinstance(it.radio, BleApp)
    assert f"ws://127.0.0.1:{it.port}{contract.BLE_PATH}\n" in capsys.readouterr().out


@pytest.mark.parametrize("options, networks", [
    ([], [WifiNetwork("stackchan-test", "password")]),
    (["--wifi", "a"], [WifiNetwork("a", "")]),
    (["--wifi", "a", "p", "255", "--wifi", "b", "", "5ghz"],
     [WifiNetwork("a", "p", 255), WifiNetwork("b", "", "5ghz")]),
    (["--wifi", "a", "p", "1"], [WifiNetwork("a", "p", 1)]),
])
def test_the_networks_around(start, monkeypatch, options, networks) -> None:
    given = {}
    monkeypatch.setattr(listening, "run", lambda _app, sock, **_: sock.close())
    make = lambda _sim, name, **more: given.update(more, name=name)  # noqa: E731
    start("run_web_dashboard", "--no-memory", "--no-browser", "--port", "0", "--app", "setup",
          *options, m5stack_apps=SimpleNamespace(create_app=make))
    assert given["name"] == "setup" and given["networks"] == networks


@pytest.mark.parametrize("options", [
    ["--wifi", "a", "p", "0"],
    ["--wifi", "a", "p", "256"],
    ["--wifi", "a", "p", "-1"],
    ["--wifi", "a", "p", "slow"],
    ["--app", "espnow", "--espnow-id", "0"],
    ["--app", "espnow", "--espnow-id", "255"],
    ["--app", "espnow", "--espnow-channel", "0"],
    ["--app", "espnow", "--espnow-channel", "14"],
    ["--app", "radio"],
    ["--app", "dance", "--server-url", "http://x"],
    ["--chat-url", "ws://x", "--chat-config-url", "http://x"],
    ["--chat-config-url", "ws://x"],
    ["--server-url", ""],
    ["--profile", "big"],
    ["--port", "http"],
    ["--camera", "missing.png"],
])
def test_wrong_options_of_the_dashboard(dashboard, options, capsys) -> None:
    with pytest.raises(SystemExit) as end:
        dashboard(*options)
    assert end.value.code == 2
    assert options[-2] in capsys.readouterr().err


def test_a_picture_for_the_camera(dashboard, tmp_path) -> None:
    file = tmp_path / "a.png"
    Image.new("RGB", (320, 240), "red").save(file)
    it = dashboard("--profile", "m5stack", "--camera", str(file))
    with Image.open(io.BytesIO(it.sim.camera.take(0, 0, 0, 80))) as picture:
        assert picture.getpixel((9, 9))[0] > 240


def test_the_settings_are_kept_in_the_file(start, monkeypatch, tmp_path) -> None:
    file = tmp_path / "memory.json"
    options = "--no-browser", "--memory-file", str(file)
    Dashboard(start, monkeypatch, *options, "--profile", "m5stack").sim.set_output_volume(33)
    assert file.is_file()
    again = Dashboard(start, monkeypatch, *options, "--profile", "m5stack")
    assert again.sim.output_volume == 33
    fresh = Dashboard(start, monkeypatch, *options, "--profile", "m5stack", "--no-memory")
    assert fresh.sim.output_volume != 33


# -- the emulator --------------------------------------------------------------------------- #
class FakeEmulator:
    made: list[dict] = []
    dashboard_url, api_url = "http://d", "http://a"

    def __init__(self, **options) -> None:
        self.options, self.did = options, []
        self.made.append(self)

    def start(self) -> None:
        self.did.append("start")

    def wait(self) -> None:
        self.did.append("wait")
        raise KeyboardInterrupt

    def stop(self) -> None:
        self.did.append("stop")


@pytest.fixture
def emulate(start, monkeypatch):
    for name in ("STACKCHAN_LLM_BASE_URL", "STACKCHAN_LLM_API_KEY", "STACKCHAN_LIVE_URL"):
        monkeypatch.delenv(name, raising=False)

    def run(*options: str, emulator: type = FakeEmulator) -> FakeEmulator:
        start("run_device_emulator", "--no-browser", *options, Emulator=emulator)
        return FakeEmulator.made[-1]

    return run


def test_the_emulator_without_options(emulate, capsys) -> None:
    it = emulate()
    memory_file = it.options.pop("memory_file")
    assert memory_file == SCRIPTS.parent / "artifacts" / "device_memory.json"
    assert it.options == {
        "firmware": "ai-stackchan2", "profile": params.DEFAULT_PROFILE, "idle_motion": True,
        "speed": 1, "host": "127.0.0.1", "port": 80, "dashboard_port": 8000,
        "chat_backend": None, "live_url": None, "camera_file": None, "like_device": False,
    }
    assert it.did == ["start", "wait", "stop"]
    output = capsys.readouterr().out
    assert "http://d" in output and "http://a/face?expression=1" in output


def test_the_options_of_the_emulator(emulate, monkeypatch, capsys) -> None:
    monkeypatch.setenv("STACKCHAN_LIVE_URL", "ws://live")
    options = emulate(
        "--firmware", "ai-stackchan-ex-realtime", "--no-idle-motion", "--like-device",
        "--profile", "m5stack", "--speed", "100", "--no-memory", "--host", "0.0.0.0",
        "--port", "8080", "--dashboard-port", "0",
    ).options
    assert options["firmware"] == "ai-stackchan-ex-realtime"
    assert (options["idle_motion"], options["like_device"]) == (False, True)
    assert (options["profile"], options["speed"]) == ("m5stack", 100)
    assert (options["host"], options["port"], options["dashboard_port"]) == ("0.0.0.0", 8080, 0)
    assert (options["live_url"], options["memory_file"]) == ("ws://live", None)
    assert "Connecting" not in capsys.readouterr().out
    monkeypatch.delenv("STACKCHAN_LIVE_URL")
    emulate("--firmware", "ai-stackchan-ex-realtime")
    assert "STACKCHAN_LIVE_URL" in capsys.readouterr().out


@pytest.mark.parametrize("options", [
    ["--speed", "0"], ["--speed", "101"], ["--speed", "1.5"], ["--firmware", "ai"],
    ["--profile", ""], ["--camera", "missing.png"],
])
def test_wrong_options_of_the_emulator(emulate, options) -> None:
    with pytest.raises(SystemExit) as end:
        emulate(*options)
    assert end.value.code == 2


def test_an_emulator_that_fails(emulate) -> None:
    class Taken(FakeEmulator):
        def start(self) -> None:
            raise OSError("taken")

    class Broken(FakeEmulator):
        def wait(self) -> None:
            pass

    with pytest.raises(SystemExit, match="ポートを開けませんでした.*taken"):
        emulate(emulator=Taken)
    with pytest.raises(SystemExit, match="異常終了"):
        emulate(emulator=Broken)
    assert FakeEmulator.made[-1].did == ["start", "stop"]


# -- the relay --------------------------------------------------------------------------------- #
def test_the_relay(start, monkeypatch, capsys) -> None:
    ran = []
    monkeypatch.setattr(m5stack_relay, "PORT", 0)
    monkeypatch.setattr(listening, "run", lambda _app, sock, **more: ran.append((sock, more)))
    start("run_remote_relay", "--host", "0.0.0.0")
    ((sock, options),) = ran
    with sock:
        port = sock.getsockname()[1]
        assert sock.getsockname()[0] == "0.0.0.0"
    assert options["ws_ping_interval"] is None
    base = f"ws://127.0.0.1:{port}{m5stack_relay.PATH}"
    output = capsys.readouterr().out
    assert f"{base}?deviceType=StackChan\n" in output
    assert f"{base}?deviceType=App&deviceId=" in output


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such signal for one program")
def test_ctrl_c_ends_the_relay_quietly() -> None:
    process = subprocess.Popen(
        [sys.executable, "-u", SCRIPTS / "run_remote_relay.py", "--port", "0"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
    )
    try:
        for line in process.stderr:
            if "startup complete" in line:
                break
        process.send_signal(signal.SIGINT)
        _output, errors = process.communicate(timeout=30)
    finally:
        process.kill()
    assert process.returncode == 0 and "Traceback" not in errors


def test_the_result_of_work_on_a_precise_clock() -> None:
    async def work() -> float:
        import asyncio

        return asyncio.get_running_loop().time() - time.perf_counter()

    difference = listening.run_precisely(work())
    if sys.platform == "win32":
        assert abs(difference) < 1


# -- the demos ------------------------------------------------------------------------------------ #
def test_the_step_response(start, tmp_path, capsys) -> None:
    start("run_pd_demo", "--no-show")
    with Image.open(tmp_path / "artifacts" / "pd_step_response.png") as picture:
        assert min(picture.size) > 500
    output = capsys.readouterr().out
    gentle, hard = [line for line in output.splitlines() if "ピーク" in line]
    stall = params.SERVOS["SCS0009"].stall_torque_Nm * 1000
    assert f"{stall:6.1f} mN*m" in hard
    overshoot = [float(line.split()[-2]) for line in (gentle, hard)]
    assert overshoot[0] < 1 and overshoot[1] > 5


def test_the_gaze_demo(start, capsys) -> None:
    start("run_gaze_demo", "--headless", "--duration", "3")
    output = capsys.readouterr().out
    mean = float(output.split("平均 ")[1].split(" deg")[0])
    assert 0 < mean < 5


@pytest.mark.parametrize("servo", params.SERVOS)
def test_demos_know_every_servo(start, capsys, servo: str) -> None:
    start("run_gaze_demo", "--headless", "--duration", "0.01", "--servo", servo)
    assert params.SERVOS[servo].name in capsys.readouterr().out


@pytest.mark.parametrize("duration", ["0", "-1", "nan", "inf", "0.0099", "long"])
def test_a_run_needs_some_time(start, capsys, duration: str) -> None:
    with pytest.raises(SystemExit) as end:
        start("run_gaze_demo", "--headless", "--duration", duration)
    assert end.value.code == 2
    assert "--duration" in capsys.readouterr().err


def test_the_viewers(start, monkeypatch, capsys) -> None:
    shown = []
    monkeypatch.setattr(sim, "launch_viewer", lambda *args: shown.append(args))
    start("run_gui_manual", "--profile", "m5stack", "--servo", "SG90")
    output = capsys.readouterr().out
    assert "187.2g" in output and params.SERVOS["SG90"].name in output
    ((robot,),) = shown
    assert (robot.profile, robot.servo_spec) == ("m5stack", params.SERVOS["SG90"])
    start("run_gaze_demo")
    robot, control = shown[1]
    control(robot, 0.0)
    assert robot.data.ctrl.any()
