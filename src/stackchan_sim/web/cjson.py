"""Reading JSON like cJSON, which the official M5Stack StackChan's AI agent uses."""

from __future__ import annotations

import json
import math
from typing import Any


def _reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


_DECODER = json.JSONDecoder(strict=False, parse_constant=_reject_constant)
_MISSING = object()


def parse(text: str) -> Any:
    """The first value in ``text``; what follows it is ignored.

    Half a surrogate pair is an error (a ``ValueError``), as in cJSON.
    """
    value = _DECODER.raw_decode(text.removeprefix("\ufeff").lstrip(" \t\r\n"))[0]
    json.dumps(value, ensure_ascii=False).encode()
    return value


def get(values: Any, name: str, default: Any = None) -> Any:
    """The first entry of an object with this name in upper or lower case."""
    if isinstance(values, dict):
        for key, value in values.items():
            if key.lower() == name.lower():
                return value
    return default


def has(values: Any, name: str) -> bool:
    return get(values, name, _MISSING) is not _MISSING


def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def to_int(value: float) -> int:
    """A number as the C integer: fractions are cut off, the size is limited."""
    if isinstance(value, float) and math.isinf(value):
        return 2**31 - 1 if value > 0 else -(2**31)
    return int(min(max(value, -(2**31)), 2**31 - 1))
