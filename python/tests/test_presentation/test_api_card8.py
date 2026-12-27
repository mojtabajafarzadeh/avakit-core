"""Card 8 API tests: /api/models list/status/download/import/import-upload, token & error handling,
model_dir auto-resolution for jobs, and manifest-default params in jobs."""
import hashlib
import http.server
import json
import shutil
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from avakit.config import Settings
from avakit.main import create_app

TOKEN = "test-token-card8"
H = {"X-Avakit-Token": TOKEN}


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class _Server:
    def __init__(self, blobs: dict[str, bytes]):
        self.blobs = blobs
        self.requests: list[tuple[str, str | None]] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                name = self.path.lstrip("/")
                outer.requests.append((self.path, self.headers.get("Range")))
                if name not in outer.blobs:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = outer.blobs[name]
                rng = self.headers.get("Range")
                if rng:
                    start = int(rng.split("=")[1].split("-")[0])
                    if start >= len(data):
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{len(data)}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    body = data[start:]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                else:
                    body = data
                    self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


BLOB = b"MODEL-CONTENT-" * 400
BLOB2 = b"SECOND-FILE-" * 100


def _write_echo_with_models(engine_dir: Path, url_base: str) -> None:
    """Turn the echo engine copy into one that declares a model with two files."""
    m = json.loads((engine_dir / "engine.json").read_text(encoding="utf-8"))
    m["models"] = [
        {
            "id": "m1",
            "name": "Test Model",
            "default": True,
            "license": "CC BY-NC 4.0",
            "commercial_use": False,
            "files": [
                {
                    "name": "weights.bin",
                    "url": f"{url_base}/weights.bin",
                    "sha256": _sha(BLOB),
                    "size": len(BLOB),
                },
                {
                    "name": "sub/vocab.json",
                    "url": f"{url_base}/sub/vocab.json",
                    "sha256": _sha(BLOB2),
                    "size": len(BLOB2),
                },
            ],
        },
        {
            "id": "m2",
            "name": "Second Model",
            "default": False,
            "license": "MIT",
            "commercial_use": True,
            "files": [
                {"name": "m2.bin", "sha256": _sha(b"m2"), "size": 2},
            ],
        },
    ]
    (engine_dir / "engine.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")


@pytest.fixture()
def srv():
    with _Server({"weights.bin": BLOB, "sub/vocab.json": BLOB2}) as s:
        yield s


@pytest.fixture()
def client(tmp_path, echo_engine_dir, srv):
    data_dir = tmp_path / "data"
    dst = data_dir / "engines" / "echo"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(echo_engine_dir, dst)
    _write_echo_with_models(dst, srv.base)
    app = create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)
    with TestClient(app, base_url="http://localhost:8765", headers=H) as c:
        yield c


def _wait_job(c: TestClient, job_id: str, timeout_s: float = 20.0) -> dict:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        j = c.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "error", "cancelled"):
            return j
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish: {j}")


def _wait_model(c: TestClient, engine: str, model: str, timeout_s: float = 20.0) -> dict:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        m = c.get(f"/api/models/{engine}/{model}").json()
        if m["complete"] or m["state"]["state"] == "error":
            return m
        time.sleep(0.02)
    raise AssertionError(f"model {engine}/{model} did not finish: {m}")


def test_list_models_shows_status_license_and_files(client, srv):
    r = client.get("/api/models")
    assert r.status_code == 200, r.text
    data = r.json()
    assert [e["id"] for e in data["engines"]] == ["echo"]
    models = {m["model_id"]: m for m in data["models"]}
    assert set(models) == {"m1", "m2"}
    m1 = models["m1"]
    assert m1["engine_id"] == "echo"
    assert m1["default"] is True
    assert m1["license"] == "CC BY-NC 4.0"
    assert m1["commercial_use"] is False
    assert m1["installed"] is False and m1["complete"] is False
    assert [f["name"] for f in m1["files"]] == ["weights.bin", "sub/vocab.json"]
    assert m1["total_bytes"] == len(BLOB) + len(BLOB2)
    assert m1["state"]["state"] == "idle"
    assert m1["active"] is False
    m2 = models["m2"]
    assert m2["commercial_use"] is True
    assert m2["files"][0]["expected_sha256"] == _sha(b"m2")


