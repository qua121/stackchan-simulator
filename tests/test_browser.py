"""The dashboard's JavaScript, run by the test runner that comes with Node.js.

Skipped where Node.js is not installed. The modules only draw and play sound: physics and the
conversation protocols are Python's, and tested there."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from stackchan_sim.web import contract

NODE = shutil.which("node")
FILES = sorted((Path(__file__).parent / "web").glob("*.test.mjs"))


@pytest.mark.skipif(NODE is None, reason="Node.js がない")
@pytest.mark.parametrize("file", FILES, ids=lambda file: file.name.removesuffix(".test.mjs"))
def test_module(file: Path) -> None:
    done = subprocess.run(
        [NODE, "--test", str(file)],
        capture_output=True, encoding="utf-8", timeout=120,
        env={**os.environ, "STACKCHAN_SOUNDS": json.dumps(contract.SOUNDS)},
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_every_file_is_found() -> None:
    assert FILES
