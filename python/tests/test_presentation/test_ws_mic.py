"""Tests for /ws/mic (browser microphone streaming into a live job) with the real echo engine."""
import json
import shutil
import struct

import pytest
from fastapi.testclient import TestClient

from avakit.config import Settings
from avakit.main import create_app

TOKEN = "test-token-mic"


@pytest.fixture()
def app(tmp_path, echo_engine_dir):
    data_dir = tmp_path / "data"
    (data_dir / "engines").mkdir(parents=True)
    shutil.copytree(echo_engine_dir, data_dir / "engines" / "echo")
    return create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)


@pytest.fixture()
def client(app):
    with TestClient(app, base_url="http://localhost:8765", headers={"X-Avakit-Token": TOKEN}) as c:
        yield c


def _pcm(n_samples: int) -> bytes:
    return struct.pack(f"<{n_samples}f", *([0.1] * n_samples))


def test_mic_requires_token(client):
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/mic") as ws:
            ws.receive_text()


def test_mic_stream_transcribes_with_echo(client):
    with client.websocket_connect(f"/ws/mic?token={TOKEN}") as ws:
        ws.send_text(json.dumps({
            "type": "start", "engine_id": "echo", "model_id": "echo", "model_dir": "/tmp",
            "params": {}, "rate": 16000,
        }))
        started = ws.receive_json()
        assert started["event"] == "mic://started", started
        assert started["rate"] == 16000

        # 3 binary PCM frames (1000 samples each) + end
        for _ in range(3):
            ws.send_bytes(_pcm(1000))
        ws.send_text(json.dumps({"type": "end"}))

        events = []
        terminal = None
        closed = None
        for _ in range(100):
            ev = ws.receive_json()
            events.append(ev)
            if ev.get("event") == "job://terminal":
                terminal = ev
            if ev.get("event") == "mic://closed":
                closed = ev
                break
        assert terminal is not None, events
        assert terminal["job"]["status"] == "done", terminal
        assert terminal["job"]["text"] == "audio_frames=3 audio_samples=3000 file_calls=0"
        assert closed is not None and closed["status"] == "done"
        assert closed["artifact_id"] is not None
        # terminal event was forwarded over the mic socket too
        assert any(e.get("event") == "job://started" for e in events)


def test_mic_cancel(client):
    with client.websocket_connect(f"/ws/mic?token={TOKEN}") as ws:
        ws.send_text(json.dumps({
            "type": "start", "engine_id": "echo", "model_id": "echo", "model_dir": "/tmp",
            "params": {"delay_ms": 200}, "rate": 16000,
        }))
        started = ws.receive_json()
        assert started["event"] == "mic://started"
        for _ in range(5):
            ws.send_bytes(_pcm(1600))
        ws.send_text(json.dumps({"type": "cancel"}))
        closed = None
        for _ in range(200):
            ev = ws.receive_json()
            if ev.get("event") == "mic://closed":
                closed = ev
                break
        assert closed is not None
        assert closed["status"] in ("cancelled", "done")


def test_mic_bad_first_message(client):
    with client.websocket_connect(f"/ws/mic?token={TOKEN}") as ws:
        ws.send_text(json.dumps({"type": "nope"}))
        ev = ws.receive_json()
        assert ev["event"] == "mic://error"
        assert ev["code"] == "invalid_request"


def test_mic_unknown_engine(client):
    with client.websocket_connect(f"/ws/mic?token={TOKEN}") as ws:
        ws.send_text(json.dumps({"type": "start", "engine_id": "nope"}))
        ev = ws.receive_json()
        assert ev["event"] == "mic://error"
        assert ev["code"] == "engine_not_found"


def test_mic_negotiates_engine_rate(client):
    """The host answers with the engine's manifest rate, not a client-chosen one."""
    with client.websocket_connect(f"/ws/mic?token={TOKEN}") as ws:
        ws.send_text(json.dumps({
            "type": "start", "engine_id": "echo", "model_id": "echo", "model_dir": "/tmp",
            "params": {}, "rate": 48000,
        }))
        started = ws.receive_json()
        assert started["event"] == "mic://started", started
        assert started["rate"] == 16000  # echo's manifest declares 16000 Hz audio


def test_mic_odd_pcm_length_rejected(client):
    with client.websocket_connect(f"/ws/mic?token={TOKEN}") as ws:
        ws.send_text(json.dumps({
            "type": "start", "engine_id": "echo", "model_id": "echo", "model_dir": "/tmp",
            "params": {}, "rate": 16000,
        }))
        assert ws.receive_json()["event"] == "mic://started"
        ws.send_bytes(b"123")  # 3 bytes: not a multiple of 4
        err = None
        for _ in range(50):
            ev = ws.receive_json()
            if ev.get("event") == "mic://error":
                err = ev
                break
        assert err is not None
        assert err["code"] == "invalid_input"
        ws.send_text(json.dumps({"type": "end"}))
        closed = None
        for _ in range(100):
            ev = ws.receive_json()
            if ev.get("event") == "mic://closed":
                closed = ev
                break
        assert closed is not None and closed["status"] == "done"
