"""Tests for how the scripts that serve the robot report wrong options."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).parents[1] / "scripts"


def _run(script: str, *options: str, **env: str) -> subprocess.CompletedProcess:
    """Start it on a port that is taken, so that it ends by itself."""
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        return subprocess.run(
            [sys.executable, _SCRIPTS / script, "--no-browser", "--no-memory",
             "--port", str(taken.getsockname()[1]), *options],
            capture_output=True, encoding="utf-8", timeout=60,
            env={**os.environ, "PYTHONUTF8": "1", **env},
        )


@pytest.mark.parametrize(
    "options, message",
    [
        (["--app", "setup", "--wifi", "home", "secret", "bad"], "5ghz、no_dhcp、silent か 1〜255"),
        (["--app", "setup", "--wifi", "home", "secret", "5ghz", "x"], "3つまで"),
        (["--server-url", "127.0.0.1:12800"], "--server-url は http://"),
        (["--chat-url", "http://127.0.0.1:1"], "--chat-url は ws:// か wss:// で"),
    ],
)
def test_a_wrong_value_ends_with_the_reason(options, message) -> None:
    result = _run("run_web_dashboard.py", *options)
    assert result.returncode == 2
    assert message in result.stderr


def test_a_wrong_address_is_shown_without_its_password() -> None:
    result = _run("run_web_dashboard.py", "--chat-url", "http://me:my-password@h/x?token=my-token")
    assert result.returncode == 2
    assert "http://h/x?***" in result.stderr
    assert "my-" not in result.stderr


@pytest.mark.parametrize(
    "options, message",
    [
        (["--wifi", "home"], "--wifi は --app setup"),
        (["--app", "dance", "--espnow-id", "3"], "--espnow-id は --app espnow"),
        (["--chat-token", "x"], "--chat-token は --chat-url"),
        (["--app", "espnow", "--espnow-id", "3"], None),
        ([], None),
    ],
)
def test_options_without_effect_are_pointed_out(options, message) -> None:
    output = _run("run_web_dashboard.py", *options).stdout
    assert ("注意" in output) == (message is not None)
    assert (message or "") in output


def test_a_missing_key_of_the_llm_server_is_pointed_out() -> None:
    env = {"STACKCHAN_LLM_BASE_URL": "http://127.0.0.1:1", "STACKCHAN_LLM_API_KEY": ""}
    options = ["--dashboard-port", "0"]
    assert "STACKCHAN_LLM_API_KEY がない" in _run("run_device_emulator.py", *options, **env).stdout
    env["STACKCHAN_LLM_API_KEY"] = "x"
    assert "注意" not in _run("run_device_emulator.py", *options, **env).stdout
    env["STACKCHAN_LLM_API_KEY"] = ""  # this firmware does not use that server
    options += ["--firmware", "ai-stackchan-ex-realtime"]
    assert "LLM" not in _run("run_device_emulator.py", *options, **env).stdout
