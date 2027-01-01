"""Tests for the AI_StackChan2-compatible HTTP layer (web/compat.py)."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from virtual_time import run

from stackchan_sim.web import contract, conversation
from stackchan_sim.web.ai import llm_openai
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
    assert "hello from stackchan simulator!" in r.text  # only --like-device hides it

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


def test_very_long_numbers_are_answered() -> None:
    client, sim = _client()
    client.get("/face", params={"expression": "2"})
    many = "9" * 5000
    for path in ("/face?expression=", "/setting?volume=", "/setting?speaker=", "/speech?voice="):
        answer = client.get(path + many)
        assert (answer.status_code, answer.text) == (200, "OK"), path
        if "volume" in path:
            assert sim.volume == 255
        if "speaker" in path:
            assert sim.speaker == 60
    assert sim.expression == 1  # that of the speech


def test_the_volume_can_be_nothing() -> None:
    client, sim = _client()
    for value, volume in (("0", 0), ("200", 200), ("loud", 0), ("", 180)):
        client.get("/setting", params={"volume": value})
        assert sim.volume == volume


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
    client.put("/face?expression=1", content="x")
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
    assert sim.speaker == sim.voice == 10  # one voice, used by the next utterance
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


def test_chat_sends_role_and_history() -> None:
    sim = SimLoop(_noop)
    sim.set_role("猫")
    seen: list[list[dict]] = []
    faces: list[tuple[str, str]] = []

    async def fake_backend(messages: list[dict]) -> str:
        seen.append(messages)
        faces.append((contract.EXPRESSION_BY_INDEX[sim.expression], sim.speech_text))
        return "にゃー\nん"

    client = TestClient(create_compat_app(sim, chat_backend=fake_backend))
    r = client.get("/chat", params={"text": "元気?"})
    assert r.status_code == 200
    assert "にゃー ん" in r.text  # newlines become spaces
    assert sim.speech_text == "にゃー ん"
    assert faces == [("doubt", "考え中…")]
    assert seen[0] == [
        {"role": "user", "content": ""},  # as the device sends it
        {"role": "system", "content": "猫"},
        {"role": "user", "content": "元気?"},
    ]

    for i in range(8):
        client.get("/chat", params={"text": str(i)})
    assert seen[1][2:] == [
        {"role": "user", "content": "元気?"},
        {"role": "assistant", "content": "にゃー ん"},
        {"role": "user", "content": "0"},
    ]
    assert len(seen[-1]) == 2 + 9  # empty message, role, 4 past turns, question
    # /role_get reports the latest request; /role_set forgets the conversation.
    assert _pre_json(client.get("/role_get").text)["messages"] == seen[-1]
    client.post("/role_set", content="犬".encode(), headers={"Content-Type": "text/plain"})
    client.get("/chat", params={"text": "はじめまして"})
    assert [m["content"] for m in seen[-1]] == ["", "犬", "はじめまして"]


def test_chat_failure_uses_device_reply(monkeypatch) -> None:
    monkeypatch.setattr(conversation, "FAILURE_SECONDS", 0.0)
    sim = SimLoop(_noop)

    async def broken_backend(messages: list[dict]) -> str:
        raise RuntimeError("boom")

    client = TestClient(create_compat_app(sim, chat_backend=broken_backend))
    r = client.get("/chat", params={"text": "hello"})
    assert r.status_code == 200  # never 500
    assert "わかりません" in r.text
    assert sim.speech_text == "わかりません"


def test_a_failure_is_shown_for_a_second_before_it_is_spoken() -> None:
    async def broken_backend(_messages: list[dict]) -> str:
        raise RuntimeError("boom")

    async def scenario() -> float:
        now = asyncio.get_running_loop().time
        start = now()
        await conversation.converse(SimLoop(_noop), broken_backend, "hello")
        return now() - start

    assert run(scenario()) == pytest.approx(1.0, abs=0.05)


def test_chat_tells_an_unreadable_answer_from_a_failure(monkeypatch) -> None:
    monkeypatch.setattr(conversation, "FAILURE_SECONDS", 0.0)
    sim = SimLoop(_noop)

    async def not_json(messages: list[dict]) -> str:
        return json.loads("<html>")

    client = TestClient(create_compat_app(sim, chat_backend=not_json))
    assert "エラーです" in client.get("/chat", params={"text": "hello"}).text
    assert sim.speech_text == "エラーです"


def test_role_that_does_not_fit_into_the_device_is_null() -> None:
    sim = SimLoop(_noop)
    client = TestClient(create_compat_app(sim))

    def role(text: str) -> str | None:
        return _pre_json(client.post("/role_set", content=text).text)["messages"][1]["content"]

    # 10240 bytes less 3 * 16 + 45 for the request, 2 * 48 for the messages and 2 ends.
    longest = "a" * (10240 - 93 - 96 - 2)
    assert role(longest) == longest
    assert role(longest + "a") is None
    assert role("短い") == "短い"


def test_a_question_that_does_not_fit_into_the_device_is_null() -> None:
    asked = []

    async def answer(messages: list[dict]) -> str:
        asked.append(messages[-1]["content"])
        return "はい"

    client = TestClient(create_compat_app(SimLoop(_noop), chat_backend=answer))
    # As above, but with only the empty first message before it.
    longest = "a" * (10240 - 93 - 96 - 2)
    for text in (longest, longest + "a"):
        client.post("/role_set")  # forgets the talk
        assert client.post("/chat", data={"text": text}).status_code == 200
    client.post("/role_set")
    client.get("/chat", params={"text": "短い"})
    assert asked == [longest, None, "短い"]


def test_nothing_to_say_or_to_ask() -> None:
    client, sim = _client()
    assert client.get("/speech").text == "OK"
    assert sim.speaking and sim.expression == contract.EXPRESSION_BY_INDEX.index("happy")
    client, sim = _client()
    assert client.get("/chat").text.endswith("<body></body>")
    assert not sim.speaking
    assert sim.chat_history == [
        {"role": "user", "content": ""}, {"role": "assistant", "content": ""}
    ]


def test_keys_in_another_form_than_the_page_sends() -> None:
    client, sim = _client()
    client.post("/apikey_set", data={"openai": "a", "voicevox": "b", "sttapikey": "c"})
    client.post("/apikey_set")  # without a body the device takes the one before
    assert set(sim.api_keys.values()) == {"a", "b", "c"}
    assert client.post("/apikey_set", json={"openai": "a"}).text == "OK"
    assert set(sim.api_keys.values()) == {""}


def test_paths_are_exact() -> None:
    client, _sim = _client()
    assert client.get("/face/", follow_redirects=False).status_code == 404


def test_answer_without_text_is_silent() -> None:
    sim = SimLoop(_noop)

    async def no_text(_messages: list[dict]) -> None:
        return None

    client = TestClient(create_compat_app(sim, chat_backend=no_text))
    assert client.get("/chat", params={"text": "元気?"}).text.endswith("<body></body>")
    assert (sim.speaking, sim.speech_text, sim.expression) == (False, "", 0)
    assert sim.chat_history[-1] == {"role": "assistant", "content": ""}


def test_requests_wait_for_speech_to_end() -> None:
    async def scenario() -> None:
        sim = SimLoop(_noop)
        loop_task = asyncio.create_task(sim.run())
        await asyncio.sleep(0)  # let the loop start
        transport = httpx.ASGITransport(app=create_compat_app(sim))
        async with httpx.AsyncClient(transport=transport, base_url="http://d") as client:
            assert (await client.get("/speech", params={"say": "やあ"})).text == "OK"
            assert sim.speaking
            assert sim.expression == 1  # happy while speaking
            await client.get("/face", params={"expression": "5"})
            assert not sim.speaking
            assert sim.expression == 5  # applied after the return to neutral
        loop_task.cancel()

    run(scenario())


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


def test_text_of_a_request_is_returned_as_it_is_but_cannot_run() -> None:
    client, _sim = _client()
    script = "<script>alert(1)</script>"
    for path, name in (("/does-not-exist", "a"), ("/chat", "text")):
        r = client.get(path, params={name: script})
        assert script in r.text
        assert r.headers["content-security-policy"] == "sandbox"


def test_arguments_are_read_like_the_device_does() -> None:
    client, sim = _client()
    client.get("/speech?say=a%26voice%3D7&voice")  # decoded before it is split
    assert (sim.speech_text, sim.voice) == ("a", 7)
    sim.speaking = False
    client.post("/speech")  # without a body, those of the previous request stay
    assert sim.speech_text == "a"
    sim.speaking = False
    client.post("/speech?say=url", files={"say": (None, "\r\n一\r\n\r\n二")})
    assert sim.speech_text == "一\n\n二"  # the form comes first
    r = client.request("HEAD", "/face?expression=3")
    assert sim.expression == 3 and r.headers["connection"] == "close"
    body = client.request("OPTIONS", "/a%20b?x&y=%E7%8C%AB+1&z=").text
    assert "URI: /a%20b\nMethod: POST\nArguments: 2\n y: 猫 1\n z: \n" in body
    quoted = 'multipart/form-data; boundary="b"'
    form = b'--b\r\nContent-Disposition: form-data; name="say"\r\n\r\nx\r\n--b--\r\n'
    r = client.post("/speech", content=form, headers={"Content-Type": quoted})
    assert r.status_code == 400  # only a real server can close the connection


def test_a_file_in_a_form_is_not_an_argument() -> None:
    client, _sim = _client()
    files = {"f": ("a.txt", b"1\r\n2"), "g": (None, "3")}
    assert "Arguments: 1\n g: 3\n" in client.post("/none", files=files).text


def test_an_answer_with_half_a_surrogate_pair_is_sent() -> None:
    async def backend(_messages: list[dict]) -> str:
        return "a\ud83d"

    r = TestClient(create_compat_app(SimLoop(_noop), backend)).get("/chat?text=x")
    assert r.status_code == 200 and "<body>a?</body>" in r.text


def _new_like_device(monkeypatch, backend=None) -> tuple[TestClient, SimLoop]:
    monkeypatch.setattr(conversation, "FAILURE_SECONDS", 0.0)
    sim = SimLoop(_noop)
    sim.like_device = True
    return TestClient(create_compat_app(sim, backend)), sim


def test_like_device_needs_a_role_to_answer(monkeypatch) -> None:
    async def backend(messages: list[dict]) -> str:
        return "はい"

    client, _sim = _new_like_device(monkeypatch, backend)
    assert _pre_json(client.get("/role_get").text)["messages"] == [{"role": "user", "content": ""}]
    assert "<body>わかりません</body>" in client.get("/chat", params={"text": "a"}).text
    assert "<pre>null</pre>" in client.get("/role_get").text
    client.post("/role_set", content=b"")  # an empty one is enough
    assert "<body>はい</body>" in client.get("/chat", params={"text": "a"}).text


def test_like_device_greets_as_the_device(monkeypatch) -> None:
    client, _sim = _new_like_device(monkeypatch)
    assert "hello from m5stack!" in client.get("/").text


def test_like_device_shows_no_bubble_with_speech(monkeypatch) -> None:
    client, sim = _new_like_device(monkeypatch)
    client.get("/speech", params={"say": "こんにちは"})
    assert (sim.speech_text, sim.last_speech, sim.speaking) == ("", "こんにちは", True)
    # Without an LLM too, what was shown before the answer goes away.
    sim.speaking = False
    client.post("/role_set", content=b"")
    sim.show_face("happy", "わかりました")
    client.get("/chat", params={"text": "a"})
    assert (sim.speech_text, sim.speaking) == ("", True)

    product = SimLoop(_noop, profile="m5stack")
    product.like_device = True
    product.speak("こんにちは")
    assert product.speech_text == "こんにちは"


def test_like_device_uses_the_key_it_was_given(monkeypatch) -> None:
    requests: list[tuple[str | None, bytes]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append((request.headers.get("authorization"), request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "はい"}}]})

    client_class = httpx.AsyncClient
    monkeypatch.setattr(
        llm_openai.httpx,
        "AsyncClient",
        lambda **_: client_class(transport=httpx.MockTransport(answer)),
    )
    backend = llm_openai.OpenAICompatChat("http://llm", "configured", "m")
    client, sim = _new_like_device(monkeypatch, backend)
    client.get("/chat", params={"text": "a"})
    assert requests == [("Bearer configured", b"null")]

    client.post("/role_set", content=b"")
    for keys in ({"openai": "sk-new"}, {"voicevox": "v"}):  # the latter clears it
        client.post("/apikey_set", data=keys)
        client.get("/chat", params={"text": "a"})
    assert [key for key, _ in requests[1:]] == ["Bearer sk-new", "Bearer"]
    assert "sk-new" not in str(sim.traffic.entries)

    sim.like_device = False
    client.get("/chat", params={"text": "a"})
    assert requests[-1][0] == "Bearer configured"


def test_the_settings_pages_send_what_the_device_reads() -> None:
    client, sim = _client()
    page = client.get("/apikey")
    assert page.status_code == 200 and page.headers["content-type"] == "text/html"
    for name in ("openai", "voicevox", "sttapikey"):
        assert f'name="{name}"' in page.text
    assert '"/apikey_set"' in page.text and "if (input.value)" in page.text
    page = client.post("/role").text  # any method
    # As text: the device reads nothing else.
    assert '"/role_set"' in page and '"Content-Type": "text/plain;charset=UTF-8"' in page
    assert client.get("/apikey_set").status_code == 404
    assert client.post("/apikey_set", files={"openai": (None, "a"), "sttapikey": (None, "b")}).text == "OK"
    assert sim.api_keys == {"openai": "a", "voicevox": "", "sttapikey": "b"}


def test_a_setting_that_is_not_named_stays_but_for_the_volume() -> None:
    client, sim = _client()
    client.get("/setting", params={"speaker": 5, "led": "off", "volume": 3})
    assert (sim.volume, sim.speaker, sim.led) == (3, 5, False)
    client.get("/setting")
    assert (sim.volume, sim.speaker, sim.led) == (180, 5, False)
    client.get("/setting", params={"speaker": 61, "led": "on", "volume": 256})
    assert (sim.volume, sim.speaker, sim.led) == (255, 60, True)
    client.get("/setting")
    assert sim.led
    client.get("/setting", params={"speaker": -1, "led": "ON", "volume": -1})
    assert (sim.volume, sim.speaker, sim.led) == (255, 60, False)


def test_a_voice_can_be_named_with_speech_and_chat() -> None:
    client, sim = _client()
    client.get("/speech", params={"say": "a", "voice": "7"})
    client.get("/speech", params={"say": "a", "voice": ""})
    assert sim.voice == 7
    page = client.get("/chat", params={"text": "a", "voice": "8"})
    assert sim.voice == 8
    assert page.headers["content-security-policy"] == "sandbox"
    client.get("/chat", params={"text": "a"})
    assert sim.voice == 8


def test_the_request_document_is_shown_as_the_device_writes_it() -> None:
    client, _sim = _client()
    page = client.get("/role_get")
    body = page.text.partition("<pre>")[2].partition("</pre>")[0]
    assert body.startswith('{\r\n  "model": "gpt-4o-mini",\r\n  "messages": [')
    assert json.loads(body)["messages"] == conversation.FIRST_MESSAGES
    page = client.post("/role_set", content="先生です", headers={"Content-Type": "text/plain"})
    assert page.text.startswith("<html><body><pre>{") and "先生です" in page.text
    assert page.headers["content-security-policy"] == "sandbox"
    answer = client.get("/role_get")
    assert "先生です" in answer.text and answer.headers["content-security-policy"] == "sandbox"


def test_without_a_backend_that_of_the_environment_answers(monkeypatch) -> None:
    async def answer(_messages) -> str:
        return "環境から"

    monkeypatch.setattr("stackchan_sim.web.llm.from_env", lambda: answer)
    client, sim = _client()
    assert "環境から" in client.get("/chat", params={"text": "a"}).text
    assert sim.last_speech == "環境から"
