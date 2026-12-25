"""Tests for the AI_StackChan2-compatible HTTP layer (web/compat.py)."""

from __future__ import annotations

import json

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


def test_face_out_of_range_keeps_expression() -> None:
    client, sim = _client()
    sim.set_expression(2)
    for value in ("99", "-1"):
        r = client.get("/face", params={"expression": value})
        assert (r.status_code, r.text) == (200, "OK")
        assert sim.expression == 2


def test_face_without_a_number_is_neutral() -> None:
    client, sim = _client()
    for params in ({}, {"expression": "abc"}):
        sim.set_expression(2)
        client.get("/face", params=params)
        assert sim.expression == contract.EXPRESSION_NEUTRAL


def test_any_method_and_body_arguments() -> None:
    client, sim = _client()
    assert client.post("/speech", data={"say": "フォーム"}).text == "OK"
    assert sim.speech_text == "フォーム"
    r = client.post("/speech", files={"say": (None, "マルチパート")})
    assert r.text == "OK"
    assert sim.speech_text == "マルチパート"
    client.put("/face?expression=1")
    assert sim.expression == 1


def test_content_types_have_no_charset() -> None:
    client, _sim = _client()
    assert client.get("/face").headers["content-type"] == "text/plain"
    assert client.get("/role_get").headers["content-type"] == "text/html"


def test_setting_updates_device_state() -> None:
    client, sim = _client()
    r = client.get("/setting", params={"volume": "200", "speaker": "10", "led": "off"})
    assert r.status_code == 200
    assert r.text == "OK"
    assert sim.volume == 200
    assert sim.speaker == 10
    assert sim.led is False


def test_setting_defaults_and_caps() -> None:
    client, sim = _client()
    client.get("/setting", params={"volume": "100", "speaker": "10", "led": "on"})
    # Omitting volume resets it to 180; speaker and led are left alone.
    client.get("/setting", params={"led": "off"})
    assert (sim.volume, sim.speaker, sim.led) == (180, 10, False)
    client.get("/setting", params={"volume": "999", "speaker": "99"})
    assert (sim.volume, sim.speaker) == (255, 60)
    client.get("/setting", params={"volume": "-1", "speaker": "-1"})
    assert (sim.volume, sim.speaker) == (255, 60)


def _pre_json(text: str) -> dict:
    return json.loads(text.split("<pre>")[1].split("</pre>")[0])


def test_role_set_reads_raw_body() -> None:
    client, sim = _client()
    role = 'あなたは"猫"です'
    r = client.post(
        "/role_set", content=role.encode(), headers={"Content-Type": "text/plain"}
    )
    assert r.status_code == 200
    assert sim.role == role
    expected = {
        "model": "gpt-4o-mini",
        "messages": [
            {"role": "user", "content": ""},
            {"role": "system", "content": role},
        ],
    }
    assert _pre_json(r.text) == expected
    assert _pre_json(client.get("/role_get").text) == expected


def test_role_set_form_or_empty_body_clears_role() -> None:
    client, sim = _client()
    for kwargs in ({"data": {"role": "犬"}}, {}):
        sim.set_role("猫")
        r = client.post("/role_set", **kwargs)
        assert sim.role == ""
        assert _pre_json(r.text)["messages"] == [{"role": "user", "content": ""}]


def test_post_only_routes_are_not_found_for_get() -> None:
    client, sim = _client()
    sim.set_role("猫")
    assert client.get("/role_set").status_code == 404
    assert client.get("/apikey_set").status_code == 404
    assert sim.role == "猫"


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


def test_apikey_set_replaces_all_keys() -> None:
    client, sim = _client()
    r = client.post("/apikey_set", data={"openai": "sk-x", "sttapikey": "g"})
    assert (r.status_code, r.text) == (200, "OK")
    assert sim.api_keys == {"openai": "sk-x", "voicevox": "", "sttapikey": "g"}
    # The device page sends multipart; keys left out are cleared.
    client.post("/apikey_set", files={"voicevox": (None, "v")})
    assert sim.api_keys == {"openai": "", "voicevox": "v", "sttapikey": ""}


def test_not_found_echoes_request() -> None:
    client, _sim = _client()
    r = client.get("/does-not-exist", params={"a": "1"})
    assert r.status_code == 404
    assert r.headers["content-type"] == "text/html"
    assert (
        "File Not Found\n\nURI: /does-not-exist\nMethod: GET\nArguments: 1\n a: 1\n"
        in r.text
    )
