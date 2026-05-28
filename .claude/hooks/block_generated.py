"""PreToolUse hook: block manual edits to the generated MJCF snapshot.

models/stackchan/stackchan.xml is generated from params.py via
model.write_model(...). Hand-editing it silently diverges from the single
source of truth. Exit code 2 blocks the tool call and surfaces the message
to Claude.
"""

import json
import sys


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0

    file_path = (payload.get("tool_input") or {}).get("file_path", "")
    normalized = file_path.replace("\\", "/").lower()

    if normalized.endswith("models/stackchan/stackchan.xml"):
        sys.stderr.write(
            "stackchan.xml is a generated snapshot, not a hand-edited file. "
            "Edit params.py (the single source of truth) and regenerate with "
            "model.write_model(...) instead. See the /regenerate-model skill.\n"
        )
        return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
