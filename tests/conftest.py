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


def pytest_make_parametrize_id(val: object) -> str | None:
    """Name tests after long texts briefly: Windows cannot run one with a very long name."""
    if isinstance(val, (str, bytes)) and len(val) > 60:
        return f"{len(val)}-{'characters' if isinstance(val, str) else 'bytes'}"
    return None
