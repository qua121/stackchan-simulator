"""Settings that outlast a restart, as in the device's flash memory.

AI_StackChan2 keeps the values of ``/setting`` and the role, AI_StackChan_Ex the role,
its long-term memory, the
registered wake words and ``/config``, and the official M5Stack product its name, volume
and brightness. The devices also keep the API keys and the Wi-Fi password; the simulator
does not, because the file is plain text.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from uuid import uuid4

_log = logging.getLogger(__name__)

#: Stored values and what a new device has.
_DEFAULTS: dict[str, int | bool | str] = {
    "volume": 180,
    "speaker": 3,
    "led": True,
    "role": "",
    "role_saved": False,  # AI_StackChan2; whether one was ever set, if only to ""
    "wake_word": False,  # AI_StackChan2; whether one is registered
    "device_name": "StackChan",
    "output_volume": 70,  # 0-100; the product's own, unlike AI_StackChan2's "volume"
    "brightness": 75,  # 0-100
    "assets_url": "",
    "ex_role": "",  # AI_StackChan_Ex; "" is its default role
    "ex_user_info": "",
    "ex_wake_words": "",  # numbers of the registered ones, such as "02"
    "ex_config": "",  # JSON without the secrets; "" until something is saved
    "uuid": "",  # random; made when it is first needed
}

# Settings with keys or passwords. A request without a body gives the device the text of
# the one before, so they can get into another value, such as the role.
_SECRETS = re.compile(r"\"(apikey|password)\"\s*:|\b(openai|voicevox|sttapikey)=")


class DeviceMemory:
    """The stored values, kept in the JSON file ``path`` or, without one, nowhere."""

    def __init__(self, path: Path | None = None):
        self._path = path
        self._values = dict(_DEFAULTS)
        if path is not None:
            self._values.update(_read(path))

    def __getitem__(self, name: str) -> int | bool | str:
        return self._values[name]

    @property
    def uuid(self) -> str:
        """What the product calls itself to servers, the same after a restart."""
        if not self["uuid"]:
            self.store(uuid=str(uuid4()))
        return str(self["uuid"])

    def store(self, **values: int | bool | str) -> None:
        if unknown := values.keys() - _DEFAULTS.keys():
            raise ValueError(f"not a stored setting: {sorted(unknown)}")
        if all(self._values[name] == value for name, value in values.items()):
            return
        self._values.update(values)
        if self._path is None:
            return
        # Replaced as a whole, so that a crash cannot leave half a file.
        temporary = self._path.with_name(self._path.name + ".tmp")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(
                json.dumps(self._public(), ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(temporary, self._path)
        except OSError as exc:  # like the device, go on with the new values
            _log.warning("設定を保存できませんでした: %s", exc)

    def _public(self) -> dict[str, int | bool | str]:
        """The values without those that hold a secret, which end with the program."""
        return {
            name: value
            for name, value in self._values.items()
            if not (isinstance(value, str) and _SECRETS.search(value))
        }


def _read(path: Path) -> dict[str, int | bool | str]:
    """The valid values in the file; none if there is no readable file."""
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        _log.warning("保存した設定を読めないため、初期値で始めます: %s", exc)
        return {}
    if not isinstance(stored, dict):
        _log.warning("保存した設定を読めないため、初期値で始めます: %s", path)
        return {}
    return {
        name: stored[name]
        for name, default in _DEFAULTS.items()
        if type(stored.get(name)) is type(default)
    }
