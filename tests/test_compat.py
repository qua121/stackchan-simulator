"""Tests for the AI_StackChan2-compatible HTTP layer (web/compat.py)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from stackchan_sim.web import contract
from stackchan_sim.web.compat import create_compat_app
from stackchan_sim.web.simloop import SimLoop


async def _noop(_msg: dict) -> None:  # broadcast sink for the shared SimLoop
    return None


def _client() -> tuple[TestClient, SimLoop]:
    sim = SimLoop(_noop)
    return TestClient(create_compat_app(sim)), sim


def test_root_and_inline() -> None:
    client, _sim = _client()
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "hello" in r.text

    r = client.get("/inline")
    assert r.status_code == 200
    assert r.text == "this works as well"


def test_speech_sets_speaking_state() -> None:
    client, sim = _client()
    r = client.get("/speech", params={"say": "こんにちは", "voice": "4"})
    assert r.status_code == 200
    assert r.text == "OK"
    assert sim.speech_text == "こんにちは"
    assert sim.voice == 4
    assert sim._speech_until > 0.0


def test_face_maps_index_to_expression() -> None:
    client, sim = _client()
    # 5 -> "angry" per the verified device handle_face() mapping.
    r = client.get("/face", params={"expression": "5"})
    assert r.status_code == 200
    assert r.text == "OK"
    assert sim.expression == 5
    assert contract.EXPRESSION_BY_INDEX[sim.expression] == "angry"


def test_face_clamps_out_of_range() -> None:
    client, sim = _client()
    r = client.get("/face", params={"expression": "99"})
    assert r.status_code == 200
    assert sim.expression == len(contract.EXPRESSION_BY_INDEX) - 1


def test_setting_updates_device_state() -> None:
    client, sim = _client()
    r = client.get("/setting", params={"volume": "200", "speaker": "10", "led": "off"})
    assert r.status_code == 200
    assert r.text == "OK"
    assert sim.volume == 200
    assert sim.speaker == 10
    assert sim.led is False


def test_role_set_then_get() -> None:
    client, sim = _client()
    r = client.post("/role_set", data={"role": "あなたは猫です"})
    assert r.status_code == 200
    assert sim.role == "あなたは猫です"

    r = client.get("/role_get")
    assert r.status_code == 200
    assert "あなたは猫です" in r.text


def test_chat_echoes_and_speaks() -> None:
    client, sim = _client()
    r = client.get("/chat", params={"text": "hi"})
    assert r.status_code == 200
    assert "hi" in r.text
    assert sim.speech_text == "hi"


def test_chat_uses_injected_llm_backend() -> None:
    sim = SimLoop(_noop)
    sim.set_role("猫")
    seen: dict[str, str] = {}

    async def fake_backend(text: str, role: str) -> str:
        seen["text"] = text
        seen["role"] = role
        return "にゃーん"

    client = TestClient(create_compat_app(sim, chat_backend=fake_backend))
    r = client.get("/chat", params={"text": "元気?"})
    assert r.status_code == 200
    assert "にゃーん" in r.text
    assert sim.speech_text == "にゃーん"
    assert seen == {"text": "元気?", "role": "猫"}


def test_chat_falls_back_to_echo_on_llm_error() -> None:
    sim = SimLoop(_noop)

    async def broken_backend(text: str, role: str) -> str:
        raise RuntimeError("boom")

    client = TestClient(create_compat_app(sim, chat_backend=broken_backend))
    r = client.get("/chat", params={"text": "hello"})
    assert r.status_code == 200  # never 500
    assert "hello" in r.text
    assert sim.speech_text == "hello"


def test_apikey_set_stores_keys() -> None:
    client, sim = _client()
    r = client.post("/apikey_set", data={"openai": "sk-x", "voicevox": "", "stt": "g"})
    assert r.status_code == 200
    assert sim.api_keys.get("openai") == "sk-x"
    assert sim.api_keys.get("stt") == "g"
    assert "voicevox" not in sim.api_keys  # empty values are dropped


def test_not_found_is_plain_text() -> None:
    client, _sim = _client()
    r = client.get("/does-not-exist")
    assert r.status_code == 404
    assert "File Not Found" in r.text
