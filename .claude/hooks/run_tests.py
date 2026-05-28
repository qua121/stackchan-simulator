"""PostToolUse hook: run pytest after edits under src/.

Only triggers when the edited file lives under src/ (the library code).
Runs `uv run pytest -q`; on failure, exit code 2 surfaces the output to
Claude so regressions are caught immediately.
"""

import json
import subprocess
import sys


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0

    file_path = (payload.get("tool_input") or {}).get("file_path", "")
    normalized = file_path.replace("\\", "/").lower()

    if "/src/" not in normalized and not normalized.startswith("src/"):
        return 0
    if not normalized.endswith(".py"):
        return 0

    result = subprocess.run(
        ["uv", "run", "pytest", "-q"],
        capture_output=True,
        text=True,
    )

    if result.returncode != 0:
        sys.stderr.write("pytest failed after edit:\n")
        sys.stderr.write(result.stdout[-4000:])
        sys.stderr.write(result.stderr[-2000:])
        return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
