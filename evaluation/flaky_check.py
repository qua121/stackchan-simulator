"""遅い機械や、一瞬止まる機械でも自動テストに合格するかを確かめる。

    uv run python evaluation/flaky_check.py [--runs N] [pytest の引数...]

pytest を不規則に短く止めながら繰り返し、ときどき失敗するテストを数える。GitHub の自動テストで
たまにだけ失敗するテストは、失敗の通知を増やすので、PR の前に手元で見つける。1回は約2分半。
Linux と macOS で動く (Windows には、プログラムを止める信号がない)。
"""

from __future__ import annotations

import argparse
import collections
import random
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_RUN_S, _STOP_S = 0.3, 0.24  # at most, between two stops and of each stop
_TIMEOUT_S = 600


def _run(seed: int, options: list[str]) -> str:
    """The output of pytest while it is stopped again and again."""
    chance = random.Random(seed)
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *options]
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as output:
        tests = subprocess.Popen(command, stdout=output, stderr=output, cwd=_ROOT)
        end = time.monotonic() + _TIMEOUT_S
        try:
            while tests.poll() is None and time.monotonic() < end:
                time.sleep(chance.uniform(0, _RUN_S))
                tests.send_signal(signal.SIGSTOP)
                time.sleep(chance.uniform(0, _STOP_S))
                tests.send_signal(signal.SIGCONT)
        finally:
            if tests.poll() is None:
                tests.kill()
                output.write(f"\nFAILED (終わらない) {_TIMEOUT_S} 秒で打ち切り\n")
            tests.wait()
        output.seek(0)
        return output.read()


def main() -> None:
    ap = argparse.ArgumentParser(description="ときどき失敗する自動テストを探す")
    ap.add_argument("--runs", type=int, default=3, help="繰り返す回数 (既定は %(default)s)")
    args, options = ap.parse_known_args()
    failures: collections.Counter[str] = collections.Counter()
    for seed in range(args.runs):
        output = _run(seed, options)
        failures.update(re.findall(r"^(?:FAILED|ERROR) (.+?)(?: - .*)?$", output, re.MULTILINE))
        print(output.strip().splitlines()[-1], flush=True)
    for name, count in failures.most_common():
        print(f"{args.runs} 回のうち {count} 回失敗: {name}")
    sys.exit(bool(failures))


if __name__ == "__main__":
    main()
