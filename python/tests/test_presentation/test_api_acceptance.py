"""Acceptance checks from PLAN §8 that go through the real host API:
- a crashed engine does not take down the server/UI and the engine is restarted once;
- a new engine is added just by copying its folder into data/engines;
- user paths with Persian letters and spaces work end-to-end.
"""
import os
import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from avakit.config import Settings
from avakit.main import create_app

TOKEN = "test-token-accept"
H = {"X-Avakit-Token": TOKEN}


@pytest.fixture()
def client(tmp_path, echo_engine_dir):
    data_dir = tmp_path / "data"
    (data_dir / "engines").mkdir(parents=True)
    shutil.copytree(echo_engine_dir, data_dir / "engines" / "echo")
    app = create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)
    with TestClient(app, base_url="http://localhost:8765", headers=H) as c:
        yield c


def _wait_job(c: TestClient, jid: str, timeout_s: float = 30.0) -> dict:
    deadline = time.time() + timeout_s
    j = None
    while time.time() < deadline:
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("done", "error", "cancelled"):
            return j
        time.sleep(0.02)
    raise AssertionError(f"job {jid} did not finish: {j}")


def _post_job(c: TestClient, text: str, params: dict | None = None, model_dir: str = "/tmp") -> dict:
    r = c.post(
        "/api/jobs",
        json={
            "engine_id": "echo",
            "model_dir": model_dir,
            "params": params or {},
            "inputs": [{"type": "text", "text": text, "lang": "fa"}],
        },
    )
    assert r.status_code == 200, r.text
    return _wait_job(c, r.json()["id"])


# ---------------------------------------------------------------- engine crash isolation
def test_killed_idle_engine_is_restarted_by_next_job(client):
    state = client.app.state.avakit
    first = _post_job(client, "قبل از crash")
    assert first["status"] == "done", first
    ep = state.supervisor._processes["echo"]
    old_pid = ep.proc.pid
    os.kill(old_pid, 9)
    deadline = time.time() + 10
    while ep.proc.returncode is None and time.time() < deadline:
        time.sleep(0.02)
    assert ep.proc.returncode == -9

    # server and API still answer while the engine process is dead
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/engines").status_code == 200
    assert client.get(f"/api/jobs/{first['id']}").status_code == 200

    # the next job transparently starts a fresh engine process
    after = _post_job(client, "بعد از crash")
    assert after["status"] == "done", after
    assert after["text"] == "بعد از crash"
    ep2 = state.supervisor._processes["echo"]
    assert ep2 is not ep
    assert ep2.proc.pid != old_pid
    assert ep2.proc.returncode is None


def test_engine_crash_mid_job_errors_job_restarts_once_and_server_stays_up(client):
    state = client.app.state.avakit
    wav = _wav(state.tmp_dir.parent / "in.wav")
    r = client.post(
        "/api/jobs",
        json={
            "engine_id": "echo",
            "model_dir": "/tmp",
            "params": {"delay_ms": 800},
            "inputs": [{"type": "audio", "path": str(wav)}],
        },
    )
    assert r.status_code == 200, r.text
    jid = r.json()["id"]
    # wait until the engine is actually busy processing this job, then kill it
    deadline = time.time() + 15
    ep = None
    while time.time() < deadline:
        ep = state.supervisor._processes.get("echo")
        if ep is not None and ep.proc.returncode is None and ep.busy:
            break
        time.sleep(0.005)
    assert ep is not None and ep.busy, "job never became busy"
    old_pid = ep.proc.pid
    os.kill(old_pid, 9)
    job = _wait_job(client, jid, timeout_s=30)
    assert job["status"] == "error", job
    assert job["error_code"] == "engine_crashed", job

    # server still alive; the supervisor restarted the engine once
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/engines").status_code == 200
    deadline = time.time() + 10
    while time.time() < deadline:
        cur = state.supervisor._processes.get("echo")
        if cur is not None and cur is not ep and cur.proc.returncode is None:
            break
        time.sleep(0.02)
    cur = state.supervisor._processes.get("echo")
    assert cur is not None and cur is not ep and cur.proc.returncode is None
    assert cur.proc.pid != old_pid

    # and the next job succeeds on the restarted engine
    ok = _post_job(client, "پس از kill")
    assert ok["status"] == "done", ok
    assert ok["text"] == "پس از kill"


