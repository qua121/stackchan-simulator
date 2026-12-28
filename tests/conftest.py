import logging
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _SameEachTime(random.Random):
    def __init__(self, seed: object = 1) -> None:
        super().__init__(seed)


@pytest.fixture(autouse=True)
def _same_chance_each_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the robot's random motion be the same in every run, so that a test does not
    fail by chance."""
    random.seed(1)
    monkeypatch.setattr(random, "Random", _SameEachTime)


@pytest.fixture
def dead_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    """For tests with servers on this computer, which must be reached without the proxy."""
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
        monkeypatch.setenv(name.upper(), "http://127.0.0.1:9")
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def server_log(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> pytest.LogCaptureFixture:
    """What goes to the terminal, also after another test has started a server."""
    monkeypatch.setattr(logging.getLogger("uvicorn"), "propagate", True)
    caplog.set_level("INFO", logger="uvicorn.error")
    return caplog


def pytest_make_parametrize_id(val: object) -> str | None:
    """Name tests after long texts briefly: Windows cannot run one with a very long name."""
    if isinstance(val, (str, bytes)) and len(val) > 60:
        return f"{len(val)}-{'characters' if isinstance(val, str) else 'bytes'}"
    return None
