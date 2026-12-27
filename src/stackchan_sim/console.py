"""What the scripts print."""

from __future__ import annotations

import sys


def print_safely() -> None:
    """Print Japanese even where the output has no Japanese letters.

    That is the case on a Windows in another language when the output goes to a file or
    to another program. It is UTF-8 then.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            "あ".encode(stream.encoding or "utf-8")
        except UnicodeEncodeError:
            stream.reconfigure(encoding="utf-8")
        except AttributeError:  # there is no output
            pass
