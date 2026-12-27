"""Card 7 tests: Library / Artifact API + artifact creation from jobs + parent chain + send."""
import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from avakit.config import Settings
from avakit.main import create_app

TOKEN = "test-token-card7"
H = {"X-Avakit-Token": TOKEN}


@pytest.fixture()
def client(tmp_path, echo_engine_dir):
    data_dir = tmp_path / "data"
    (data_dir / "engines").mkdir(parents=True, exist_ok=True)
    shutil.copytree(echo_engine_dir, data_dir / "engines" / "echo")
    app = create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)
    with TestClient(app, base_url="http://localhost:8765", headers=H) as c:
        yield c


def _wait(client: TestClient, job_id: str, timeout_s: float = 30.0) -> dict:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "error", "cancelled"):
            return j
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish: {j}")


def _run_text_job(client: TestClient, text: str, **extra) -> dict:
    r = client.post(
        "/api/jobs",
        headers=H,
        json={
            "engine_id": "echo",
            "model_dir": "/tmp",
            "params": {},
            "inputs": [{"type": "text", "text": text, "lang": "fa"}],
            **extra,
        },
    )
    assert r.status_code == 200, r.text
    return _wait(client, r.json()["id"])


def test_library_empty(client):
    r = client.get("/api/artifacts")
    assert r.status_code == 200
    assert r.json() == {"artifacts": [], "total": 0}


def test_finished_job_creates_text_artifact(client):
    job = _run_text_job(client, "سلام کتابخانه")
    assert job["status"] == "done", job
    assert job["artifact_id"] is not None
    assert job["artifact_ids"] == [job["artifact_id"]]
    aid = job["artifact_id"]

    r = client.get("/api/artifacts")
    assert r.status_code == 200
    data = r.json()
    assert data["total"] == 1
    assert len(data["artifacts"]) == 1
    item = data["artifacts"][0]
    assert item["id"] == aid
    assert item["kind"] == "text"
    assert item["engine_id"] == "echo"
    assert item["job_id"] == job["id"]
    assert item["parent_id"] is None
    assert item["has_text"] is True
    assert item["text_preview"] == "سلام کتابخانه"
    assert item["valid"] is True
    assert item["meta"]["engine_id"] == "echo"
    assert item["meta"]["model_id"] == "default"  # manifest has no models
    # effective params: manifest defaults overlaid with the request params
    assert item["meta"]["params"] == {"threads": 4, "mode": "echo"}
    assert item["meta"]["mime"] == "text/plain; charset=utf-8"
    assert item["meta"]["audio_frames"] == 0

    full = client.get(f"/api/artifacts/{aid}").json()
    assert full["text"] == "سلام کتابخانه"
    assert full["children"] == []


def test_artifact_content_text_and_download(client):
    job = _run_text_job(client, "متن خروجی")
    aid = job["artifact_id"]
    r = client.get(f"/api/artifacts/{aid}/content")
    assert r.status_code == 200
    assert r.text == "متن خروجی"
    assert r.headers["content-type"].startswith("text/plain")

    r = client.get(f"/api/artifacts/{aid}/content", params={"download": "true"})
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    assert r.text == "متن خروجی"

    r = client.get(f"/api/artifacts/{aid}/content", params={"max_chars": 4})
    assert r.status_code == 200
    assert r.text == "متن "


def test_artifact_not_found_and_invalid_id(client):
    r = client.get("/api/artifacts/" + "f" * 32)
    assert r.status_code == 404
    assert r.json()["code"] == "artifact_not_found"
    # path traversal attempts never reach the store: %2F-encoded paths miss the route (404),
    # dot-segments are normalized by the HTTP client away from /api, and a non-hex id in the
    # route returns artifact_not_found. No file outside the web dir is ever served.
    r = client.get("/api/artifacts/..%2F..%2Fetc%2Fpasswd")
    assert r.status_code == 404
    r = client.get("/api/artifacts/..%2F..%2F..%2Fetc%2Fpasswd/content")
    assert r.status_code == 404
    r = client.get("/api/artifacts/../../etc/passwd")
    assert "root:" not in r.text
    r = client.get("/api/artifacts/NOT-A-VALID-ID")
    assert r.status_code == 404
    assert r.json()["code"] == "artifact_not_found"
    r = client.get("/api/artifacts/NOT-A-VALID-ID/content")
    assert r.status_code == 404
    assert r.json()["code"] == "artifact_not_found"
    r = client.get("/api/artifacts/" + "f" * 32 + "/content")
    assert r.status_code == 404
    r = client.delete("/api/artifacts/" + "f" * 32, headers=H)
    assert r.status_code == 404


def test_delete_artifact(client):
    job = _run_text_job(client, "برای حذف")
    aid = job["artifact_id"]
    r = client.delete(f"/api/artifacts/{aid}", headers=H)
    assert r.status_code == 200
    assert r.json() == {"deleted": True, "id": aid}
    assert client.get(f"/api/artifacts/{aid}").status_code == 404
    assert client.get("/api/artifacts").json()["total"] == 0
    # deleting again -> 404
    assert client.delete(f"/api/artifacts/{aid}", headers=H).status_code == 404


