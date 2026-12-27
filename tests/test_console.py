"""The scripts print Japanese wherever their output goes."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_remote_relay.py"


@pytest.mark.parametrize(
    ("encoding", "expected"), [("cp1252", "utf-8"), ("cp932", "cp932"), ("utf-8", "utf-8")]
)
def test_help_can_be_sent_to_a_file(encoding, expected):
    environment = {**os.environ, "PYTHONIOENCODING": encoding, "PYTHONUTF8": "0"}
    result = subprocess.run(
        [sys.executable, SCRIPT, "--help"], capture_output=True, timeout=60, env=environment
    )
    assert result.returncode == 0, result.stderr
    assert "中継サーバー" in result.stdout.decode(expected)
