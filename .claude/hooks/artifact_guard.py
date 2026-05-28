"""PostToolUse hook: warn when a generated artifact escapes .gitignore.

Convention: all generated / runtime output belongs under artifacts/ (which is
gitignored). When a Write/Edit creates an artifact-looking file that git would
NOT ignore, emit a warning so it can be moved to artifacts/ or added to
.gitignore. This is advisory only — exit 0 always, never blocks.
"""

import json
import subprocess
import sys

ARTIFACT_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".gif", ".mp4", ".webm",
    ".csv", ".log", ".zip", ".prof",
)


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0

    file_path = (payload.get("tool_input") or {}).get("file_path", "")
    if not file_path:
        return 0

    normalized = file_path.replace("\\", "/").lower()
    if not normalized.endswith(ARTIFACT_SUFFIXES):
        return 0

    # exit 0 => path IS ignored (fine). non-zero => not ignored (warn).
    result = subprocess.run(
        ["git", "check-ignore", "-q", file_path],
        capture_output=True,
    )
    if result.returncode != 0:
        sys.stderr.write(
            f"Note: {file_path} looks like a generated artifact but is not "
            f"gitignored. Prefer writing generated output under artifacts/ "
            f"(gitignored), or add a rule to .gitignore.\n"
        )

    return 0


if __name__ == "__main__":
    sys.exit(main())