def test_delete_requires_token(client):
    job = _run_text_job(client, "x")
    r = client.delete(
        f"/api/artifacts/{job['artifact_id']}", headers={"X-Avakit-Token": ""}
    )
    assert r.status_code == 403


def test_artifact_input_creates_parent_chain(client):
    first = _run_text_job(client, "مرحله اول")
    parent_id = first["artifact_id"]
    r = client.post(
        "/api/jobs",
        headers=H,
        json={
            "engine_id": "echo",
            "model_dir": "/tmp",
            "params": {"mode": "letters"},
            "inputs": [{"artifact_id": parent_id}],
        },
    )
    assert r.status_code == 200, r.text
    second = _wait(client, r.json()["id"])
    assert second["status"] == "done", second
    assert second["parent_id"] == parent_id
    assert second["artifact_id"] != parent_id
    child_id = second["artifact_id"]
    # letters mode reverses the input text
    assert second["text"] == "لوا هلحرم"

    chain = client.get(f"/api/artifacts/{child_id}/chain").json()["chain"]
    assert [a["id"] for a in chain] == [parent_id, child_id]
    assert chain[0]["parent_id"] is None
    assert chain[1]["parent_id"] == parent_id

    parent = client.get(f"/api/artifacts/{parent_id}").json()
    assert [c["id"] for c in parent["children"]] == [child_id]


def test_artifact_id_unknown_is_404(client):
    r = client.post(
        "/api/jobs",
        headers=H,
        json={"engine_id": "echo", "inputs": [{"artifact_id": "0" * 32}]},
    )
    assert r.status_code == 404
    assert r.json()["code"] == "artifact_not_found"


def test_send_artifact_to_engine(client):
    first = _run_text_job(client, "ارسال به")
    aid = first["artifact_id"]
    targets = client.get(f"/api/artifact-targets/{aid}")
    assert targets.status_code == 200
    assert [t["id"] for t in targets.json()["targets"]] == ["echo"]

    r = client.post(
        f"/api/artifacts/{aid}/send",
        headers=H,
        json={"engine_id": "echo", "model_dir": "/tmp", "params": {"mode": "letters"}},
    )
    assert r.status_code == 200, r.text
    sent = _wait(client, r.json()["id"])
    assert sent["status"] == "done", sent
    assert sent["parent_id"] == aid
    assert sent["text"] == "هب لاسرا"


def test_send_artifact_to_incompatible_engine(client, tmp_path):
    # add a second engine that only accepts audio by copying echo manifest with changed accepts
    import json

    echo_dir = Path(client.app.state.avakit.engines.engines_dir) / "echo"
    audio_only = tmp_path / "data" / "engines" / "echo-audio"
    shutil.copytree(echo_dir, audio_only)
    m = json.loads((audio_only / "engine.json").read_text(encoding="utf-8"))
    m["id"] = "echo-audio"
    m["accepts"] = [{"type": "audio", "rate": 16000, "channels": 1}]
    (audio_only / "engine.json").write_text(json.dumps(m), encoding="utf-8")
    assert client.post("/api/engines/scan", headers=H).status_code == 200

    first = _run_text_job(client, "فقط متن")
    aid = first["artifact_id"]
    r = client.post(
        f"/api/artifacts/{aid}/send",
        headers=H,
        json={"engine_id": "echo-audio", "model_dir": "/tmp"},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_input"
    targets = client.get(f"/api/artifact-targets/{aid}").json()["targets"]
    assert [t["id"] for t in targets] == ["echo"]


def test_send_to_unknown_engine_is_404(client):
    first = _run_text_job(client, "x")
    r = client.post(
        f"/api/artifacts/{first['artifact_id']}/send",
        headers=H,
        json={"engine_id": "nope"},
    )
    assert r.status_code == 404
    assert r.json()["code"] == "engine_not_found"


def test_list_filter_by_kind_and_pagination(client):
    for i in range(3):
        _run_text_job(client, f"t{i}")
    r = client.get("/api/artifacts", params={"kind": "text"})
    assert len(r.json()["artifacts"]) == 3
    r = client.get("/api/artifacts", params={"kind": "audio"})
    assert r.json()["artifacts"] == []
    r = client.get("/api/artifacts", params={"limit": 2, "offset": 0})
    assert len(r.json()["artifacts"]) == 2
    r = client.get("/api/artifacts", params={"limit": 2, "offset": 2})
    assert len(r.json()["artifacts"]) == 1
    r = client.get("/api/artifacts", params={"kind": "video"})
    assert r.status_code == 400


def test_failed_job_creates_no_artifact(client):
    r = client.post(
        "/api/jobs",
        headers=H,
        json={"engine_id": "echo", "model_dir": "/tmp", "params": {"mode": "bogus"}, "inputs": []},
    )
    assert r.status_code == 200
    job = _wait(client, r.json()["id"])
    assert job["status"] == "error"
    assert job["artifact_id"] is None
    assert client.get("/api/artifacts").json()["total"] == 0
