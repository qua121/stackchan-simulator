"""Tests for the web dashboard backend (FastAPI + sim loop)."""

from __future__ import annotations

import math

from fastapi.testclient import TestClient

from stackchan_sim import params
from stackchan_sim.web import contract
from stackchan_sim.web.server import app


def test_healthz() -> None:
    with TestClient(app) as client:
        r = client.get("/healthz")
        assert r.status_code == 200
        assert r.json() == {"ok": True}


def test_api_model() -> None:
    with TestClient(app) as client:
        r = client.get("/api/model")
        assert r.status_code == 200
        data = r.json()

        limits = data["limits"]
        assert math.isclose(limits["tilt_min"], math.radians(5.0), rel_tol=1e-6)
        assert math.isclose(limits["tilt_max"], math.radians(85.0), rel_tol=1e-6)

        scs = data["servos"]["SCS0009"]
        assert math.isclose(scs["stall_torque_Nm"], 2.3 * params.KGFCM_TO_NM, rel_tol=1e-6)

        assert set(data["profiles"]) >= {"report", "rt", "cad"}
        assert data["default_servo"] == "SCS0009"
        assert data["default_profile"] == params.DEFAULT_PROFILE


def test_every_shape_is_complete_and_its_meshes_are_served() -> None:
    with TestClient(app) as client:
        profiles = client.get("/api/model").json()["profiles"]
        for profile in profiles.values():
            shape = profile["shape"]
            links = shape["links"]
            for part in shape["base"] + links["pan"]["parts"] + links["tilt"]["parts"]:
                assert set(part) == {"mesh", "pos", "quat"}
                assert client.get(f"/meshes/{part['mesh']}").status_code == 200
        assert profiles["report"]["shape"]["screen"] is None
        product = profiles["m5stack"]["shape"]
        assert set(product["screen"]) == {"pos", "size", "glass"}
        assert [bar["pos"][0] > 0 for bar in product["light_bars"]] == [True, False]


def test_meshes_ok() -> None:
    with TestClient(app) as client:
        r = client.get("/meshes/feet_SCS0009.stl")
        assert r.status_code == 200
        assert len(r.content) > 0


def test_meshes_traversal_and_missing() -> None:
    with TestClient(app) as client:
        assert client.get("/meshes/bogus.stl").status_code == 404
        # Path traversal attempts must not escape the mesh dir.
        assert client.get("/meshes/..%2f..%2fparams.py").status_code == 404
        assert client.get("/meshes/notanstl.txt").status_code == 404


def test_recording_csv_header() -> None:
    with TestClient(app) as client:
        r = client.get("/api/recording.csv")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/csv")
        header = r.text.splitlines()[0]
        assert header == ",".join(contract.TELEMETRY_FIELDS)


def test_websocket_state_and_telemetry() -> None:
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            first = ws.receive_json()
            assert first["type"] == contract.MSG_STATE
            assert first["mode"] == contract.MODE_MANUAL

            # A telemetry frame should arrive from the running sim loop.
            telem = None
            for _ in range(120):
                msg = ws.receive_json()
                if msg["type"] == contract.MSG_TELEMETRY:
                    telem = msg
                    break
            assert telem is not None
            assert "pan" in telem and "stall" in telem

            # Switching mode should trigger a state frame, no error.
            ws.send_json({"type": contract.MSG_SET_MODE, "mode": contract.MODE_GAZE})
            saw_gaze_state = False
            for _ in range(120):
                msg = ws.receive_json()
                assert msg["type"] != contract.MSG_ERROR
                if msg["type"] == contract.MSG_STATE and msg["mode"] == contract.MODE_GAZE:
                    saw_gaze_state = True
                    break
            assert saw_gaze_state


def test_user_utterance_drives_speech() -> None:
    # mic->STT result with no LLM configured falls back to echo and "speaks".
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()  # initial state
            ws.send_json({"type": contract.MSG_USER_UTTERANCE, "text": "やあ"})
            spoke = False
            for _ in range(180):
                msg = ws.receive_json()
                assert msg["type"] != contract.MSG_ERROR
                if msg.get("type") == contract.MSG_TELEMETRY and msg.get("speech_text") == "やあ":
                    spoke = True
                    break
            assert spoke


def test_websocket_unknown_message_errors_gracefully() -> None:
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()  # initial state
            ws.send_json({"type": "nonsense"})
            for _ in range(120):
                msg = ws.receive_json()
                if msg["type"] == contract.MSG_ERROR:
                    break
            else:
                raise AssertionError("expected an error frame")
