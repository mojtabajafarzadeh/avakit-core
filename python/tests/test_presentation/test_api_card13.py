"""Card 13 host tests: optional audio reference input (voice cloning) in manifests.

An engine manifest may declare an audio input as OPTIONAL:
  "accepts": [{"type": "text"}, {"type": "audio", "rate": 24000, "channels": 1, "optional": true}]
Such an input:
- never makes the engine a target for audio Artifacts ("ارسال به…"),
- is only accepted when the request carries it (the engine validates its own params),
- is decoded at the optional input's declared rate and capped to 5 seconds.
Tests use the echo engine copy so they run fast without real models.
"""
import io
import json
import shutil
import struct
import time
import wave

import pytest
from fastapi.testclient import TestClient

from avakit.config import Settings
from avakit.main import create_app

TOKEN = "test-token-card13"
H = {"X-Avakit-Token": TOKEN}


def _wav_bytes(seconds: float, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    w = wave.open(buf, "wb")
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(rate)
    w.writeframes(struct.pack(f"<{int(seconds * rate)}h", *([1000] * int(seconds * rate))))
    w.close()
    return buf.getvalue()


def _upload_wav(c: TestClient, data: bytes) -> dict:
    r = c.post(
        "/api/uploads",
        files={"file": ("ref.wav", data, "audio/wav")},
        data={"mime": "audio/wav"},
    )
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture()
def client(tmp_path, echo_engine_dir):
    data_dir = tmp_path / "data"
    dst = data_dir / "engines" / "echo"
    dst.parent.mkdir(parents=True)
    shutil.copytree(echo_engine_dir, dst)
    # Declare an optional 24 kHz audio reference input (like pokka's voice cloning).
    m = json.loads((dst / "engine.json").read_text(encoding="utf-8"))
    m["accepts"] = [
        {"type": "text"},
        {"type": "audio", "rate": 24000, "channels": 1, "optional": True},
    ]
    (dst / "engine.json").write_text(json.dumps(m), encoding="utf-8")
    app = create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)
    with TestClient(app, base_url="http://localhost:8765", headers=H) as c:
        yield c


def _wait_job(c, jid, timeout_s=30.0):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("done", "error", "cancelled"):
            return j
        time.sleep(0.02)
    raise AssertionError(f"job {jid} did not finish")


def test_optional_audio_input_is_not_an_artifact_target(tmp_path, echo_engine_dir, client):
    """An optional audio reference input does not make the engine a target for audio Artifacts,
    while a normal text Artifact still targets it."""
    # text artifact from echo itself
    r = client.post(
        "/api/jobs",
        json={
            "engine_id": "echo",
            "model_dir": "/tmp",
            "inputs": [{"type": "text", "text": "سلام"}],
        },
    )
    job = _wait_job(client, r.json()["id"])
    assert job["status"] == "done"
    text_aid = job["artifact_id"]
    r = client.get(f"/api/artifact-targets/{text_aid}")
    assert [t["id"] for t in r.json()["targets"]] == ["echo"]

    # create an audio Artifact directly in the store (echo only produces text artifacts)
    from avakit.domain.artifact import ArtifactKind

    state = client.app.state.avakit
    audio_art = state.artifacts.create(
        ArtifactKind.AUDIO,
        {"mime": "audio/wav", "sample_rate": 16000},
        data=_wav_bytes(1.0),
        ext="wav",
        engine_id="echo",
        mime="audio/wav",
    )
    targets = [t["id"] for t in client.get(f"/api/artifact-targets/{audio_art.id}").json()["targets"]]
    assert targets == []  # optional audio is not a required accept
    targets = [t["id"] for t in client.get(f"/api/artifact-targets/{text_aid}").json()["targets"]]
    assert targets == ["echo"]


def test_job_accepts_optional_audio_reference(client):
    up = _upload_wav(client, _wav_bytes(1.0))
    r = client.post(
        "/api/jobs",
        json={
            "engine_id": "echo",
            "model_dir": "/tmp",
            "params": {"mode": "echo"},
            "inputs": [
                {"type": "audio", "upload_id": up["id"]},
                {"type": "text", "text": "سلام"},
            ],
        },
    )
    assert r.status_code == 200, r.text
    job = _wait_job(client, r.json()["id"])
    assert job["status"] == "done", job
    assert job["text"] == "سلام"
    # audio reference was decoded at the optional input's declared rate (24 kHz) and sent in
    # <= 100 ms frames (docs/protocol.md §3.1): 1 s @ 24 kHz = 10 x 2400 samples
    assert job["result"]["meta"]["audio_frames"] == 10
    assert job["result"]["meta"]["audio_samples"] == 24000


def test_optional_audio_reference_is_capped_to_five_seconds(client, tmp_path):
    wav = tmp_path / "long.wav"
    wav.write_bytes(_wav_bytes(6.0))
    r = client.post(
        "/api/jobs",
        json={
            "engine_id": "echo",
            "model_dir": "/tmp",
            "params": {"mode": "echo"},
            "inputs": [
                {"type": "audio", "path": str(wav)},
                {"type": "text", "text": "سلام"},
            ],
        },
    )
    assert r.status_code == 200, r.text
    job = _wait_job(client, r.json()["id"])
    assert job["status"] == "error", job
    assert job["error_code"] == "resource_exhausted"
    assert "5" in job["error_message"]


def test_engine_without_optional_audio_rejects_audio_input(tmp_path, echo_engine_dir):
    data_dir = tmp_path / "data"
    dst = data_dir / "engines" / "echo"
    dst.parent.mkdir(parents=True)
    shutil.copytree(echo_engine_dir, dst)
    m = json.loads((dst / "engine.json").read_text(encoding="utf-8"))
    m["accepts"] = [{"type": "text"}]
    (dst / "engine.json").write_text(json.dumps(m), encoding="utf-8")
    app = create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)
    wav = tmp_path / "clip.wav"
    wav.write_bytes(_wav_bytes(0.5))
    with TestClient(app, base_url="http://localhost:8765", headers=H) as c:
        r = c.post(
            "/api/jobs",
            json={
                "engine_id": "echo",
                "model_dir": "/tmp",
                "inputs": [
                    {"type": "audio", "path": str(wav)},
                    {"type": "text", "text": "سلام"},
                ],
            },
        )
        assert r.status_code == 200, r.text
        job = _wait_job(c, r.json()["id"])
        assert job["status"] == "error", job
        assert job["error_code"] == "invalid_input"
