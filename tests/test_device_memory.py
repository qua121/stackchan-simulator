"""Tests for the settings kept between runs (web/device_memory.py)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from stackchan_sim.emulator import Emulator
from stackchan_sim.web.device_memory import DeviceMemory
from stackchan_sim.web.simloop import SimLoop


async def _noop(_msg: dict) -> None:
    return None


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "new folder" / "memory.json"


def test_settings_and_role_outlast_a_restart_but_api_keys_do_not(path) -> None:
    sim = SimLoop(_noop, memory=DeviceMemory(path))
    sim.set_setting(volume=90, speaker=9, led=False)
    sim.set_role("猫")
    sim.set_api_keys(openai="secret")
    sim.speak("あ", voice=20)  # as on the device, only for this run
    again = SimLoop(_noop, memory=DeviceMemory(path))
    assert (again.volume, again.speaker, again.voice, again.led) == (90, 9, 9, False)
    assert again.role == "猫"
    assert again.api_keys == {}
    assert "secret" not in path.read_text(encoding="utf-8")


def test_nothing_is_written_until_a_value_changes(path) -> None:
    memory = DeviceMemory(path)
    memory.store(volume=180)
    assert not path.exists()
    with pytest.raises(ValueError):
        memory.store(api_keys="secret")


@pytest.mark.parametrize("text", ["", "{", "[1]", "\"a\""])
def test_unreadable_file_means_a_new_device(path, text, caplog) -> None:
    path.parent.mkdir()
    path.write_text(text, encoding="utf-8")
    assert DeviceMemory(path)["volume"] == 180
    assert [record.getMessage()[:9] for record in caplog.records] == ["保存した設定を読め"]


def test_a_new_device_has_no_file_and_that_is_no_problem(path, caplog) -> None:
    DeviceMemory(path)
    assert not caplog.records


def test_folders_are_made_for_the_file(tmp_path) -> None:
    path = tmp_path / "a" / "b" / "memory.json"
    DeviceMemory(path).store(volume=10)
    assert DeviceMemory(path)["volume"] == 10


def test_values_of_the_wrong_type_are_ignored(path) -> None:
    path.parent.mkdir()
    path.write_text(json.dumps({"volume": "loud", "role": "猫", "x": 1}), encoding="utf-8")
    memory = DeviceMemory(path)
    assert (memory["volume"], memory["role"]) == (180, "猫")


def test_failure_to_write_keeps_the_new_value(tmp_path, caplog) -> None:
    (tmp_path / "file").write_text("")
    memory = DeviceMemory(tmp_path / "file" / "memory.json")
    memory.store(volume=10)
    assert memory["volume"] == 10
    assert "保存できません" in caplog.text


def test_emulator_is_new_each_time_unless_given_a_file(path) -> None:
    import httpx

    for memory_file, expected in ((None, ""), (path, "猫")):
        with Emulator(memory_file=memory_file) as emulator:
            httpx.post(f"{emulator.api_url}/role_set", content="猫".encode(),
                       headers={"Content-Type": "text/plain"})
        with Emulator(memory_file=memory_file) as emulator:
            assert emulator._sim.role == expected


def test_the_uuid_is_made_once(tmp_path) -> None:
    path = tmp_path / "memory.json"
    first = DeviceMemory(path).uuid
    assert len(first) == 36 and DeviceMemory(path).uuid == first
    assert DeviceMemory().uuid != first


def test_an_empty_role_is_remembered_as_one(path) -> None:
    import httpx

    async def yes(messages) -> str:
        return "はい"

    answers = []
    for _ in range(2):
        with Emulator(memory_file=path, like_device=True, chat_backend=yes, speed=20) as emulator:
            for method, route in (("GET", "chat?text=a"), ("POST", "role_set")):
                response = httpx.request(method, f"{emulator.api_url}/{route}", timeout=30)
                if method == "GET":
                    answers.append("はい" in response.text)
    assert answers == [False, True]


def test_a_new_device(path) -> None:
    memory = DeviceMemory(path)
    values = {name: memory[name] for name in ("volume", "speaker", "led", "role", "wake_word", "brightness")}
    assert values == {
        "volume": 180, "speaker": 3, "led": True, "role": "", "wake_word": False, "brightness": 75,
    }
