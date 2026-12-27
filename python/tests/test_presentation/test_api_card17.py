"""Card 17/16 host tests: settings, uploads, exports, pipelines, engine status, idle unload."""
import asyncio
import json
import shutil
import time

import pytest
from fastapi.testclient import TestClient

from avakit.config import Settings
from avakit.main import create_app

TOKEN = "test-token-17"
H = {"X-Avakit-Token": TOKEN}


@pytest.fixture()
def app(tmp_path, echo_engine_dir):
    data_dir = tmp_path / "data"
    (data_dir / "engines").mkdir(parents=True)
    shutil.copytree(echo_engine_dir, data_dir / "engines" / "echo")
    return create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)


@pytest.fixture()
def client(app):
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


def _run(c, text, params=None, inputs=None):
    r = c.post(
        "/api/jobs",
        json={
            "engine_id": "echo",
            "model_dir": "/tmp",
            "params": params or {},
            "inputs": inputs
            if inputs is not None
            else [{"type": "text", "text": text, "lang": "fa"}],
        },
    )
    assert r.status_code == 200, r.text
    return _wait_job(c, r.json()["id"])


def _install_second_engine(client, name="echo2"):
    """Register a second echo-kind engine (stt) for pipeline/multi-engine tests."""
    import os
    from pathlib import Path

    data_dir = Path(client.app.state.avakit.settings.data_dir)
    src = data_dir / "engines" / "echo"
    dst = data_dir / "engines" / name
    if not dst.exists():
        shutil.copytree(src, dst)
        m = json.loads((dst / "engine.json").read_text(encoding="utf-8"))
        m["id"] = name
        (dst / "engine.json").write_text(json.dumps(m), encoding="utf-8")
        os.chmod(dst / "engine-echo", 0o755)
    assert client.post("/api/engines/scan").status_code == 200


# ---------------------------------------------------------------- token policy (mission §6.1)
def test_all_api_get_requires_token(client):
    for path in ["/api/engines", "/api/artifacts", "/api/models", "/api/settings", "/api/jobs", "/api/pipelines"]:
        r = client.get(path, headers={"X-Avakit-Token": ""})
        assert r.status_code == 403, (path, r.status_code)
        assert r.json()["code"] == "forbidden"


def test_query_token_accepted_for_media_urls(client):
    job = _run(client, "سلام")
    aid = job["artifact_id"]
    r = client.get(f"/api/artifacts/{aid}/content?token={TOKEN}", headers={"X-Avakit-Token": ""})
    assert r.status_code == 200
    assert r.text == "سلام"
    r = client.get(f"/api/artifacts/{aid}/content?token=wrong", headers={"X-Avakit-Token": ""})
    assert r.status_code == 403


def test_health_does_not_require_token(client):
    r = client.get("/api/health", headers={"X-Avakit-Token": ""})
    assert r.status_code == 200


# ---------------------------------------------------------------- settings (card 17)
def test_settings_get_defaults_and_paths(client):
    r = client.get("/api/settings")
    assert r.status_code == 200, r.text
    d = r.json()
    v = d["values"]
    assert v["idle_unload_seconds"] == 300
    assert v["max_concurrent_jobs"] == 2
    assert v["max_upload_bytes"] == 512 * 1024 * 1024
    assert v["pdf_render_dpi"] == 200
    assert v["max_pdf_pages"] == 200
    assert "preview_audio_rate" not in v
    assert "log_level" not in v
    assert "pipelines_seeded" not in v
    assert d["data_dir"].endswith("/data")
    assert d["engines_dir"].endswith("/engines")
    assert d["models_dir"].endswith("/models")
    assert d["artifacts_dir"].endswith("/artifacts")
    assert d["logs_dir"].endswith("/logs")
    assert d["db_path"].endswith("avakit.db")
    assert d["host"] == "127.0.0.1" and d["port"] == 8765
    assert d["schema"]["idle_unload_seconds"]["default"] == 300
    assert d["schema"]["idle_unload_seconds"]["min"] == 0


