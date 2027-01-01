"""What the browser tests have to know of the server, as JSON on the standard output.

    uv run python tests/web/facts.py
"""

import json
import sys
from pathlib import Path

import mujoco

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from stackchan_sim import params  # noqa: E402
from stackchan_sim.robot import StackchanRobot  # noqa: E402
from stackchan_sim.web import contract, traffic  # noqa: E402
from stackchan_sim.web.ai_stackchan_ex import config  # noqa: E402
from stackchan_sim.web.device_memory import DeviceMemory  # noqa: E402

FROM_CLIENT = contract.__doc__.split("Server -> client messages")[0]


def poses() -> list[dict]:
    """Where MuJoCo puts the head of each profile, for the 3D view to do the same."""
    found = []
    for profile, spec in params.MASS_PROFILES.items():
        robot = StackchanRobot(profile)
        head = mujoco.mj_name2id(robot.model, mujoco.mjtObj.mjOBJ_BODY, "head")
        lim = spec.limits
        for pan, tilt in ((0.0, lim.tilt_min), (0.7, 0.4), (lim.pan_min, lim.tilt_max)):
            robot.reset(pan, tilt)
            found.append({
                "profile": profile, "pan": pan, "tilt": tilt,
                "position": robot.data.xpos[head].tolist(),
                "rotation": robot.data.xmat[head].tolist(),  # row by row
                "gaze": robot.gaze_direction().tolist(),
            })
    return found


def ex_config() -> dict:
    """An answer to ``GET /config`` in which everything differs from its default."""
    settings = config.Config(DeviceMemory(None))
    settings.save({
        "sec": {"wifi": {"ssid": "s", "password": "p"},
                "apikey": {"aiservice": "a", "tts": "t", "stt": "u"}},
        "basic": {"servo": {name: {"x": 10 + i, "y": 20 + i} for i, name in enumerate(
                      ("pin", "offset", "center", "lower_limit", "upper_limit"))},
                  "takao_base": True, "servo_type": "M5_SCS"},
        "ex": {"llm": {"type": config.LLM_GEMINI, "enableMemory": True, "mcpServers": [
            {"name": f"n{i}", "url": f"h{i}", "port": 100 + i, "disabled": i % 2 == 0}
            for i in range(config.MAX_MCP_SERVERS)
        ]}},
    })
    return settings.document()


def facts() -> dict:
    limits = params.LIMITS
    return {
        "model": contract.model_metadata(),
        "poses": poses(),
        "sounds": contract.SOUNDS,
        "client_types": [
            value for name, value in vars(contract).items()
            if name.startswith("MSG_") and f'"type": "{value}"' in FROM_CLIENT
        ],
        "areas": sorted({
            *contract.SCREEN_AREAS, *contract.REMOTE_AREAS,
            *(area for page in (*contract.EX_AREAS.values(), *contract.EX_LIVE_AREAS.values())
              for area in page),
            contract.AREA_NEXT_PAGE, contract.AREA_PREVIOUS_PAGE,
        }),
        "conversations": [
            value for name, value in vars(contract).items() if name.startswith("CONVERSATION_")
        ],
        "channels": [
            value for name, value in vars(traffic).items() if name.startswith("CHANNEL_")
        ],
        "traffic_capacity": traffic.CAPACITY,
        "ex_config": ex_config(),
        "state": contract.state_frame(
            mode="manual", servo=params.DEFAULT_SERVO, profile=params.DEFAULT_PROFILE,
            firmware=contract.FIRMWARES[0], page=None, page_turn=0, panel="", kp=3.0, kv=0.05,
            rec_state=contract.REC_IDLE, rec_len=0, listening=False, recording=False,
            monologue=False, head_fixed=False, brightness=100, video_shown=False,
            preview_shown=False, call=None, toast="", setup_id=None, laser=False,
            conversation=None, battery_level=100, battery_charging=False, speech_fails=False,
        ),
        "telemetry": contract.telemetry_frame(
            t=0.0, pan=0.0, tilt=0.5, pan_vel=0.0, tilt_vel=0.0, pan_torque=0.0,
            tilt_torque=0.0, stall=0.225, manual=(0.0, limits.tilt_max / 2), gaze=(0.3, 0.0, 0.1),
        ),
    }


if __name__ == "__main__":
    print(json.dumps(facts()))
