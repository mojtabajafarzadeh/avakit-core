"""End-to-end host tests for Card 2 engines through FastAPI:
- OCR of a 2-page Persian PDF: host renders pages with pypdfium2 (200 DPI) and runs one engine job per page.
- Denoise of a noisy WAV: host decodes/resamples with ffmpeg and returns audio_out.
- Engine-job validation errors for audio/PDF/unsupported inputs.
"""
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from avakit.config import Settings
from avakit.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[4]
MODELS_DIR = Path(os.environ.get("AVAKIT_MODELS_DIR", str(Path.home() / "avakit-data" / "models")))
INPUTS_DIR = Path(os.environ.get("AVAKIT_TEST_INPUTS", str(Path.home() / "avakit-data" / "test-inputs")))
TOKEN = "test-token-card2"
H = {"X-Avakit-Token": TOKEN}

BINA_MODELS = MODELS_DIR / "bina" / "microscopy"
DPDFNET_MODELS = MODELS_DIR / "dpdfnet"


def _ensure_binary(pkg: str, binary: str) -> Path:
    env = dict(os.environ)
    env.setdefault("SHERPA_ONNX_ARCHIVE_DIR", str(Path.home() / "avakit-data" / "build" / "sherpa-onnx"))
    env.setdefault("ORT_LIB_PATH", str(Path.home() / "avakit-data" / "build" / "ort" / "lib"))
    subprocess.run(
        ["cargo", "build", "--release", "-p", pkg],
        cwd=str(REPO_ROOT), check=True, capture_output=True, text=True, env=env,
    )
    b = REPO_ROOT / "target" / "release" / binary
    assert b.is_file(), b
    return b


def _install_engine(data_dir: Path, name: str, binary: Path) -> None:
    dst = data_dir / "engines" / name
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy(REPO_ROOT / "engines" / name / "engine.json", dst / "engine.json")
    raw = json.loads((REPO_ROOT / "engines" / name / "engine.json").read_text(encoding="utf-8"))
    shutil.copy(binary, dst / raw["exec"])
    os.chmod(dst / raw["exec"], 0o755)


def _wait(client: TestClient, job_id: str, timeout_s: float = 120.0) -> dict:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "error", "cancelled"):
            return j
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish: {j}")


@pytest.fixture()
def bina_client(tmp_path):
    pytest.importorskip("pypdfium2")
    if not all((BINA_MODELS / f).is_file() for f in ["reader.onnx", "det_main.onnx", "det_print.onnx", "vocab.json", "vocab_bidi.json"]):
        pytest.skip("Bina models not present")
    binary = _ensure_binary("engine-bina", "engine-bina")
    data_dir = tmp_path / "data"
    _install_engine(data_dir, "bina", binary)
    app = create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)
    with TestClient(app, base_url="http://localhost:8765", headers=H) as c:
        yield c


@pytest.fixture()
def dpdfnet_client(tmp_path):
    if not (DPDFNET_MODELS / "dpdfnet_baseline.onnx").is_file():
        pytest.skip("DPDFNet baseline model not present")
    binary = _ensure_binary("engine-dpdfnet", "engine-dpdfnet")
    data_dir = tmp_path / "data"
    _install_engine(data_dir, "dpdfnet", binary)
    app = create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)
    with TestClient(app, base_url="http://localhost:8765", headers=H) as c:
        yield c


def test_ocr_2page_pdf_end_to_end(bina_client):
    pdf = INPUTS_DIR / "ocr-test-2page.pdf"
    if not pdf.is_file():
        pytest.skip("test PDF not present")
    r = bina_client.post(
        "/api/jobs",
        headers=H,
        json={
            "engine_id": "bina",
            "model_dir": str(BINA_MODELS),
            "params": {"threads": 4, "reader": "reader.onnx"},
            "inputs": [{"type": "file", "path": str(pdf), "mime": "application/pdf"}],
        },
    )
    assert r.status_code == 200, r.text
    job = _wait(bina_client, r.json()["id"])
    assert job["status"] == "done", job
    result = job["result"]
    assert result["meta"]["page_count"] == 2
    assert result["meta"]["detector"] == "det_main.onnx"
    assert [line["page"] for line in result["lines"]] == [1, 1, 1, 2, 2, 2]
    assert result["lines"][0]["text"] == "صفحه اول سند آزمایشی"
    assert result["lines"][3]["text"] == "صفحه دوم سند آزمایشی"
    assert "صفحه اول سند آزمایشی" in job["text"]
    assert "صفحه دوم سند آزمایشی" in job["text"]
    assert "کتاب انسان خردمند در سال ۱۳۹۳ منتشر شد." in job["text"]
    assert "تبدیل گفتار به متن و تصویر به متن آفلاین است." in job["text"]
    assert "شماره تماس: ۱۲۳۴۵۶۷۸۹" in job["text"]


