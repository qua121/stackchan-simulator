import httpx
import pytest

from stackchan_sim.emulator import Emulator


@pytest.fixture
def stackchan_options(tmp_path) -> dict:
    return {
        "firmware": "ai-stackchan-ex",
        "speed": 50,
        "memory_file": tmp_path / "memory.json",
    }


def test_speech_answers_when_it_is_over(stackchan) -> None:
    answer = httpx.get(f"{stackchan.api_url}/speech", params={"say": "こんにちは"})
    status = stackchan.status()
    assert (answer.text, status.speaking, status.last_speech) == ("OK", False, "こんにちは")
    assert status.speech_text == ""


def test_chat_hides_the_answer(stackchan) -> None:
    answer = httpx.get(f"{stackchan.api_url}/chat", params={"text": "やあ"})
    assert answer.text.endswith("<body></body>")
    assert stackchan.status().last_speech == "やあ"


def test_secrets_stay_out_of_the_file(stackchan, stackchan_options) -> None:
    given = {
        "sec": {"wifi": {"ssid": "home", "password": "pass-1"}, "apikey": {"aiservice": "key-1"}},
        "ex": {"llm": {"enableMemory": True}},
    }
    assert httpx.post(f"{stackchan.api_url}/config", json=given).json() == {"status": "ok"}
    config = httpx.get(f"{stackchan.api_url}/config").json()
    assert config["sec"]["apikey"]["aiservice"] == "key-1"
    assert not any("key-1" in str(entry) for entry in stackchan.traffic())
    stored = stackchan_options["memory_file"].read_text(encoding="utf-8")
    assert "enableMemory" in stored
    assert "pass-1" not in stored and "key-1" not in stored and "home" not in stored


def test_chat_without_an_llm_crashes_the_device(stackchan) -> None:
    url = stackchan.api_url
    httpx.post(f"{url}/config", json={"ex": {"llm": {"type": 3}}})
    httpx.post(f"{url}/config/restart")
    with pytest.raises(httpx.RemoteProtocolError):
        httpx.get(f"{url}/chat", params={"text": "x"})
    assert httpx.get(f"{url}/role_get").status_code == 503


def test_unknown_firmware() -> None:
    with pytest.raises(ValueError, match="unknown firmware"):
        Emulator(firmware="x")
