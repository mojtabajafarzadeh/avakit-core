"""Summarize kind, per-engine defaults API, secret redaction and defaults in pipelines."""
import json
import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from avakit.config import Settings
from avakit.main import create_app

TOKEN = "test-token-summarize"
H = {"X-Avakit-Token": TOKEN}


def _prepare_engine_dir(data_dir: Path, echo_engine_dir: Path) -> None:
    """Copy the echo engine and turn it into a `summarize` engine with secret/multiline params."""
    dst = data_dir / "engines" / "echo"
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy(echo_engine_dir / "engine.json", dst / "engine.json")
    shutil.copy(echo_engine_dir / "engine-echo", dst / "engine-echo")
    (dst / "engine-echo").chmod(0o755)
    manifest = json.loads((dst / "engine.json").read_text(encoding="utf-8"))
    manifest["kind"] = "summarize"
    manifest["params"]["api_key"] = {
        "type": "string",
        "default": "",
        "label": "کلید API",
        "secret": True,
    }
    manifest["params"]["system_prompt"] = {
        "type": "string",
        "default": "",
        "label": "پرامپت اولیه",
        "multiline": True,
    }
    (dst / "engine.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")


@pytest.fixture()
def client(tmp_path, echo_engine_dir):
    data_dir = tmp_path / "data"
    _prepare_engine_dir(data_dir, echo_engine_dir)
    app = create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)
    with TestClient(app, base_url="http://localhost:8765", headers=H) as c:
        yield c


