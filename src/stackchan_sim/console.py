"""What the scripts print."""

from __future__ import annotations

import sys

def print_safely() -> None:
    """Let ``print`` replace what the output cannot show, instead of failing.

    On a Windows that is not Japanese, output sent to a file or another program has no
    Japanese letters.
    """
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
