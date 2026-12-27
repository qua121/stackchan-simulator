"""Reads JSON as ArduinoJson 7 does on the device.

Independent implementation of its observable behaviour (no code is copied). Unlike other
parsers it accepts strings in single quotes, names without quotes and any text after the
value, and it names one of a few errors, which AI_StackChan_Ex shows to its clients.
"""

from __future__ import annotations

import json
import re
from typing import Any

_ESCAPES = {
    "/": "/", "'": "'", '"': '"', "\\": "\\",
    "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t",
}
_NAME = re.compile(r"[0-9_`A-Za-z]+")
_NUMBER_CHARS = re.compile(r"[-+.0-9eE]{0,63}")
_NUMBER = re.compile(r"[-+]?(?:\d+(\.\d*)?|(\.\d*))([eE][-+]?\d*)?")
# Of the control characters without a short notation, only the zero byte is escaped.
_WRITTEN_ESCAPE = re.compile(r"\\(?:u(?!0000)([0-9a-f]{4})|.)")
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


def dumps(value: Any) -> str:
    """Written like the library: compact, and with few characters escaped."""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return _WRITTEN_ESCAPE.sub(lambda m: chr(int(m[1], 16)) if m[1] else m[0], text)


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
        match = _NUMBER.fullmatch(digits)
        if match is None:
            raise DeserializationError("InvalidInput")
        if any(match.groups()):
            mantissa, _, exponent = digits.lower().partition("e")
            mantissa = "0" if mantissa.strip("+-") == "." else mantissa
            exponent = exponent if exponent.strip("+-") else "0"
            return float(f"{mantissa}e{exponent}")
        number = int(digits)
        return number if -(2**63) <= number < 2**64 else float(number)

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