def test_denoise_wav_end_to_end(dpdfnet_client):
    wav = INPUTS_DIR / "noisy-10s.wav"
    if not wav.is_file():
        pytest.skip("test noisy WAV not present")
    r = dpdfnet_client.post(
        "/api/jobs",
        headers=H,
        json={
            "engine_id": "dpdfnet",
            "model_dir": str(DPDFNET_MODELS),
            "params": {"threads": 4},
            "inputs": [{"type": "audio", "path": str(wav)}],
        },
    )
    assert r.status_code == 200, r.text
    job = _wait(dpdfnet_client, r.json()["id"])
    assert job["status"] == "done", job
    assert job["audio_rate"] == 16000
    assert job["audio_samples"] == 160_000
    assert job["result"]["meta"]["sample_rate"] == 16000


def test_ocr_rejects_audio_input(bina_client):
    r = bina_client.post(
        "/api/jobs",
        headers=H,
        json={
            "engine_id": "bina",
            "model_dir": str(BINA_MODELS),
            "params": {},
            "inputs": [{"type": "audio", "path": "/home/amiram/avakit-test/stt-fa.wav"}],
        },
    )
    assert r.status_code == 200
    job = _wait(bina_client, r.json()["id"])
    assert job["status"] == "error"
    assert job["error_code"] == "invalid_input"


def test_denoise_rejects_text_input(dpdfnet_client):
    r = dpdfnet_client.post(
        "/api/jobs",
        headers=H,
        json={
            "engine_id": "dpdfnet",
            "model_dir": str(DPDFNET_MODELS),
            "params": {},
            "inputs": [{"type": "text", "text": "سلام"}],
        },
    )
    assert r.status_code == 200
    job = _wait(dpdfnet_client, r.json()["id"])
    assert job["status"] == "error"
    assert job["error_code"] == "invalid_input"


def test_denoise_job_stores_audio_artifact_and_can_resend(dpdfnet_client):
    wav = INPUTS_DIR / "noisy-10s.wav"
    if not wav.is_file():
        pytest.skip("test noisy WAV not present")
    r = dpdfnet_client.post(
        "/api/jobs",
        headers=H,
        json={
            "engine_id": "dpdfnet",
            "model_dir": str(DPDFNET_MODELS),
            "params": {"threads": 4},
            "inputs": [{"type": "audio", "path": str(wav)}],
        },
    )
    assert r.status_code == 200, r.text
    job = _wait(dpdfnet_client, r.json()["id"])
    assert job["status"] == "done", job
    aid = job["artifact_id"]
    assert aid, job
    art = dpdfnet_client.get(f"/api/artifacts/{aid}").json()
    assert art["kind"] == "audio"
    assert art["engine_id"] == "dpdfnet"
    assert art["valid"] is True
    assert art["size_bytes"] > 44
    assert art["meta"]["sample_rate"] == 16000
    assert art["meta"]["samples"] == 160_000
    assert art["meta"]["mime"] == "audio/wav"
    # download the stored WAV and check the RIFF/WAVE header + data length
    content = dpdfnet_client.get(f"/api/artifacts/{aid}/content")
    assert content.status_code == 200
    assert content.content[:4] == b"RIFF"
    assert content.content[8:12] == b"WAVE"
    # Range request (needed by <audio> seeking) returns 206
    rr = dpdfnet_client.get(
        f"/api/artifacts/{aid}/content", headers={"Range": "bytes=0-11"}
    )
    assert rr.status_code == 206
    assert rr.content[:4] == b"RIFF"
    # «ارسال به…» the same denoise engine: new audio artifact with parent_id = first
    r2 = dpdfnet_client.post(
        f"/api/artifacts/{aid}/send",
        headers=H,
        json={"engine_id": "dpdfnet", "model_dir": str(DPDFNET_MODELS), "params": {"threads": 4}},
    )
    assert r2.status_code == 200, r2.text
    job2 = _wait(dpdfnet_client, r2.json()["id"])
    assert job2["status"] == "done", job2
    assert job2["parent_id"] == aid
    assert job2["artifact_id"] != aid
    chain = dpdfnet_client.get(f"/api/artifacts/{job2['artifact_id']}/chain").json()["chain"]
    assert [a["id"] for a in chain] == [aid, job2["artifact_id"]]


def test_ocr_job_stores_text_artifact(bina_client):
    png = INPUTS_DIR / "ocr-test.png"
    if not png.is_file():
        pytest.skip("test PNG not present")
    r = bina_client.post(
        "/api/jobs",
        headers=H,
        json={
            "engine_id": "bina",
            "model_dir": str(BINA_MODELS),
            "params": {"threads": 4, "reader": "reader.onnx"},
            "inputs": [{"type": "file", "path": str(png), "mime": "image/png"}],
        },
    )
    assert r.status_code == 200, r.text
    job = _wait(bina_client, r.json()["id"])
    assert job["status"] == "done", job
    aid = job["artifact_id"]
    assert aid, job
    art = bina_client.get(f"/api/artifacts/{aid}").json()
    assert art["kind"] == "text"
    assert art["engine_id"] == "bina"
    assert art["text"] == job["text"]
    assert "این یک متن آزمایشی فارسی است." in art["text"]
    assert len(art["meta"]["lines"]) == 3
    content = bina_client.get(f"/api/artifacts/{aid}/content")
    assert content.status_code == 200
    assert content.text == job["text"]
