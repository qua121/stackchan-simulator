"""Reads and writes JSON as ArduinoJson 7 does on the device.

Independent implementation of its observable behaviour (no code is copied). Unlike other
parsers it accepts strings in single quotes, names without quotes and any text after the
value, and it names one of a few errors, which AI_StackChan_Ex shows to its clients.
"""

from __future__ import annotations

import json
import math
import re
import struct
from typing import Any

_ESCAPES = {
    "/": "/", "'": "'", '"': '"', "\\": "\\",
    "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t",
}
_NAME = re.compile(r"[0-9_`A-Za-z]+")
_NUMBER_CHARS = re.compile(r"[-+.0-9eE]{0,63}")
_NUMBER = re.compile(r"[-+]?(?:\d+(\.\d*)?|(\.\d*))([eE][-+]?\d*)?", re.ASCII)
# Of the control characters without a short notation, only the zero byte is escaped.
_WRITTEN_ESCAPE = re.compile(r"\\(?:u(?!0000)([0-9a-f]{4})|.)")
_MAX_SINGLE_DIGITS, _MAX_SINGLE_POWER = 2**23 - 1, 38  # of 10, without a point
_KEYWORDS: dict[str, tuple[str, Any]] = {
    "t": ("true", True), "f": ("false", False), "n": ("null", None),
}


class DeserializationError(ValueError):
    """The text is not JSON; ``str()`` gives ArduinoJson's name for the error."""


def loads(text: str, nesting_limit: int = 100) -> Any:
    # The library stops at a zero byte, like at the end of the text.
    parser = _Parser(text.partition("\0")[0])
    value = parser.value(nesting_limit)
    if isinstance(value, float) and parser.current:
        raise DeserializationError("InvalidInput")
    return value


def to_number(text: str) -> int | float | None:
    """The number that is all of ``text``, or None if it is no number."""
    match = _NUMBER.fullmatch(text)
    if match is None:
        return None
    if any(match.groups()):
        mantissa, _, exponent = text.lower().partition("e")
        mantissa = "0" if mantissa.strip("+-") == "." else mantissa
        exponent = exponent if exponent.strip("+-") else "0"
        return float(f"{mantissa}e{exponent}")
    if len(text) > 4000:  # int() refuses very long ones
        return float(text)
    number = int(text)
    return number if -(2**63) <= number < 2**64 else float(number)


def dumps(value: Any, pretty: bool = False) -> str:
    """Written like the library: few characters escaped, and numbers rounded."""
    return _write(value, pretty, "\r\n")


def _write(value: Any, pretty: bool, line_end: str) -> str:
    if isinstance(value, str):
        text = json.dumps(value, ensure_ascii=False)
        return _WRITTEN_ESCAPE.sub(lambda m: chr(int(m[1], 16)) if m[1] else m[0], text)
    if isinstance(value, float):
        return _write_float(value)
    if not isinstance(value, (dict, list)):
        return json.dumps(value)
    inner = line_end + "  "
    if isinstance(value, dict):
        colon = ": " if pretty else ":"
        items = [
            _write(name, pretty, inner) + colon + _write(member, pretty, inner)
            for name, member in value.items()
        ]
        begin, end = "{}"
    else:
        items = [_write(item, pretty, inner) for item in value]
        begin, end = "[]"
    if not items or not pretty:
        return begin + ",".join(items) + end
    return begin + inner + f",{inner}".join(items) + line_end + end


def _write_float(value: float) -> str:
    """At most 6 decimals for a number that the library keeps in 32 bits, else 9."""
    if not math.isfinite(value):
        return "null"
    sign = "-" if value < 0 else ""
    value, places = abs(value), 9
    if (single := _as_single(value)) is not None:
        value, places = single, 6
    exponent = 0
    if value >= 1e7 or 0 < value <= 1e-5:
        digits, _, power = f"{value:.17e}".partition("e")
        value, exponent = float(digits), int(power)
        if value >= 10:  # 1e39 is 9.99…e38, which is rounded here
            value, exponent = 1.0, exponent + 1
    whole = int(value)
    places -= len(str(whole)) - 1
    scale = 10**places
    rest = (value - whole) * scale
    decimals = int(rest)
    decimals += int((rest - decimals) * 2)
    if decimals >= scale:
        whole, decimals = whole + 1, 0
        if exponent and whole >= 10:
            whole, exponent = 1, exponent + 1
    fraction = f"{decimals:0{places}d}".rstrip("0") if places else ""
    text = f"{sign}{whole}.{fraction}".rstrip(".")
    return f"{text}e{exponent}" if exponent else text


