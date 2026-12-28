"""The settings of ``/config``, which the device keeps in three YAML files.

The simulated device starts from an SD card with the files that come with the firmware,
so that nothing has been saved yet. The device goes on reading the card until it is taken
out; here, saved settings count from the next start.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from ..device_memory import DeviceMemory
from .tools import Crash

LLM_CHATGPT = 0
LLM_GEMINI = 3
LLM_CUSTOM_OPENAI = 4
MAX_MCP_SERVERS = 5

# The files hold strings in double quotes, where YAML 1.1 (libyaml) joins the lines: a
# single break becomes a space, the last two kinds of break stay as they are.
_BREAK = r"(?:\r\n|[\r\n\x85\u2028\u2029])"
_LINE_BREAKS = re.compile(rf"[ \t]*({_BREAK})((?:[ \t]*{_BREAK})*)[ \t]*")
# What it cannot read: characters that it does not know, and lines that end a document.
_UNREADABLE = re.compile(
    "[^\t\n\r -~\x85\xa0-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]"
    rf"|{_BREAK}(?:---|\.\.\.)(?:[ \t]|{_BREAK})"
)

_AXES = {
    "pin": (33, 32),
    "offset": (0, 0),
    "center": (90, 90),
    "lower_limit": (0, 60),
    "upper_limit": (180, 90),
}
# Which servo angles make the head look straight ahead, by what "servo_type" contains; the
# first match counts. (From the firmware's doc/basic_usage.md; the last one is "PWM".)
_STRAIGHT = {
    "M5_SCS": (150, 90),
    "RT_DYN_XL330": (180, 5),
    "DYN_XL330": (180, 270),
    "SCS": (150, 150),
    "": (90, 90),
}
_SCS_MAX_DEG = 300
_SECRETS = {"wifi": ("ssid", "password"), "apikey": ("aiservice", "tts", "stt")}


class InvalidConfig(ValueError):
    """The device refuses these settings; ``str()`` is its answer."""


def _member(value: Any, *names: str) -> Any:
    for name in names:
        value = value.get(name) if isinstance(value, dict) else None
    return value


def _is_int(value: Any) -> bool:
    return type(value) is int and -(2**31) <= value < 2**31


def _int_or(value: Any, default: int) -> int:
    return value if _is_int(value) else default


def _int16(value: int) -> int:
    """How the servo library reads a number of the file."""
    return value if -(2**15) <= value < 2**15 else 0


def _text(value: Any) -> str:
    """A string up to its first zero byte; empty for anything else."""
    return value.partition("\0")[0] if isinstance(value, str) else ""


def _read_back(value: Any) -> Any:
    """The settings with their strings as they come back from the YAML files.

    Raises :class:`Crash` for text that breaks a file. The device crashes when it reads
    that, which for some settings is only after they were saved.
    """
    if isinstance(value, dict):
        return {name: _read_back(member) for name, member in value.items()}
    if isinstance(value, list):
        return [_read_back(item) for item in value]
    if not isinstance(value, str):
        return value
    if _UNREADABLE.search(value):
        raise Crash("the settings file cannot be read")

    def fold(match: re.Match) -> str:
        first, *others = (
            line_break if line_break in "\u2028\u2029" else "\n"
            for line_break in re.findall(_BREAK, match[1] + match[2])
        )
        if first != "\n":
            return first + "".join(others)
        return "".join(others) or " "

    return _LINE_BREAKS.sub(fold, value)


def _basic(given: Any) -> dict:
    servo = {
        name: {
            axis: _int_or(_member(given, "servo", name, axis), default)
            for axis, default in zip("xy", defaults)
        }
        for name, defaults in _AXES.items()
    }
    return {
        "servo": servo,
        "takao_base": _member(given, "takao_base") is True,
        "servo_type": _text(_member(given, "servo_type")) or "PWM",
    }


def _checked_server(index: int, server: Any) -> dict:
    where = f"llm.mcpServers[{index}]"
    if not isinstance(server, dict):
        raise InvalidConfig(f"{where} must be an object")
    name, url = _text(server.get("name")), _text(server.get("url"))
    disabled, port = server.get("disabled"), server.get("port")
    if not name:
        raise InvalidConfig(f"{where}.name is required")
    if not isinstance(disabled, bool):
        raise InvalidConfig(f"{where}.disabled must be true or false")
    if not url:
        raise InvalidConfig(f"{where}.url is required")
    if not _is_int(port):
        raise InvalidConfig(f"{where}.port must be an integer")
    if not 1 <= port <= 65535:
        raise InvalidConfig(f"{where}.port must be from 1 to 65535")
    return {"name": name, "disabled": disabled, "url": url, "port": port}


def _llm(given: Any) -> dict:
    servers = _member(given, "mcpServers")
    if servers is None:
        servers = []
    if not isinstance(servers, list):
        raise InvalidConfig("llm.mcpServers must be an array")
    if len(servers) > MAX_MCP_SERVERS:
        raise InvalidConfig(
            f"llm.mcpServers must contain at most {MAX_MCP_SERVERS} servers"
        )
    return {
        "type": _int_or(_member(given, "type"), LLM_CHATGPT),
        "enableMemory": _member(given, "enableMemory") is True,
        "mcpServers": [_checked_server(i, s) for i, s in enumerate(servers)],
    }


_SAMPLE = "********"  # in the files that come with the firmware


class Config:
    """The stored settings. The secrets are forgotten when the simulator ends."""

    def __init__(self, memory: DeviceMemory):
        self._memory = memory
        self.service_label = "OpenAI Realtime"  # what the settings page calls type 0
        stored = str(memory["ex_config"])
        self._secrets: dict[str, dict[str, str]] = {
            group: dict.fromkeys(names, "" if stored else _SAMPLE) for group, names in _SECRETS.items()
        }
        self.saved = bool(stored)
        # Checked again, as the file may have been edited.
        try:
            values = json.loads(stored or "{}")
            self._basic = _basic(_member(values, "basic"))
            self.llm = _llm(_member(values, "llm"))
        except ValueError:
            self.saved = False
            self._basic, self.llm = _basic(None), _llm(None)

    def save(self, given: Any) -> None:
        """Take the settings from a request; what is missing gets its default.

        Raises :class:`InvalidConfig` or :class:`Crash`, and then changes nothing.
        """
        llm = _llm(_member(given, "ex", "llm"))
        basic = _basic(_member(given, "basic"))
        secrets = {
            group: {name: _text(_member(given, "sec", group, name)) for name in names}
            for group, names in _SECRETS.items()
        }
        self.llm, self._basic, self._secrets = _read_back([llm, basic, secrets])
        self.saved = True
        values = {"basic": self._basic, "llm": self.llm}
        self._memory.store(ex_config=json.dumps(values, ensure_ascii=False))

    @property
    def ai_service_key(self) -> str:
        return self._secrets["apikey"]["aiservice"]

    @property
    def head_shift(self) -> tuple[int, int]:
        """How far the servos' centre is from straight ahead (deg; robot's right, down).

        The direction follows from the servo steps, which fall with the angle here and
        rise with the yaw (to the left) and pitch in the official product's firmware.
        (Assumed: that the other servos are mounted alike.)
        """
        servo, kind = self._basic["servo"], self._basic["servo_type"]
        name = next(name for name in _STRAIGHT if name in kind)
        shift = []
        for axis, straight in zip("xy", _STRAIGHT[name]):
            angle = _int16(servo["center"][axis]) + _int16(servo["offset"][axis])
            if name.endswith("SCS"):
                angle = min(max(angle, 0), _SCS_MAX_DEG)
            shift.append(angle - straight)
        return shift[0], shift[1]

    def document(self) -> dict:
        """The answer to ``GET /config``."""
        return copy.deepcopy(
            {
                "source": "spiffs" if self.saved else "none",
                "complete": self.saved,
                "ui": {"openaiServiceLabel": self.service_label},
                "sec": self._secrets,
                "basic": self._basic,
                "ex": {"llm": self.llm},
            }
        )
