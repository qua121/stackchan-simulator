"""What the scripts print."""

from __future__ import annotations

import codecs
import sys

#: Encodings with all the letters that the scripts print. Those of other East Asian
#: languages have only some of them.
_JAPANESE = ("utf", "cp932", "shift_jis", "euc_jis", "euc_jp", "iso2022_jp", "gb18030")


def print_safely() -> None:
    """Print Japanese even where the output has no Japanese letters.

    That is the case on a Windows in another language when the output goes to a file or
    to another program. It is UTF-8 then.
    """
    for stream in (sys.stdout, sys.stderr):
        if stream is None or not hasattr(stream, "reconfigure"):
            continue  # there is no output, or not to a file
        if not codecs.lookup(stream.encoding).name.startswith(_JAPANESE):
            stream.reconfigure(encoding="utf-8")