def _wait_job(client: TestClient, job_id: str, timeout_s: float = 20.0) -> dict:
    deadline = time.time() + timeout_s
    job = None
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("done", "error", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish: {job}")


def test_engine_defaults_get_and_validation(client):
    r = client.get("/api/engines/echo/defaults")
    assert r.status_code == 200
    assert r.json() == {"engine_id": "echo", "values": {}}
    r = client.get("/api/engines/nope/defaults")
    assert r.status_code == 404
    for bad in (
        {"values": {"nope": 1}},
        {"values": {"threads": "4"}},
        {"values": {"threads": 99}},
        {"values": {"mode": "bogus"}},
        {"values": {"api_key": 5}},
    ):
        r = client.put("/api/engines/echo/defaults", json=bad)
        assert r.status_code == 400, bad
        assert r.json()["code"] == "invalid_request"
    r = client.put(
        "/api/engines/echo/defaults",
        json={"values": {"mode": "letters", "threads": 2, "api_key": "sk-1"}},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {
        "engine_id": "echo",
        "values": {"mode": "letters", "threads": 2, "api_key": "sk-1"},
    }
    assert client.get("/api/engines/echo/defaults").json()["values"] == {
        "mode": "letters",
        "threads": 2,
        "api_key": "sk-1",
    }
    # PUT replaces the saved values as a whole
    r = client.put("/api/engines/echo/defaults", json={"values": {"mode": "echo"}})
    assert r.status_code == 200
    assert client.get("/api/engines/echo/defaults").json()["values"] == {"mode": "echo"}
    # persisted in the database across app restarts
    data_dir = client.app.state.avakit.settings.data_dir
    app2 = create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)
    with TestClient(app2, base_url="http://localhost:8765", headers=H) as c2:
        assert c2.get("/api/engines/echo/defaults").json()["values"] == {"mode": "echo"}


def test_saved_defaults_used_by_job_and_secret_redacted(client):
    r = client.put(
        "/api/engines/echo/defaults",
        json={"values": {"mode": "letters", "threads": 2, "api_key": "sk-secret"}},
    )
    assert r.status_code == 200, r.text
    with client.websocket_connect(f"/ws?token={TOKEN}") as ws:
        assert ws.receive_json()["event"] == "hello"
        r = client.post(
            "/api/jobs",
            json={
                "engine_id": "echo",
                "model_dir": "/tmp",
                "params": {},
                "inputs": [{"type": "text", "text": "سلام"}],
            },
        )
        assert r.status_code == 200, r.text
        created = r.json()
        # the returned (API) job masks the secret, the internal job keeps the real value
        assert created["params"]["api_key"] == "***"
        assert created["params"]["mode"] == "letters"
        assert created["params"]["threads"] == 2
        assert created["params"]["system_prompt"] == ""
        internal = client.app.state.avakit.jobs[created["id"]]
        assert internal.params["api_key"] == "sk-secret"
        events = []
        for _ in range(40):
            ev = ws.receive_json()
            events.append(ev)
            if ev.get("event") == "job://terminal":
                break
        terminal = [e for e in events if e.get("event") == "job://terminal"][0]
        assert terminal["job"]["params"]["api_key"] == "***"
        job = _wait_job(client, created["id"])
        assert job["status"] == "done", job
        # saved default `mode=letters` made the echo engine reverse the text
        assert job["text"] == "مالس"
        assert job["params"]["api_key"] == "***"
        art = client.get(f"/api/artifacts/{job['artifact_id']}").json()
        assert art["kind"] == "text"
        assert art["meta"]["engine_kind"] == "summarize"
        assert art["meta"]["params"]["api_key"] == "***"
        assert art["meta"]["params"]["mode"] == "letters"
        assert art["meta"]["params"]["threads"] == 2
        # the stored artifact file still holds the result text
        assert client.get(f"/api/artifacts/{job['artifact_id']}/content").text == "مالس"
    # request params override saved defaults
    r = client.post(
        "/api/jobs",
        json={
            "engine_id": "echo",
            "model_dir": "/tmp",
            "params": {"mode": "echo", "api_key": "other"},
            "inputs": [{"type": "text", "text": "سلام"}],
        },
    )
    job = _wait_job(client, r.json()["id"])
    assert job["status"] == "done", job
    assert job["text"] == "سلام"
    assert job["params"]["api_key"] == "***"
    assert job["params"]["mode"] == "echo"


def test_defaults_apply_to_pipeline_summarize_step(client):
    r = client.put(
        "/api/engines/echo/defaults",
        json={"values": {"mode": "letters", "api_key": "sk-pipe"}},
    )
    assert r.status_code == 200, r.text
    r = client.post(
        "/api/pipelines",
        json={"name": "خلاصه‌سازی", "steps": [{"kind": "summarize", "engine_id": "echo"}]},
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    r = client.post(
        f"/api/pipelines/{pid}/run",
        json={"inputs": [{"type": "text", "text": "سلام دنیا"}], "model_dir": "/tmp"},
    )
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    deadline = time.time() + 20
    rec = None
    while time.time() < deadline:
        rec = client.get(f"/api/pipeline-runs/{run_id}").json()
        if rec["status"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.02)
    assert rec is not None
    assert rec["status"] == "done", rec
    assert rec["steps"][0]["kind"] == "summarize"
    # step has no params of its own: the saved defaults apply (letters reverses text)
    assert rec["steps"][0]["text"] == "ایند مالس"
    art = client.get(f"/api/artifacts/{rec['artifacts'][0]}").json()
    assert art["kind"] == "text"
    assert art["meta"]["engine_kind"] == "summarize"
    assert art["meta"]["params"]["api_key"] == "***"
    assert art["meta"]["params"]["mode"] == "letters"
    # explicit step params win over the saved defaults
    r = client.post(
        "/api/pipelines",
        json={
            "name": "خلاصه‌سازی بدون معکوس",
            "steps": [{"kind": "summarize", "engine_id": "echo", "params": {"mode": "echo"}}],
        },
    )
    pid2 = r.json()["id"]
    r = client.post(
        f"/api/pipelines/{pid2}/run",
        json={"inputs": [{"type": "text", "text": "سلام"}], "model_dir": "/tmp"},
    )
    run_id2 = r.json()["run_id"]
    deadline = time.time() + 20
    rec2 = None
    while time.time() < deadline:
        rec2 = client.get(f"/api/pipeline-runs/{run_id2}").json()
        if rec2["status"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.02)
    assert rec2 is not None and rec2["status"] == "done", rec2
    assert rec2["steps"][0]["text"] == "سلام"
    art2 = client.get(f"/api/artifacts/{rec2['artifacts'][0]}").json()
    assert art2["meta"]["params"]["mode"] == "echo"
    assert art2["meta"]["params"]["api_key"] == "***"
