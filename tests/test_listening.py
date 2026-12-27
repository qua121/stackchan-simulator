"""The start scripts: a taken port, and the address they show."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from stackchan_sim.web import listening

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


@pytest.mark.parametrize("script", ["run_web_dashboard.py", "run_remote_relay.py"])
def test_taken_port_is_reported_in_japanese(script):
    with listening.listen("127.0.0.1", 0) as taken:
        port = str(taken.getsockname()[1])
        result = subprocess.run(
            [sys.executable, SCRIPTS / script, "--port", port],
            capture_output=True, encoding="utf-8", timeout=60,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
    assert result.returncode == 1
    assert "ポートを開けませんでした" in result.stderr
    assert "接続先" not in result.stdout and "ダッシュボード" not in result.stdout


@pytest.mark.parametrize(
    ("host", "shown"),
    [
        ("127.0.0.1", "127.0.0.1:80"),
        ("0.0.0.0", "127.0.0.1:80"),
        ("::", "[::1]:80"),
        ("robot.local", "robot.local:80"),
    ],
)
def test_address_can_be_connected_to(host, shown):
    assert listening.address(host, 80) == shown


@pytest.mark.parametrize("port", [-1, 99999])
def test_an_impossible_port_is_an_error_of_the_system(port):
    with pytest.raises(OSError):
        listening.listen("127.0.0.1", port)


def test_the_port_that_was_found_is_shown():
    process = subprocess.Popen(
        [sys.executable, "-u", SCRIPTS / "run_remote_relay.py", "--port", "0"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    try:
        shown = process.stdout.readline()
        assert "ws://127.0.0.1:" in shown and "ws://127.0.0.1:0/" not in shown
    finally:
        process.kill()
        process.communicate()


def test_a_server_that_cannot_start_is_a_failure():
    async def broken(_scope, _receive, _send):
        raise RuntimeError

    with listening.listen("127.0.0.1", 0) as sock, pytest.raises(SystemExit) as end:
        listening.run(broken, sock, lifespan="on")
    assert end.value.code
