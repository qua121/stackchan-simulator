"""Input from outside that must not stop the simulator; found by evaluation/fuzz_check.py."""

from __future__ import annotations

import json
import math

import pytest
from fastapi.testclient import TestClient
from virtual_time import run

from stackchan_sim.web import contract, m5stack_mcp
from stackchan_sim.web.m5stack_agent import AgentClient
from stackchan_sim.web.server import _dispatch, create_app
from stackchan_sim.web.simloop import SimLoop


async def _ignore(_message: dict) -> None:
    return None


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("message", [
    {"type": contract.MSG_HOLD_HEAD, "pan": 0.0, "tilt": 0.0},
    {"type": contract.MSG_SET_TARGET, "pan": 0.0, "tilt": 0.0},
    {"type": contract.MSG_SET_GAZE, "x": 0.0, "y": 0.0, "z": 0.0},
    {"type": contract.MSG_SET_GAINS, "kp": 1.0, "kv": 0.0},
])
def test_dashboard_takes_only_finite_numbers(message: dict, value: float) -> None:
    sim = SimLoop(_ignore, profile="m5stack")
    _dispatch(sim, message)
    for name in message.keys() - {"type"}:
        with pytest.raises(ValueError, match="finite"):
            _dispatch(sim, {**message, name: value})


@pytest.mark.parametrize("message_id", [r'"\ud800"', "NaN", "[" * 100_000], ids=["surrogate", "nan", "deep"])
def test_mcp_refuses_what_is_no_json(message_id: str) -> None:
    client = TestClient(create_app())
    body = f'{{"jsonrpc":"2.0","id":{message_id},"method":"tools/list"}}'
    assert client.post(m5stack_mcp.PATH, content=body).status_code == 400


def test_mcp_refuses_a_number_that_is_none_in_the_arguments() -> None:
    body = (
        '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":'
        '{"name":"self.audio_speaker.set_volume","arguments":{"volume":NaN}}}'
    )
    assert TestClient(create_app()).post(m5stack_mcp.PATH, content=body).status_code == 400


def test_hello_of_the_conversation_server_with_a_huge_rate() -> None:
    async def main() -> None:
        agent = AgentClient(SimLoop(_ignore, profile="m5stack"), "ws://127.0.0.1:1")
        audio = json.loads('{"sample_rate": 1e999, "frame_duration": 60}')
        await agent._on_hello({"transport": "websocket", "audio_params": audio})
        assert agent._hello

    run(main())