def test_get_unknown_model_404_and_unknown_engine(client):
    r = client.get("/api/models/echo/nope")
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_model"
    r = client.get("/api/models/nope/m1")
    assert r.status_code == 404
    assert r.json()["code"] == "engine_not_found"


def test_download_endpoint_requires_token(client, srv):
    r = client.post("/api/models/echo/m1/download", headers={"X-Avakit-Token": ""})
    assert r.status_code == 403
    assert r.json()["code"] == "forbidden"
    r = client.post("/api/models/echo/m1/download", json={}, params={"wait": "true"})
    assert r.status_code == 200, r.text


def test_download_wait_true_downloads_all_files(client, srv):
    r = client.post(
        "/api/models/echo/m1/download", headers=H, json={}, params={"wait": "true"}
    )
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["complete"] is True and m["installed"] is True
    assert all(f["verified"] for f in m["files"])
    assert m["files"][0]["sha256"] == _sha(BLOB)
    assert m["files"][1]["sha256"] == _sha(BLOB2)
    assert m["state"]["state"] == "installed"
    assert [req[0] for req in srv.requests] == ["/weights.bin", "/sub/vocab.json"]
    # files are stored in the data dir under models/<engine>/<model>/
    base = Path(client.app.state.avakit.settings.data_dir) / "models" / "echo" / "m1"
    assert (base / "weights.bin").read_bytes() == BLOB
    assert (base / "sub" / "vocab.json").read_bytes() == BLOB2


