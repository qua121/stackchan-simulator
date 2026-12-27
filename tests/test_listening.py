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