def _as_single(value: float) -> float | None:
    """The value as read with 32 bits, or None if the library needs 64 for its digits.

    With 32 bits it does not get the nearest one: 89.08 becomes 89.07999.
    """
    digits, _, exponent = repr(value).partition("e")
    whole, _, fraction = digits.partition(".")
    fraction = fraction.rstrip("0")
    power = int(exponent or 0) - len(fraction)
    if int(whole + fraction) <= _MAX_SINGLE_DIGITS and abs(power) <= _MAX_SINGLE_POWER:
        single = _single(int(whole + fraction))
        for bit in range(abs(power).bit_length()):
            if abs(power) >> bit & 1:
                single = _single(single * _single(10.0 ** math.copysign(1 << bit, power)))
        return single
    return value if _single(value) == value else None


def _single(value: float) -> float:
    """The nearest number with 32 bits, infinite if there is none."""
    return struct.unpack("f", struct.pack("f", value))[0]


class _Parser:
    def __init__(self, text: str):
        self._text = text
        self._pos = 0
        self._found = False

    @property
    def current(self) -> str:
        """The next character, or an empty string at the end."""
        return self._text[self._pos : self._pos + 1]

    def _skip_spaces(self) -> str:
        while self.current and self.current in " \t\r\n":
            self._pos += 1
        if not self.current:
            raise DeserializationError("IncompleteInput" if self._found else "EmptyInput")
        self._found = True
        return self.current

    def _eat(self, char: str) -> bool:
        if self.current != char:
            return False
        self._pos += 1
        return True

    def value(self, nesting_limit: int) -> Any:
        char = self._skip_spaces()
        if char == "[" or char == "{":
            if nesting_limit == 0:
                raise DeserializationError("TooDeep")
            self._pos += 1
            read = self._array if char == "[" else self._object
            return read(nesting_limit - 1)
        if char in "\"'":
            return self._string()
        if char in _KEYWORDS:
            return self._keyword(*_KEYWORDS[char])
        return self._number()

    def _array(self, nesting_limit: int) -> list:
        items: list = []
        self._skip_spaces()
        while not self._eat("]"):
            if items and not self._eat(","):
                raise DeserializationError("InvalidInput")
            items.append(self.value(nesting_limit))
            self._skip_spaces()
        return items

    def _object(self, nesting_limit: int) -> dict:
        members: dict = {}
        first = True
        self._skip_spaces()
        while not self._eat("}"):
            if not first and not self._eat(","):
                raise DeserializationError("InvalidInput")
            first = False
            name = self._name()
            self._skip_spaces()
            if not self._eat(":"):
                raise DeserializationError("InvalidInput")
            members[name] = self.value(nesting_limit)
            self._skip_spaces()
        return members

    def _name(self) -> str:
        if self._skip_spaces() in "\"'":
            return self._string()
        match = _NAME.match(self._text, self._pos)
        if match is None:
            raise DeserializationError("InvalidInput")
        self._pos = match.end()
        return match.group()

    def _keyword(self, word: str, value: Any) -> Any:
        for expected in word:
            if not self.current:
                raise DeserializationError("IncompleteInput")
            if not self._eat(expected):
                raise DeserializationError("InvalidInput")
        return value

    def _number(self) -> int | float:
        digits = _NUMBER_CHARS.match(self._text, self._pos).group()
        self._pos += len(digits)
        number = to_number(digits)
        if number is None:
            raise DeserializationError("InvalidInput")
        return number

    def _string(self) -> str:
        quote = self.current
        self._pos += 1
        out: list[str] = []
        while not self._eat(quote):
            char = self.current
            if not char:
                raise DeserializationError("IncompleteInput")
            self._pos += 1
            if char == "\\":
                char = self._escape()
            out.append(char)
        # Two halves of a character in "\u" notation make one; a lone half is dropped.
        text = "".join(out).encode("utf-16", "surrogatepass")
        return text.decode("utf-16", "ignore")

    def _escape(self) -> str:
        char = self.current
        if not char:
            raise DeserializationError("IncompleteInput")
        self._pos += 1
        if char != "u":
            if char not in _ESCAPES:
                raise DeserializationError("InvalidInput")
            return _ESCAPES[char]
        code = self._text[self._pos : self._pos + 4]
        if not re.fullmatch("[0-9A-Fa-f]*", code):
            raise DeserializationError("InvalidInput")
        if len(code) < 4:
            raise DeserializationError("IncompleteInput")
        self._pos += 4
        return chr(int(code, 16))