def test_download_background_then_poll(client, srv):
    r = client.post(
        "/api/models/echo/m1/download", headers=H, json={}, params={"wait": "false"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["model_id"] == "m1"
    m = _wait_model(client, "echo", "m1")
    assert m["complete"] is True
    assert m["state"]["state"] == "installed"


def test_download_single_file_only(client, srv):
    r = client.post(
        "/api/models/echo/m1/download",
        headers=H,
        json={"file": "weights.bin"},
        params={"wait": "true"},
    )
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["installed"] is False and m["complete"] is False
    assert m["files"][0]["present"] and m["files"][0]["verified"]
    assert m["files"][1]["present"] is False
    assert [req[0] for req in srv.requests] == ["/weights.bin"]


def test_download_unknown_file_is_invalid_model(client):
    r = client.post(
        "/api/models/echo/m1/download",
        headers=H,
        json={"file": "nope.bin"},
        params={"wait": "true"},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_model"


def test_download_resumes_part_file(client, srv):
    base = Path(client.app.state.avakit.settings.data_dir) / "models" / "echo" / "m1"
    base.mkdir(parents=True, exist_ok=True)
    (base / "weights.bin.part").write_bytes(BLOB[:1000])
    r = client.post(
        "/api/models/echo/m1/download",
        headers=H,
        json={"file": "weights.bin"},
        params={"wait": "true"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["files"][0]["verified"] is True
    assert srv.requests == [("/weights.bin", "bytes=1000-")]


def test_download_without_url_returns_model_not_found_state(client, srv):
    r = client.post(
        "/api/models/echo/m2/download", headers=H, json={}, params={"wait": "true"}
    )
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["complete"] is False
    assert m["state"]["state"] == "error"
    assert "no url" in (m["state"]["error"] or "")


def test_download_sha_mismatch_reports_error(client, tmp_path, srv):
    # tamper the manifest in the engine dir to expect a different hash
    eng = Path(client.app.state.avakit.settings.data_dir) / "engines" / "echo" / "engine.json"
    m = json.loads(eng.read_text(encoding="utf-8"))
    m["models"][0]["files"][0]["sha256"] = "0" * 64
    eng.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    client.post("/api/engines/scan", headers=H)
    r = client.post(
        "/api/models/echo/m1/download",
        headers=H,
        json={"file": "weights.bin"},
        params={"wait": "true"},
    )
    assert r.status_code == 200, r.text
    m2 = r.json()
    assert m2["complete"] is False
    assert m2["state"]["state"] == "error"
    assert "sha256" in (m2["state"]["error"] or "")
    base = Path(client.app.state.avakit.settings.data_dir) / "models" / "echo" / "m1"
    assert not (base / "weights.bin").exists()
    assert not (base / "weights.bin.part").exists()


def test_import_from_local_path(client, tmp_path):
    src = tmp_path / "weights.bin"
    src.write_bytes(BLOB)
    r = client.post(
        "/api/models/echo/m1/import",
        headers=H,
        json={"file": "weights.bin", "source_path": str(src)},
    )
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["files"][0]["verified"] is True
    assert m["files"][1]["present"] is False
    assert m["complete"] is False
    # no network requests were made for the import
    # (the server is still reachable but import never touches it)
    base = Path(client.app.state.avakit.settings.data_dir) / "models" / "echo" / "m1"
    assert (base / "weights.bin").read_bytes() == BLOB


def test_import_mismatch_and_missing_rejected(client, tmp_path):
    src = tmp_path / "bad.bin"
    src.write_bytes(b"wrong content")
    r = client.post(
        "/api/models/echo/m1/import",
        headers=H,
        json={"file": "weights.bin", "source_path": str(src)},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_model"
    r = client.post(
        "/api/models/echo/m1/import",
        headers=H,
        json={"file": "weights.bin", "source_path": str(tmp_path / "missing.bin")},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_input"


def test_import_upload(client):
    r = client.post(
        "/api/models/echo/m1/import-upload",
        headers=H,
        data={"name": "sub/vocab.json"},
        files={"file": ("vocab.json", BLOB2, "application/json")},
    )
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["files"][1]["verified"] is True
    # wrong content rejected
    r = client.post(
        "/api/models/echo/m1/import-upload",
        headers=H,
        data={"name": "weights.bin"},
        files={"file": ("weights.bin", b"nope", "application/octet-stream")},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_model"
    # path traversal file name rejected (must be one of the manifest names)
    r = client.post(
        "/api/models/echo/m1/import-upload",
        headers=H,
        data={"name": "../evil.bin"},
        files={"file": ("evil.bin", BLOB, "application/octet-stream")},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_model"
    # empty upload rejected
    r = client.post(
        "/api/models/echo/m1/import-upload",
        headers=H,
        data={"name": "weights.bin"},
        files={"file": ("weights.bin", b"", "application/octet-stream")},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_input"


def test_job_without_model_dir_requires_installed_model(client, srv):
    r = client.post(
        "/api/jobs",
        headers=H,
        json={
            "engine_id": "echo",
            "params": {},
            "inputs": [{"type": "text", "text": "سلام"}],
        },
    )
    assert r.status_code == 200, r.text
    job = _wait_job(client, r.json()["id"])
    assert job["status"] == "error"
    assert job["error_code"] == "model_not_found"


def test_job_without_model_dir_uses_installed_model_and_default_params(client, srv):
    r = client.post(
        "/api/models/echo/m1/download", headers=H, json={}, params={"wait": "true"}
    )
    assert r.status_code == 200
    r = client.post(
        "/api/jobs",
        headers=H,
        json={
            "engine_id": "echo",
            "params": {"mode": "letters"},
            "inputs": [{"type": "text", "text": "سلام"}],
        },
    )
    assert r.status_code == 200, r.text
    job = _wait_job(client, r.json()["id"])
    assert job["status"] == "done", job
    assert job["model_id"] == "m1"
    # manifest default threads=4 merged with requested mode=letters
    assert job["params"] == {"threads": 4, "mode": "letters"}
    assert job["text"] == "مالس"
    art = client.get(f"/api/artifacts/{job['artifact_id']}").json()
    assert art["meta"]["params"] == {"threads": 4, "mode": "letters"}
    assert art["meta"]["model_id"] == "m1"


def test_job_without_model_dir_rejects_corrupt_model(client, srv):
    base = Path(client.app.state.avakit.settings.data_dir) / "models" / "echo" / "m1"
    base.mkdir(parents=True, exist_ok=True)
    (base / "weights.bin").write_bytes(b"corrupt")
    (base / "sub").mkdir(parents=True, exist_ok=True)
    (base / "sub" / "vocab.json").write_bytes(b"corrupt")
    r = client.post(
        "/api/jobs",
        headers=H,
        json={"engine_id": "echo", "inputs": [{"type": "text", "text": "x"}]},
    )
    assert r.status_code == 200
    job = _wait_job(client, r.json()["id"])
    assert job["status"] == "error"
    assert job["error_code"] == "model_not_found"


def test_job_explicit_model_dir_still_works(client, srv):
    r = client.post(
        "/api/jobs",
        headers=H,
        json={
            "engine_id": "echo",
            "model_dir": "/tmp",
            "params": {},
            "inputs": [{"type": "text", "text": "ok"}],
        },
    )
    assert r.status_code == 200
    job = _wait_job(client, r.json()["id"])
    assert job["status"] == "done", job


# ---------------------------------------------------------------- model pack (zip) install
def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_import_zip_from_local_path(client, tmp_path):
    pack = tmp_path / "m1-pack.zip"
    pack.write_bytes(_zip_bytes({"weights.bin": BLOB, "sub/vocab.json": BLOB2}))
    r = client.post(
        "/api/models/echo/m1/import-zip", json={"source_path": str(pack)}
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["complete"] is True
    assert d["state"]["state"] == "installed"
    assert all(f["verified"] for f in d["files"])


def test_import_zip_upload(client):
    data = _zip_bytes({"m1/weights.bin": BLOB, "m1/sub/vocab.json": BLOB2})
    r = client.post(
        "/api/models/echo/m1/import-zip-upload",
        files={"file": ("m1-pack.zip", data, "application/zip")},
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["complete"] is True
    assert all(f["verified"] for f in d["files"])


def test_import_zip_upload_rejects_bad_pack_and_keeps_no_tmp(client, tmp_path):
    r = client.post(
        "/api/models/echo/m1/import-zip-upload",
        files={"file": ("bad.zip", b"not a zip", "application/zip")},
    )
    assert r.status_code == 400, r.text
    assert r.json()["code"] == "invalid_input"
    tmp_dir = client.app.state.avakit.tmp_dir
    leftover = list(tmp_dir.glob("model-pack-*")) if tmp_dir.is_dir() else []
    assert leftover == []
    # model not installed
    d = client.get("/api/models/echo/m1").json()
    assert d["complete"] is False


def test_import_zip_unknown_engine_and_model(client, tmp_path):
    pack = tmp_path / "p.zip"
    pack.write_bytes(_zip_bytes({"weights.bin": BLOB}))
    r = client.post("/api/models/nope/m1/import-zip", json={"source_path": str(pack)})
    assert r.status_code == 404
    assert r.json()["code"] == "engine_not_found"
    r = client.post("/api/models/echo/nope/import-zip", json={"source_path": str(pack)})
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_model"


def test_import_zip_requires_token(client, tmp_path):
    pack = tmp_path / "p.zip"
    pack.write_bytes(_zip_bytes({"weights.bin": BLOB}))
    r = client.post(
        "/api/models/echo/m1/import-zip",
        headers={"X-Avakit-Token": ""},
        json={"source_path": str(pack)},
    )
    assert r.status_code == 403


def test_job_uses_model_installed_from_zip(client, tmp_path):
    pack = tmp_path / "m1-pack.zip"
    pack.write_bytes(_zip_bytes({"weights.bin": BLOB, "sub/vocab.json": BLOB2}))
    r = client.post("/api/models/echo/m1/import-zip", json={"source_path": str(pack)})
    assert r.status_code == 200, r.text
    r = client.post(
        "/api/jobs",
        headers=H,
        json={
            "engine_id": "echo",
            "params": {},
            "inputs": [{"type": "text", "text": "سلام", "lang": "fa"}],
        },
    )
    assert r.status_code == 200, r.text
    j = _wait_job(client, r.json()["id"])
    assert j["status"] == "done", j
