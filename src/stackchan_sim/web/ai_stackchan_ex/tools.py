"""The functions that the LLM can call, except for those of MCP servers.

They have the device's names, arguments and answers. Their descriptions are this project's
own.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from .. import arduino_json, contract

if TYPE_CHECKING:
    from .robot import Robot

ALARM = "alarm"
SHUTDOWN = "shutdown"

_JAPAN = timezone(timedelta(hours=9))  # the device's time zone cannot be changed
_WEEKDAYS = "月火水木金土日"
_MAX_LEVEL = 255


class Crash(Exception):
    """The device crashes, which restarts it."""


def _function(name: str, description: str, **properties: dict) -> dict:
    parameters: dict[str, Any] = {"type": "object", "properties": properties}
    if properties:
        parameters["required"] = list(properties)
    return {"name": name, "description": description, "parameters": parameters}


def _integer(description: str) -> dict:
    return {"type": "integer", "description": description}


FUNCTIONS = [
    _function(
        "update_memory",
        "Replace what is remembered about the user for a long time.",
        memory={"type": "string", "description": "All that is worth remembering, in short."},
    ),
    _function(
        "timer",
        "タイマーを始める。時間が来ると、音で知らせるか、電源を切る。",
        time=_integer("時間が来るまでの秒数。"),
        action={
            "type": "string",
            "description": "時間が来たときにすること。alarm は音で知らせる。shutdown は電源を切る。",
            "enum": [ALARM, SHUTDOWN],
        },
    ),
    _function(
        "timer_change",
        "動いているタイマーの残り時間を変えるか、取り消す。",
        time=_integer("新しい秒数。0 なら取り消す。"),
    ),
    _function("register_wakeword", "呼びかけの言葉の登録を始める。"),
    _function("wakeword_enable", "登録した言葉での呼びかけを使えるようにする。"),
    _function(
        "delete_wakeword",
        "登録した呼びかけの言葉を1つ消す。",
        idx=_integer("消す言葉の番号。"),
    ),
    _function("get_date", "今日が何年何月何日かを調べる。"),
    _function("get_time", "今が何時何分かを調べる。"),
    _function("get_week", "今日の曜日を調べる。"),
    _function("get_volume", "Read the volume of the speaker, for example before making it louder."),
    _function("get_brightness", "Read the brightness of the screen, for example before dimming it."),
    _function("set_volume", "声の大きさを変える。", volume=_integer("0 (無音) から 255 (最大)。")),
    _function(
        "set_brightness",
        "画面の明るさを変える。",
        brightness=_integer("0 (最も暗い) から 255 (最も明るい)。"),
    ),
]


# The build that talks in real time has one more. It lacks those that need the microphone
# themselves; "ask" belongs to another build.
_WAKE_WORD_TOOLS = ("register_wakeword", "wakeword_enable", "delete_wakeword")
NOT_LIVE = ("ask", *_WAKE_WORD_TOOLS)
LIVE_FUNCTIONS = [f for f in FUNCTIONS if f["name"] not in NOT_LIVE]
LIVE_FUNCTIONS.insert(
    1,
    _function(
        "set_avatar_expression",
        "Change the look on the robot's face.",
        expression={
            "type": "string",
            "description": "The feeling to show.",
            "enum": ["neutral", "happy", "angry", "sad", "doubt", "sleepy"],
        },
    ),
)


def _int(value: Any) -> int:
    """A value as a 32-bit integer; 0 if it is none."""
    if isinstance(value, str):
        value = arduino_json.to_number(value)
    if not isinstance(value, (int, float)) or not -(2**31) <= value < 2**31:
        return 0
    return int(value)


def _update_memory(robot: Robot, args: dict) -> str:
    if not robot.memory_enabled:
        return "Memory is disabled."
    memory = args.get("memory")
    robot.set_user_info(memory if isinstance(memory, str) else "")
    return "Memory update successful."


def _set_expression(robot: Robot, args: dict) -> str:
    name = args.get("expression")
    if not isinstance(name, str):
        return "Avatar expression is missing."
    name = name.lower()
    if name not in contract.EXPRESSION_BY_INDEX:
        return f"Unknown avatar expression: {name}"
    robot.sim.set_expression(contract.EXPRESSION_BY_INDEX.index(name))
    return f"Avatar expression set to {name}."


def _timer(robot: Robot, args: dict) -> str:
    seconds, action = _int(args.get("time")), args.get("action")
    if robot.timer is not None:
        return "別のタイマーを実行中です。"
    if not isinstance(action, str):
        raise Crash("timer without an action")
    if action not in (ALARM, SHUTDOWN):
        return ""
    robot.start_timer(_period_s(seconds), action)
    return "アラーム設定成功。" if action == ALARM else f"{seconds}秒後にパワーオフします。"


def _timer_change(robot: Robot, args: dict) -> str:
    seconds = _int(args.get("time"))
    if robot.timer is None:
        raise Crash("no timer to change")
    if seconds == 0:
        robot.timer = None
        return "タイマーをキャンセルしました。"
    robot.start_timer(_period_s(seconds), robot.timer.action)
    return f"タイマーの設定時間を{seconds}秒に変更しました。"


def _period_s(seconds: int) -> float:
    """The device counts milliseconds in 32 bits, and a timer needs at least one."""
    milliseconds = seconds * 1000 % 2**32
    if milliseconds == 0:
        raise Crash("a timer without a time")
    return milliseconds / 1000


def _set_volume(robot: Robot, args: dict) -> str:
    robot.volume = min(max(_int(args.get("volume")), 0), _MAX_LEVEL)
    return f"音量を{robot.volume}に設定しました。"


def _set_brightness(robot: Robot, args: dict) -> str:
    robot.set_brightness(min(max(_int(args.get("brightness")), 0), _MAX_LEVEL))
    return f"画面の明るさを{robot.brightness}に設定しました。"


def _now() -> datetime:
    return datetime.now(_JAPAN)


def _register_wake_word(robot: Robot, args: dict) -> str:
    robot.wake_word_tools.add(contract.AREA_WAKEWORD_NEW)
    return "ウェイクワードを登録します。合図の後にウェイクワードを発声してください。"


def _enable_wake_word(robot: Robot, args: dict) -> str:
    robot.wake_word_tools.add(contract.AREA_WAKEWORD)
    return "ウェイクワードを有効化しました。"


def _delete_wake_word(robot: Robot, args: dict) -> str:
    number = _int(args.get("idx"))
    robot.set_wake_words(set(robot.wake_words) - {number})
    return f"ウェイクワード#{number}を削除しました。"


_CALLS: dict[str, Callable[[Robot, dict], str]] = {
    "update_memory": _update_memory,
    "set_avatar_expression": _set_expression,
    "timer": _timer,
    "timer_change": _timer_change,
    "register_wakeword": _register_wake_word,
    "wakeword_enable": _enable_wake_word,
    "delete_wakeword": _delete_wake_word,
    "get_date": lambda robot, args: "{0.year}年{0.month}月{0.day}日".format(_now()),
    "get_time": lambda robot, args: "{0.hour}時{0.minute}分".format(_now()),
    "get_week": lambda robot, args: _WEEKDAYS[_now().weekday()] + "曜日",
    "get_volume": lambda robot, args: (
        f"Current speaker volume is {robot.volume} (0-255)."
    ),
    "get_brightness": lambda robot, args: (
        f"Current display brightness is {robot.brightness} (0-255)."
    ),
    "set_volume": _set_volume,
    "set_brightness": _set_brightness,
}


def call(robot: Robot, name: str, args: Any) -> str:
    """Do what the LLM asks for; an unknown function answers nothing."""
    if all(name != function["name"] for function in robot.functions):
        return ""
    return _CALLS[name](robot, args if isinstance(args, dict) else {})