def _wav(path: Path) -> Path:
    import struct
    import wave

    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(struct.pack("<1600h", *([0] * 1600)))
    return path


# ---------------------------------------------------------------- copy folder = new engine
def test_copying_engine_folder_adds_engine_without_restart(tmp_path, echo_engine_dir):
    """PLAN card 5 / §8: copying the engine folder into data/engines is enough; the running
    server discovers it with POST /api/engines/scan and runs it, with no code change."""
    data_dir = tmp_path / "data-copy"
    (data_dir / "engines").mkdir(parents=True)
    app = create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)
    with TestClient(app, base_url="http://localhost:8765", headers=H) as c:
        assert c.get("/api/engines").json()["engines"] == []
        shutil.copytree(echo_engine_dir, data_dir / "engines" / "echo")
        r = c.post("/api/engines/scan")
        assert r.status_code == 200, r.text
        ids = [e["id"] for e in r.json()["engines"]]
        assert ids == ["echo"]
        r = c.post(
            "/api/jobs",
            json={
                "engine_id": "echo",
                "model_dir": "/tmp",
                "params": {},
                "inputs": [{"type": "text", "text": "سلام از هسته کپی", "lang": "fa"}],
            },
        )
        assert r.status_code == 200, r.text
        job = _wait_job(c, r.json()["id"])
        assert job["status"] == "done", job
        assert job["text"] == "سلام از هسته کپی"


# ---------------------------------------------------------------- Persian path with spaces
def test_persian_path_with_spaces(client, tmp_path):
    folder = tmp_path / "پوشه تست با فاصله"
    folder.mkdir()
    wav = _wav(folder / "صدای آزمایشی.wav")
    r = client.post(
        "/api/jobs",
        json={
            "engine_id": "echo",
            "model_dir": "/tmp",
            "params": {},
            "inputs": [{"type": "audio", "path": str(wav)}],
        },
    )
    assert r.status_code == 200, r.text
    job = _wait_job(client, r.json()["id"])
    assert job["status"] == "done", job
    assert "audio_frames=1" in job["text"]

    # text artifact saved in the artifacts dir; using Persian text works
    tjob = _post_job(client, "متن فارسی با نیم‌فاصله و فاصله")
    assert tjob["status"] == "done", tjob
    assert tjob["text"] == "متن فارسی با نیم‌فاصله و فاصله"
    assert tjob["artifact_id"]


# ------------------------------------------------------------ CPU feature check (engine-sdk)
def test_engine_cpu_check_exits_with_readable_error(tmp_path, echo_engine_dir):
    """An engine on a CPU without AVX2 exits with code 78 and a readable message on stderr.
    Simulated by building a tiny script-based engine? No: the check is inside engine-sdk and
    reads the real CPU. We verify the override env and the exit path via the real echo binary
    by checking the log format when the check would fail is covered in Rust unit tests; here we
    check an executable that exits 78 with a message gives a readable start error."""
    engine_dir = tmp_path / "fake-engines" / "echo"
    shutil.copytree(echo_engine_dir, engine_dir)
    exe = engine_dir / "engine-echo"
    exe.write_text(
        "#!/bin/sh\necho '[echo] CPU check failed: CPU does not support AVX2.' >&2\nexit 78\n",
        encoding="utf-8",
    )
    os.chmod(exe, 0o755)
    data_dir = tmp_path / "data-fake"
    (data_dir / "engines").mkdir(parents=True)
    shutil.copytree(engine_dir, data_dir / "engines" / "echo")
    app = create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)
    with TestClient(app, base_url="http://localhost:8765", headers=H) as c:
        r = c.post(
            "/api/jobs",
            json={
                "engine_id": "echo",
                "model_dir": "/tmp",
                "params": {},
                "inputs": [{"type": "text", "text": "x"}],
            },
        )
        assert r.status_code == 200, r.text
        job = _wait_job(c, r.json()["id"])
        assert job["status"] == "error", job
        assert job["error_code"] == "engine_start_failed", job
        assert "exited with code 78" in job["error_message"], job
        assert "CPU does not support AVX2" in job["error_message"], job
