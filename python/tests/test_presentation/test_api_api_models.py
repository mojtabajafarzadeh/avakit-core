"""API models: define a model available through an API and use it like any other model."""
import json
import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from avakit.config import Settings
from avakit.main import create_app

TOKEN = "test-token-api-models"
H = {"X-Avakit-Token": TOKEN}

API_PARAMS = {
    "base_url": {"type": "string", "default": "http://127.0.0.1:11434/v1"},
    "model_name": {"type": "string", "default": ""},
    "api_key": {"type": "string", "default": "", "secret": True},
}
API_MODEL = {
    "params": ["base_url", "model_name", "api_key"],
    "required": ["base_url", "model_name"],
    "id_from": "model_name",
    "url_param": "base_url",
}


def _prepare_engine_dir(data_dir: Path, echo_engine_dir: Path) -> None:
    """Copy the echo engine and give it an `api_model` declaration and API params."""
    dst = data_dir / "engines" / "echo"
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy(echo_engine_dir / "engine.json", dst / "engine.json")
    shutil.copy(echo_engine_dir / "engine-echo", dst / "engine-echo")
    (dst / "engine-echo").chmod(0o755)
    manifest = json.loads((dst / "engine.json").read_text(encoding="utf-8"))
    manifest["params"].update(API_PARAMS)
    manifest["api_model"] = API_MODEL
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


