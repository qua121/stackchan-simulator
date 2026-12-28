"""The dashboard's JavaScript, run by the test runner that comes with Node.js.

Skipped where Node.js is not installed. The modules only draw and play sound: physics and the
conversation protocols are Python's, and tested there."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

NODE = shutil.which("node")
WEB = Path(__file__).parent / "web"
FILES = sorted(WEB.glob("*.test.mjs"))


@pytest.fixture(scope="module")
def facts(tmp_path_factory: pytest.TempPathFactory) -> Path:
    file = tmp_path_factory.mktemp("web") / "facts.json"
    with file.open("wb") as out:
        subprocess.run([sys.executable, str(WEB / "facts.py")], stdout=out, check=True, timeout=120)
    return file


@pytest.mark.skipif(NODE is None, reason="Node.js がない")
@pytest.mark.parametrize("file", FILES, ids=lambda file: file.name.removesuffix(".test.mjs"))
def test_module(file: Path, facts: Path) -> None:
    done = subprocess.run(
        [NODE, "--test", str(file)],
        capture_output=True, encoding="utf-8", timeout=120,
        env={**os.environ, "STACKCHAN_FACTS": str(facts)},
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_every_file_is_found() -> None:
    assert FILES
