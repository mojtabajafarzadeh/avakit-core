"""Presentation tests: FastAPI endpoints + security middleware using the real echo engine."""
import time

import pytest
from fastapi.testclient import TestClient

from avakit.config import Settings
from avakit.main import create_app

TOKEN = "test-token-123"


@pytest.fixture()
def app(tmp_path, echo_engine_dir):
    settings = Settings(port=8765, data_dir=tmp_path / "data")
    (tmp_path / "data" / "engines").mkdir(parents=True, exist_ok=True)
    # copy echo engine into the data dir's engines folder
    import shutil

    dst = tmp_path / "data" / "engines" / "echo"
    if not dst.exists():
        shutil.copytree(echo_engine_dir, dst)
    return create_app(settings, token=TOKEN, token_provided=True)


@pytest.fixture()
def client(app):
    # Every /api request needs the session token (X-Avakit-Token); send it by default.
    with TestClient(app, base_url="http://localhost:8765", headers={"X-Avakit-Token": TOKEN}) as c:
        yield c


H = {"X-Avakit-Token": TOKEN}


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.json()["protocol"] == 1
    assert "echo" in r.json()["engines"]


def test_list_engines_from_manifest(client):
    r = client.get("/api/engines")
    assert r.status_code == 200
    data = r.json()
    assert [e["id"] for e in data["engines"]] == ["echo"]
    e = data["engines"][0]
    assert e["kind"] == "stt"
    assert e["params"]["threads"]["default"] == 4


def test_get_engine_not_found(client):
    r = client.get("/api/engines/nope")
    assert r.status_code == 404
    assert r.json()["code"] == "engine_not_found"


def test_run_text_job(client):
    r = client.post(
        "/api/jobs",
        headers=H,
        json={
            "engine_id": "echo",
            "model_dir": "/tmp",
            "params": {},
            "inputs": [{"type": "text", "text": "سلام دنیا", "lang": "fa"}],
        },
    )
    assert r.status_code == 200, r.text
    job_id = r.json()["id"]
    for _ in range(200):
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.02)
    assert j["status"] == "done", j
    assert j["text"] == "سلام دنیا"


def test_run_big8m_job(client):
    r = client.post(
        "/api/jobs",
        headers=H,
        json={"engine_id": "echo", "model_dir": "/tmp", "params": {"mode": "big8m"}, "inputs": []},
    )
    assert r.status_code == 200
    job_id = r.json()["id"]
    for _ in range(500):
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.02)
    assert j["status"] == "done", j


def test_cancel_job(client):
    r = client.post(
        "/api/jobs",
        headers=H,
        json={"engine_id": "echo", "model_dir": "/tmp", "params": {"delay_ms": 100}, "inputs": [{"type": "text", "text": "x"}]},
    )
    assert r.status_code == 200
    job_id = r.json()["id"]
    r2 = client.post(f"/api/jobs/{job_id}/cancel", headers=H)
    assert r2.status_code == 200
    for _ in range(300):
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.02)
    assert j["status"] in ("done", "cancelled")


def test_job_without_token_forbidden(client):
    r = client.post(
        "/api/jobs",
        headers={"X-Avakit-Token": ""},
        json={"engine_id": "echo", "inputs": []},
    )
    assert r.status_code == 403
    assert r.json()["code"] == "forbidden"


def test_bad_host_header_forbidden(client):
    r = client.get("/api/health", headers={"Host": "evil.example"})
    assert r.status_code == 403


def test_bad_origin_forbidden(client):
    r = client.get("/api/health", headers={"Origin": "http://evil.example"})
    assert r.status_code == 403


def test_local_origin_allowed(client):
    r = client.get("/api/health", headers={"Origin": "http://localhost:8765"})
    assert r.status_code == 200


def test_ws_requires_token(client):
    with pytest.raises(Exception):
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()
    with client.websocket_connect(f"/ws?token={TOKEN}") as ws:
        hello = ws.receive_json()
        assert hello["event"] == "hello"


def test_ws_receives_job_events(client):
    with client.websocket_connect(f"/ws?token={TOKEN}") as ws:
        assert ws.receive_json()["event"] == "hello"
        r = client.post(
            "/api/jobs",
            headers=H,
            json={"engine_id": "echo", "model_dir": "/tmp", "params": {}, "inputs": [{"type": "text", "text": "رویداد"}]},
        )
        assert r.status_code == 200, r.text
        events = []
        for _ in range(20):
            ev = ws.receive_json()
            events.append(ev)
            if ev.get("event") == "job://terminal":
                break
        types = [e["event"] for e in events]
        assert "job://terminal" in types
        term = [e for e in events if e["event"] == "job://terminal"][0]
        assert term["job"]["status"] == "done"
        assert term["job"]["text"] == "رویداد"


def test_invalid_request_missing_text(client):
    r = client.post(
        "/api/jobs",
        headers=H,
        json={"engine_id": "echo", "inputs": [{"type": "text"}]},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_request"


def test_engine_not_found_on_job(client):
    r = client.post(
        "/api/jobs",
        headers=H,
        json={"engine_id": "nope", "inputs": []},
    )
    assert r.status_code == 404
    assert r.json()["code"] == "engine_not_found"