def test_settings_update_and_persist(client):
    r = client.put(
        "/api/settings",
        json={"values": {"idle_unload_seconds": 2, "max_concurrent_jobs": 1, "mic_language": "en"}},
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["values"]["idle_unload_seconds"] == 2
    assert d["values"]["max_concurrent_jobs"] == 1
    assert d["values"]["mic_language"] == "en"
    assert d["updated"] == ["idle_unload_seconds", "max_concurrent_jobs", "mic_language"]
    state = client.app.state.avakit
    assert state.limiter.limit == 1
    # persisted in SQLite
    d2 = client.get("/api/settings").json()
    assert d2["values"]["idle_unload_seconds"] == 2
    assert d2["values"]["max_concurrent_jobs"] == 1


def test_settings_validation_errors(client):
    r = client.put("/api/settings", json={"values": {"idle_unload_seconds": -1}})
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_request"
    r = client.put("/api/settings", json={"values": {"max_concurrent_jobs": 99}})
    assert r.status_code == 400
    r = client.put("/api/settings", json={"values": {"unknown_key": 1}})
    assert r.status_code == 400
    r = client.put("/api/settings", json={"values": {"idle_unload_seconds": "abc"}})
    assert r.status_code == 400
    r = client.put("/api/settings", json={"values": {}})
    assert r.status_code == 200
    # nothing was changed
    assert client.get("/api/settings").json()["values"]["idle_unload_seconds"] == 300


def test_settings_reset(client):
    client.put("/api/settings", json={"values": {"idle_unload_seconds": 7, "max_concurrent_jobs": 4}})
    r = client.post("/api/settings/reset")
    assert r.status_code == 200
    assert r.json()["values"]["idle_unload_seconds"] == 300
    assert r.json()["values"]["max_concurrent_jobs"] == 2
    assert client.app.state.avakit.limiter.limit == 2


def test_settings_requires_token(client):
    r = client.put("/api/settings", headers={"X-Avakit-Token": ""}, json={"values": {"idle_unload_seconds": 1}})
    assert r.status_code == 403


# ---------------------------------------------------------------- idle unload (card 17)
def test_idle_unload_stops_engine_and_next_job_restarts(client):
    client.put("/api/settings", json={"values": {"idle_unload_seconds": 1}})
    job = _run(client, "اول")
    assert job["status"] == "done"
    st = client.get("/api/system/status").json()
    assert any(e["id"] == "echo" and e["running"] for e in st["running_engines"])
    # wait for the idle loop (sleeps idle/4 = 0.25s, unloads when idle >= 1s)
    deadline = time.time() + 10
    unloaded = False
    while time.time() < deadline:
        st = client.get("/api/system/status").json()
        if not any(e["id"] == "echo" and e["running"] for e in st["running_engines"]):
            unloaded = True
            break
        time.sleep(0.1)
    assert unloaded, "idle engine was not unloaded"
    # next job transparently restarts the engine
    job2 = _run(client, "دوم")
    assert job2["status"] == "done", job2
    assert job2["text"] == "دوم"


def test_idle_unload_disabled_with_zero(client):
    client.put("/api/settings", json={"values": {"idle_unload_seconds": 0}})
    _run(client, "x")
    time.sleep(1.2)
    st = client.get("/api/system/status").json()
    assert any(e["id"] == "echo" and e["running"] for e in st["running_engines"])


def test_idle_unload_not_while_busy(tmp_path, echo_engine_dir):
    """An engine running a job longer than idle_unload_seconds is not unloaded."""
    from avakit.infrastructure.supervisor import Supervisor
    from avakit.domain.engine import EngineDescriptor, EngineManifest

    manifest = EngineManifest.from_dict(json.loads((echo_engine_dir / "engine.json").read_text(encoding="utf-8")))
    desc = EngineDescriptor(manifest=manifest, engine_dir=echo_engine_dir)
    sup = Supervisor(log_dir=tmp_path / "logs", load_timeout=10)

    async def go():
        ep = await sup.load(desc, "echo", "/tmp")
        cancel = asyncio.Event()
        inputs = [{"type": "audio", "samples": [0.0] * 160, "rate": 16000, "channels": 1} for _ in range(20)]
        task = asyncio.create_task(sup.run_job(ep, "long", {"delay_ms": 50}, inputs, cancel_event=cancel))
        await asyncio.sleep(0.15)
        assert ep.busy is True
        assert await sup.unload_idle(0.01) == []
        res = await task
        assert res["status"] == "done"
        assert ep.busy is False
        # now idle long enough -> unloaded
        await asyncio.sleep(0.01)
        assert await sup.unload_idle(0.001) == ["echo"]
        await sup.shutdown_all()

    asyncio.run(go())


# ---------------------------------------------------------------- uploads (browser files)
def test_upload_and_run_job(client):
    # extend the echo copy so it also accepts image file inputs
    from pathlib import Path

    data_dir = Path(client.app.state.avakit.settings.data_dir)
    mpath = data_dir / "engines" / "echo" / "engine.json"
    m = json.loads(mpath.read_text(encoding="utf-8"))
    m["accepts"] = [{"type": "audio", "rate": 16000, "channels": 1}, {"type": "text"}, {"type": "image"}]
    mpath.write_text(json.dumps(m), encoding="utf-8")
    assert client.post("/api/engines/scan").status_code == 200

    r = client.post(
        "/api/uploads",
        files={"file": ("sample.png", b"hello upload", "image/png")},
        data={"mime": "image/png"},
    )
    assert r.status_code == 200, r.text
    up = r.json()
    assert len(up["id"]) == 32
    assert up["name"] == "sample.png"
    assert up["size"] == 12
    assert up["path"].endswith("/file.png")
    # run echo with the upload as file input
    r = client.post(
        "/api/jobs",
        json={
            "engine_id": "echo",
            "model_dir": "/tmp",
            "params": {},
            "inputs": [{"type": "file", "upload_id": up["id"], "mime": "image/png"}],
        },
    )
    assert r.status_code == 200, r.text
    res = _wait_job(client, r.json()["id"])
    assert res["status"] == "done", res
    assert res["text"] == f"[file:{up['path']}:12]"
    # delete upload
    r = client.delete(f"/api/uploads/{up['id']}")
    assert r.status_code == 200
    assert not Path(up["path"]).exists()


def test_upload_empty_rejected(client):
    r = client.post("/api/uploads", files={"file": ("empty.txt", b"", "text/plain")})
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_input"


def test_upload_name_sanitized_and_unknown_upload_404(client):
    r = client.post("/api/uploads", files={"file": ("../../etc/evil name!.txt", b"abc", "text/plain")})
    assert r.status_code == 200, r.text
    up = r.json()
    assert "/" not in up["name"] and ".." not in up["name"]
    assert up["path"].startswith(str(client.app.state.avakit.uploads_dir))
    r = client.post(
        "/api/jobs",
        json={"engine_id": "echo", "model_dir": "/tmp", "inputs": [{"type": "file", "upload_id": "0" * 32}]},
    )
    assert r.status_code == 404
    assert r.json()["code"] == "not_found"


def test_upload_requires_token(client):
    r = client.post(
        "/api/uploads", headers={"X-Avakit-Token": ""}, files={"file": ("a.txt", b"abc", "text/plain")}
    )
    assert r.status_code == 403


def test_upload_limit_from_settings(client):
    client.put("/api/settings", json={"values": {"max_upload_bytes": 1024}})
    r = client.post("/api/uploads", files={"file": ("big.bin", b"x" * 2048, "application/octet-stream")})
    assert r.status_code == 429
    assert r.json()["code"] == "resource_exhausted"


# ---------------------------------------------------------------- exports (card 11)
def test_export_txt_json_and_errors(client):
    job = _run(client, "متن خروجی آزمایشی", params={"mode": "letters"})
    txt = client.get(f"/api/jobs/{job['id']}/export?format=txt")
    assert txt.status_code == 200
    assert txt.text == job["text"]
    assert txt.headers["content-type"].startswith("text/plain")
    assert "attachment" in txt.headers["content-disposition"]
    js = client.get(f"/api/jobs/{job['id']}/export?format=json")
    assert js.status_code == 200
    data = json.loads(js.text)
    assert data["text"] == job["text"]
    assert data["meta"] == job["result"]["meta"]
    # unknown format
    r = client.get(f"/api/jobs/{job['id']}/export?format=docx")
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_request"
    # unknown job
    r = client.get("/api/jobs/nope/export?format=txt")
    assert r.status_code == 404
    assert r.json()["code"] == "job_not_found"


def test_export_srt_from_segments():
    from avakit.application.exports import to_srt

    result = {
        "segments": [
            {"start": 0.0, "end": 1.5, "text": "سلام"},
            {"start": 1.5, "end": 61.25, "text": "دنیا"},
        ]
    }
    srt = to_srt(result)
    assert "1\n00:00:00,000 --> 00:00:01,500\nسلام\n" in srt
    assert "2\n00:00:01,500 --> 00:01:01,250\nدنیا\n" in srt
    # lines without timings get sequential cues
    srt2 = to_srt({"lines": [{"text": "خط یک"}, {"text": "خط دو"}]})
    assert "1\n00:00:00,000 --> 00:00:01,000\nخط یک\n" in srt2
    assert "2\n00:00:01,000 --> 00:00:02,000\nخط دو\n" in srt2


def test_export_srt_endpoint(client):
    job = _run(client, "سلام دنیا")
    r = client.get(f"/api/jobs/{job['id']}/export?format=srt")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/x-subrip")


def test_job_audio_wav_endpoint_without_audio_errors(client):
    job = _run(client, "متن")
    r = client.get(f"/api/jobs/{job['id']}/audio.wav")
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_input"


# ---------------------------------------------------------------- pipelines (card 16)
def test_three_presets_seeded(client):
    r = client.get("/api/pipelines")
    assert r.status_code == 200
    pipes = r.json()["pipelines"]
    assert len(pipes) == 3
    assert all(p["preset"] for p in pipes)
    kinds = [[s["kind"] for s in p["steps"]] for p in pipes]
    assert kinds == [["denoise", "stt"], ["ocr", "tts"], ["stt", "tts"]]


def test_pipeline_crud_and_validation(client):
    r = client.post(
        "/api/pipelines",
        json={"name": "دو مرحله stt", "steps": [{"kind": "stt"}, {"kind": "stt"}]},
    )
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["preset"] is False
    assert len(p["steps"]) == 2
    pid = p["id"]
    r = client.put(f"/api/pipelines/{pid}", json={"name": "تغییر نام", "steps": [{"kind": "stt"}]})
    assert r.status_code == 200
    assert r.json()["name"] == "تغییر نام"
    assert len(r.json()["steps"]) == 1
    r = client.get(f"/api/pipelines/{pid}")
    assert r.status_code == 200
    r = client.delete(f"/api/pipelines/{pid}")
    assert r.status_code == 200
    assert client.get(f"/api/pipelines/{pid}").status_code == 400
    # validation
    assert client.post("/api/pipelines", json={"name": "x", "steps": []}).status_code == 400
    assert client.post("/api/pipelines", json={"name": "x", "steps": [{"kind": "video"}]}).status_code == 400
    assert client.post("/api/pipelines", json={"name": "x", "steps": [{"kind": "stt", "engine_id": "../x"}]}).status_code == 400
    assert client.post("/api/pipelines", json={"name": "", "steps": [{"kind": "stt"}]}).status_code == 400


def test_pipeline_run_two_steps_stt_to_stt(client):
    r = client.post(
        "/api/pipelines",
        json={
            "name": "stt -> letters",
            "steps": [
                {"kind": "stt", "engine_id": "echo", "params": {"mode": "echo"}},
                {"kind": "stt", "engine_id": "echo", "params": {"mode": "letters"}},
            ],
        },
    )
    pid = r.json()["id"]
    r = client.post(
        f"/api/pipelines/{pid}/run",
        json={"inputs": [{"type": "text", "text": "سلام دنیا"}], "model_dir": "/tmp"},
    )
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    deadline = time.time() + 30
    rec = None
    while time.time() < deadline:
        rec = client.get(f"/api/pipeline-runs/{run_id}").json()
        if rec["status"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.05)
    assert rec is not None
    assert rec["status"] == "done", rec
    assert len(rec["job_ids"]) == 2
    assert len(rec["artifacts"]) == 2
    # first artifact is parent of the second
    a1 = client.get(f"/api/artifacts/{rec['artifacts'][0]}").json()
    a2 = client.get(f"/api/artifacts/{rec['artifacts'][1]}").json()
    assert a1["parent_id"] is None
    assert a2["parent_id"] == a1["id"]
    # second step reversed the text
    assert rec["steps"][0]["text"] == "سلام دنیا"
    assert rec["steps"][1]["text"] == "ایند مالس"


def test_pipeline_failure_keeps_previous_artifacts(client):
    r = client.post(
        "/api/pipelines",
        json={
            "name": "ok then fail",
            "steps": [
                {"kind": "stt", "engine_id": "echo", "params": {"mode": "echo"}},
                {"kind": "stt", "engine_id": "echo", "params": {"mode": "bogus"}},
            ],
        },
    )
    pid = r.json()["id"]
    r = client.post(
        f"/api/pipelines/{pid}/run",
        json={"inputs": [{"type": "text", "text": "مرحله اول"}], "model_dir": "/tmp"},
    )
    run_id = r.json()["run_id"]
    deadline = time.time() + 30
    rec = None
    while time.time() < deadline:
        rec = client.get(f"/api/pipeline-runs/{run_id}").json()
        if rec["status"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.05)
    assert rec["status"] == "error", rec
    assert rec["error_step"] == 1
    assert rec["error_code"] == "invalid_input"
    assert len(rec["artifacts"]) == 1
    # the earlier artifact survives in the library
    a1 = client.get(f"/api/artifacts/{rec['artifacts'][0]}").json()
    assert a1["text"] == "مرحله اول"
    assert client.get("/api/artifacts").json()["total"] == 1


def test_pipeline_missing_engine_kind_errors(client):
    # remove all engines of kind tts (none installed): a pipeline with a tts step must error
    r = client.post(
        "/api/pipelines",
        json={"name": "stt then tts", "steps": [{"kind": "stt", "engine_id": "echo"}, {"kind": "tts"}]},
    )
    pid = r.json()["id"]
    r = client.post(
        f"/api/pipelines/{pid}/run",
        json={"inputs": [{"type": "text", "text": "x"}], "model_dir": "/tmp"},
    )
    run_id = r.json()["run_id"]
    deadline = time.time() + 30
    rec = None
    while time.time() < deadline:
        rec = client.get(f"/api/pipeline-runs/{run_id}").json()
        if rec["status"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.05)
    assert rec["status"] == "error", rec
    assert rec["error_step"] == 1
    assert rec["error_code"] == "engine_not_found"
    assert len(rec["artifacts"]) == 1


def test_pipeline_cancel_between_steps(client):
    r = client.post(
        "/api/pipelines",
        json={
            "name": "slow",
            "steps": [
                {"kind": "stt", "engine_id": "echo", "params": {"mode": "echo", "delay_ms": 100}},
                {"kind": "stt", "engine_id": "echo", "params": {"mode": "echo"}},
            ],
        },
    )
    pid = r.json()["id"]
    r = client.post(
        f"/api/pipelines/{pid}/run",
        json={"inputs": [{"type": "audio", "path": "/dev/null"}], "model_dir": "/tmp"},
    )
    run_id = r.json()["run_id"]
    # cancel immediately; the run may have finished nothing yet
    r = client.post(f"/api/pipeline-runs/{run_id}/cancel")
    assert r.status_code == 200
    deadline = time.time() + 30
    rec = None
    while time.time() < deadline:
        rec = client.get(f"/api/pipeline-runs/{run_id}").json()
        if rec["status"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.05)
    assert rec["status"] in ("cancelled", "done", "error")


def test_pipeline_unknown_run_404(client):
    r = client.get("/api/pipeline-runs/nope")
    assert r.status_code == 404
    r = client.get("/api/pipelines/0123456789abcdef0123456789abcdef")
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_request"


# ---------------------------------------------------------------- engine status / system status
def test_engine_status_reports_running_and_model(client):
    _run(client, "x")
    d = client.get("/api/engines/echo").json()
    assert d["running"] is True
    # echo manifest declares no models -> model_id "default"
    assert d["loaded_model"] == "default"
    st = client.get("/api/system/status").json()
    assert st["jobs_limit"] == 2
    assert any(e["id"] == "echo" and e["model_id"] == "default" for e in st["running_engines"])


def test_scan_does_not_break_running_engine(client):
    _run(client, "x")
    r = client.post("/api/engines/scan")
    assert r.status_code == 200
    d = client.get("/api/engines/echo").json()
    assert d["running"] is True


def test_job_not_found_is_404(client):
    r = client.get("/api/jobs/nope")
    assert r.status_code == 404
    assert r.json()["code"] == "job_not_found"

# ---------------------------------------------------------------- concurrency (per-engine serialization)
def test_concurrent_jobs_on_same_engine_do_not_interleave(client):
    """Two simultaneous jobs on one engine (default limit = 2) must both succeed.

    Regression: both jobs used to read from the engine's stdout pipe at once, causing
    `RuntimeError: readexactly() called while another coroutine is already waiting` and an
    `internal` error for one of them.
    """
    assert client.get("/api/settings").json()["values"]["max_concurrent_jobs"] == 2
    ids = []
    for text in ("اولین کار", "دومین کار"):
        r = client.post(
            "/api/jobs",
            json={
                "engine_id": "echo",
                "model_dir": "/tmp",
                "params": {"delay_ms": 150},
                "inputs": [{"type": "text", "text": text, "lang": "fa"}],
            },
        )
        assert r.status_code == 200, r.text
        ids.append(r.json()["id"])
    jobs = [_wait_job(client, jid, timeout_s=30) for jid in ids]
    assert [j["status"] for j in jobs] == ["done", "done"], jobs
    assert sorted(j["text"] for j in jobs) == sorted(["اولین کار", "دومین کار"])
    assert all(j["error_code"] is None for j in jobs)


# ---------------------------------------------------------------- logs endpoints (card 17/18)
def test_logs_list_and_read(client):
    log_dir = client.app.state.avakit.supervisor.log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "engine-echo.log").write_text("\n".join(f"line {i}" for i in range(10)) + "\n", encoding="utf-8")
    r = client.get("/api/logs")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["dir"].endswith("/logs")
    names = [f["name"] for f in d["files"]]
    assert "engine-echo.log" in names
    f = next(x for x in d["files"] if x["name"] == "engine-echo.log")
    assert f["size"] > 0 and f["modified_at"] > 0

    r = client.get("/api/logs/engine-echo.log?tail=3")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "engine-echo.log"
    assert body["tail"] == 3
    assert body["total_lines"] == 10
    assert body["lines"] == ["line 7", "line 8", "line 9"]


def test_logs_read_errors(client):
    r = client.get("/api/logs/bad%20name")
    assert r.status_code == 400, r.text
    assert r.json()["code"] == "invalid_request"
    r = client.get("/api/logs/.hidden")
    assert r.status_code == 400, r.text
    r = client.get("/api/logs/does-not-exist.log")
    assert r.status_code == 404, r.text
    assert r.json()["code"] == "not_found"


def test_logs_requires_token(client):
    assert client.get("/api/logs", headers={"X-Avakit-Token": ""}).status_code == 403