def test_install_api_model_registers_and_is_available_like_normal_model(client):
    r = client.post(
        "/api/models/install-api",
        json={
            "engine_id": "echo",
            "config": {
                "base_url": "https://api.example.test/v1",
                "model_name": "gpt-4o-mini",
                "api_key": "sk-secret",
            },
        },
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["model_id"] == "gpt-4o-mini" and d["name"] == "gpt-4o-mini"
    assert d["engine_id"] == "echo"
    assert d["installed"] is True and d["complete"] is True
    assert d["source"] == "api" and d["custom"] is True
    assert d["files"] == [] and d["problem"] is None
    assert d["source_url"] == "https://api.example.test/v1"
    assert d["api_config"] == {
        "base_url": "https://api.example.test/v1",
        "model_name": "gpt-4o-mini",
        "api_key": "***",
    }
    assert d["state"]["state"] == "installed"

    # visible in the models list and in the engine descriptor / model picker
    listed = client.get("/api/models").json()["models"]
    found = [m for m in listed if m["engine_id"] == "echo" and m["model_id"] == "gpt-4o-mini"]
    assert len(found) == 1 and found[0]["source"] == "api"
    eng = client.get("/api/engines/echo").json()
    assert eng["api_model"]["params"] == ["base_url", "model_name", "api_key"]
    assert eng["default_model"] == "gpt-4o-mini"
    custom = [m for m in eng["models"] if m["id"] == "gpt-4o-mini"]
    assert custom and custom[0]["source"] == "api"

    # the job uses the API model's configuration; request/saved values for those fields lose
    # to the model config, while other params still apply
    r = client.post(
        "/api/jobs",
        json={
            "engine_id": "echo",
            "model_id": "gpt-4o-mini",
            "params": {"model_name": "other", "api_key": "other", "mode": "letters"},
            "inputs": [{"type": "text", "text": "سلام"}],
        },
    )
    assert r.status_code == 200, r.text
    created = r.json()
    assert created["model_id"] == "gpt-4o-mini"
    assert created["params"]["api_key"] == "***"
    assert created["params"]["model_name"] == "gpt-4o-mini"
    assert created["params"]["base_url"] == "https://api.example.test/v1"
    assert created["params"]["mode"] == "letters"
    internal = client.app.state.avakit.jobs[created["id"]]
    assert internal.params["api_key"] == "sk-secret"
    job = _wait_job(client, created["id"])
    assert job["status"] == "done", job
    assert job["text"] == "مالس"
    assert job["params"]["api_key"] == "***"
    art = client.get(f"/api/artifacts/{job['artifact_id']}").json()
    assert art["meta"]["params"]["api_key"] == "***"
    assert art["meta"]["params"]["model_name"] == "gpt-4o-mini"

    # without a model_id the first API model is the engine's default (e.g. «ارسال به…»)
    r = client.post(
        f"/api/artifacts/{job['artifact_id']}/send",
        json={"engine_id": "echo"},
    )
    assert r.status_code == 200, r.text
    sent = r.json()
    assert sent["model_id"] == "gpt-4o-mini"
    sent_job = _wait_job(client, sent["id"])
    assert sent_job["status"] == "done", sent_job

    # deleting removes it from the picker again
    r = client.delete("/api/models/echo/gpt-4o-mini")
    assert r.status_code == 200, r.text
    assert all(
        m["model_id"] != "gpt-4o-mini"
        for m in client.get("/api/models").json()["models"]
        if m["engine_id"] == "echo"
    )


def test_api_model_persists_and_accepts_custom_id(client):
    r = client.post(
        "/api/models/install-api",
        json={
            "engine_id": "echo",
            "model_id": "my-api-model",
            "name": "My API Model",
            "config": {
                "base_url": "http://127.0.0.1:8080/v1",
                "model_name": "qwen2.5:1.5b",
                "api_key": "sk-keep",
            },
        },
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["model_id"] == "my-api-model" and d["name"] == "My API Model"
    data_dir = Path(client.app.state.avakit.settings.data_dir)
    app2 = create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)
    with TestClient(app2, base_url="http://localhost:8765", headers=H) as c2:
        m = c2.get("/api/models/echo/my-api-model").json()
        assert m["complete"] is True and m["source"] == "api"
        assert m["api_config"]["model_name"] == "qwen2.5:1.5b"
        assert m["api_config"]["api_key"] == "***"
        # updating the same custom model replaces its config
        r = c2.post(
            "/api/models/install-api",
            json={
                "engine_id": "echo",
                "model_id": "my-api-model",
                "config": {
                    "base_url": "http://127.0.0.1:8080/v1",
                    "model_name": "qwen2.5:7b",
                    "api_key": "sk-new",
                },
            },
        )
        assert r.status_code == 200, r.text
        updated = r.json()
        assert updated["api_config"]["model_name"] == "qwen2.5:7b"
        assert updated["api_config"]["api_key"] == "***"


def test_install_api_model_validation_and_errors(client):
    base = {
        "engine_id": "echo",
        "config": {"base_url": "http://127.0.0.1:11434/v1", "model_name": "m", "api_key": ""},
    }
    # missing required field -> 400 invalid_request
    r = client.post(
        "/api/models/install-api",
        json={"engine_id": "echo", "config": {"base_url": "http://x/v1", "model_name": "  "}},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_request"

    # unknown field and wrong value type
    bad = {**base, "config": {**base["config"], "extra": 1}}
    r = client.post("/api/models/install-api", json=bad)
    assert r.status_code == 400 and r.json()["code"] == "invalid_request"
    bad = {**base, "config": {**base["config"], "api_key": 5}}
    r = client.post("/api/models/install-api", json=bad)
    assert r.status_code == 400 and r.json()["code"] == "invalid_request"

    # unknown engine -> 404 engine_not_found
    r = client.post("/api/models/install-api", json={**base, "engine_id": "nope"})
    assert r.status_code == 404 and r.json()["code"] == "engine_not_found"

    # mutating request requires the token
    r = client.post("/api/models/install-api", headers={"X-Avakit-Token": ""}, json=base)
    assert r.status_code == 403

    data_dir = Path(client.app.state.avakit.settings.data_dir)
    eng = data_dir / "engines" / "echo" / "engine.json"
    manifest = json.loads(eng.read_text(encoding="utf-8"))
    # manifest model id collision
    manifest["models"] = [{"id": "m1", "default": True, "files": [{"name": "m.bin"}]}]
    eng.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    assert client.post("/api/engines/scan").status_code == 200
    r = client.post("/api/models/install-api", json={**base, "model_id": "m1"})
    assert r.status_code == 400 and r.json()["code"] == "invalid_model"

    # an engine whose manifest has no api_model cannot define API models
    manifest.pop("api_model", None)
    eng.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    assert client.post("/api/engines/scan").status_code == 200
    r = client.post("/api/models/install-api", json=base)
    assert r.status_code == 400 and r.json()["code"] == "invalid_request"
