"""API tests: install custom models from a Hugging Face link or a simple zip, then use/delete them."""
import hashlib
import http.server
import io
import json
import shutil
import threading
import time
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from avakit.config import Settings
from avakit.main import create_app

TOKEN = "test-token-custom-models"
H = {"X-Avakit-Token": TOKEN}

COMMIT = "b446ce463298e0b45565b8885c6ab5d74b5e141e"
REPO = "bgub/pokka"


def _git_sha1(data: bytes) -> str:
    h = hashlib.sha1()
    h.update(f"blob {len(data)}\0".encode())
    h.update(data)
    return h.hexdigest()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _HfServer:
    """Fake Hugging Face endpoint: model info, revision, recursive tree and resolve files."""

    def __init__(self, repo: str, files: dict[str, bytes], *, lfs_paths: set[str] | None = None):
        self.repo = repo
        self.files = files
        self.lfs_paths = set(lfs_paths or [])
        self.commit = COMMIT
        self.license_id = "apache-2.0"
        self.model_status = 200
        self.fail_downloads = 0
        self.corrupt_sha = False
        self.requests: list[tuple[str, str | None]] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _json(self, code: int, obj) -> None:
                body = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                path = urlsplit(self.path).path
                outer.requests.append((path, self.headers.get("Range")))
                if path == f"/api/models/{outer.repo}":
                    if outer.model_status != 200:
                        return self._json(outer.model_status, {"error": "nope"})
                    return self._json(
                        200,
                        {"sha": outer.commit, "cardData": {"license": outer.license_id}},
                    )
                if path.startswith(f"/api/models/{outer.repo}/revision/"):
                    rev = path.rsplit("/", 1)[-1]
                    if rev not in ("main", outer.commit):
                        return self._json(404, {"error": "no revision"})
                    # Real HF returns cardData on the revision endpoint too.
                    return self._json(
                        200,
                        {"sha": outer.commit, "cardData": {"license": outer.license_id}},
                    )
                if path.startswith(f"/api/models/{outer.repo}/tree/"):
                    rest = path[len(f"/api/models/{outer.repo}/tree/"):]
                    sha, _, subdir = rest.partition("/")
                    if sha != outer.commit:
                        return self._json(404, {"error": "no commit"})
                    prefix = f"{subdir}/" if subdir else ""
                    entries = []
                    for p, data in outer.files.items():
                        if prefix and not p.startswith(prefix):
                            continue
                        entry = {
                            "type": "file",
                            "path": p,
                            "size": len(data),
                            "oid": _git_sha1(data),
                        }
                        if p in outer.lfs_paths:
                            oid = "0" * 64 if outer.corrupt_sha else _sha256(data)
                            entry["lfs"] = {"oid": oid, "size": len(data)}
                        entries.append(entry)
                    return self._json(200, entries)
                prefix = f"/{outer.repo}/resolve/"
                if path.startswith(prefix):
                    rest = path[len(prefix):]
                    sha, _, rel = rest.partition("/")
                    if sha != outer.commit or rel not in outer.files:
                        return self._json(404, {"error": "no file"})
                    if outer.fail_downloads > 0:
                        outer.fail_downloads -= 1
                        return self._json(500, {"error": "boom"})
                    data = outer.files[rel]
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
                        self.send_header(
                            "Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}"
                        )
                    else:
                        body = data
                        self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self._json(404, {"error": "not found"})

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


HF_FILES = {
    "pokka-q8/config.json": b'{"hidden":1}',
    "pokka-q8/model.safetensors": b"Weights" * 400,
    "pokka-q8/voices/presets/fa.safetensors": b"voice" * 100,
}
HF_LFS = {"pokka-q8/model.safetensors", "pokka-q8/voices/presets/fa.safetensors"}


@pytest.fixture()
def hf_srv():
    with _HfServer(REPO, dict(HF_FILES), lfs_paths=HF_LFS) as s:
        yield s


@pytest.fixture()
def client(tmp_path, echo_engine_dir, hf_srv):
    data_dir = tmp_path / "data"
    dst = data_dir / "engines" / "echo"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(echo_engine_dir, dst)
    app = create_app(
        Settings(port=8765, data_dir=data_dir, hf_endpoint=hf_srv.base),
        token=TOKEN,
        token_provided=True,
    )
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


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


# ---------------------------------------------------------------- Hugging Face
def test_hf_preview_returns_files_commit_and_license(client, hf_srv):
    r = client.post(
        "/api/models/hf/preview",
        json={"url": f"{hf_srv.base}/{REPO}/tree/main/pokka-q8"},
    )
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["repo"] == REPO
    assert p["commit"] == COMMIT
    assert p["subdir"] == "pokka-q8"
    assert p["suggested_model_id"] == "pokka-q8"
    assert p["license"] == "apache-2.0"
    assert p["commercial_use"] is True
    assert [f["name"] for f in p["files"]] == [
        "config.json",
        "model.safetensors",
        "voices/presets/fa.safetensors",
    ]
    assert p["total_bytes"] == sum(len(b) for b in HF_FILES.values())
    by_name = {f["name"]: f for f in p["files"]}
    assert by_name["model.safetensors"]["sha256"] == _sha256(HF_FILES["pokka-q8/model.safetensors"])
    # small non-LFS file: verified by git blob sha1 on download, so no sha256 in the preview
    assert by_name["config.json"]["sha256"] is None
    # nothing was written to disk by a preview
    assert not (Path(client.app.state.avakit.settings.data_dir) / "models" / "echo" / "pokka-q8").exists()


def test_hf_preview_rejects_bad_url_and_unknown_repo(client, hf_srv):
    r = client.post("/api/models/hf/preview", json={"url": "https://example.com/a/b"})
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_input"
    r = client.post("/api/models/hf/preview", json={"url": f"{hf_srv.base}/owner/unknown"})
    assert r.status_code == 404
    assert r.json()["code"] == "model_not_found"
    hf_srv.model_status = 401
    r = client.post("/api/models/hf/preview", json={"url": f"{hf_srv.base}/{REPO}"})
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_model"
    assert "private or gated" in r.json()["message"]


def test_hf_install_downloads_verifies_registers_and_runs_job(client, hf_srv):
    r = client.post(
        "/api/models/hf/install",
        params={"wait": "true"},
        json={
            "url": f"{hf_srv.base}/{REPO}/tree/main/pokka-q8",
            "engine_id": "echo",
            "model_id": "pokka-q8",
        },
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["complete"] is True and d["installed"] is True
    assert d["source"] == "hf" and d["custom"] is True
    assert d["commercial_use"] is True  # inferred from the apache-2.0 card license
    assert d["source_url"].endswith("/tree/main/pokka-q8")
    assert d["state"]["state"] == "installed"
    assert all(f["verified"] for f in d["files"])
    base = Path(client.app.state.avakit.settings.data_dir) / "models" / "echo" / "pokka-q8"
    assert (base / "config.json").read_bytes() == HF_FILES["pokka-q8/config.json"]
    assert (base / "model.safetensors").read_bytes() == HF_FILES["pokka-q8/model.safetensors"]
    assert (base / "voices" / "presets" / "fa.safetensors").read_bytes() == HF_FILES[
        "pokka-q8/voices/presets/fa.safetensors"
    ]
    # in /api/models
    listed = client.get("/api/models").json()["models"]
    assert any(m["engine_id"] == "echo" and m["model_id"] == "pokka-q8" for m in listed)
    # in /api/engines (so every engine/model picker offers it)
    eng = client.get("/api/engines/echo").json()
    assert [m["id"] for m in eng["models"]] == ["pokka-q8"]
    assert eng["models"][0]["custom"] is True
    # a job with model_id (no model_dir) resolves to the installed directory
    r = client.post(
        "/api/jobs",
        json={
            "engine_id": "echo",
            "model_id": "pokka-q8",
            "inputs": [{"type": "text", "text": "سلام"}],
        },
    )
    assert r.status_code == 200, r.text
    job = _wait_job(client, r.json()["id"])
    assert job["status"] == "done", job
    assert job["model_id"] == "pokka-q8"


def test_hf_install_noncommercial_license_marks_usage_type(client, hf_srv):
    hf_srv.license_id = "cc-by-nc-4.0"
    r = client.post(
        "/api/models/hf/preview", json={"url": f"{hf_srv.base}/{REPO}/tree/main/pokka-q8"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["license"] == "cc-by-nc-4.0"
    assert r.json()["commercial_use"] is False
    r = client.post(
        "/api/models/hf/install",
        params={"wait": "true"},
        json={
            "url": f"{hf_srv.base}/{REPO}/tree/main/pokka-q8",
            "engine_id": "echo",
            "model_id": "pokka-q8",
        },
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["commercial_use"] is False and d["license"] == "cc-by-nc-4.0"


def test_hf_install_background_then_poll(client, hf_srv):
    r = client.post(
        "/api/models/hf/install",
        json={
            "url": f"{hf_srv.base}/{REPO}/tree/main/pokka-q8",
            "engine_id": "echo",
            "model_id": "q8-bg",
        },
    )
    assert r.status_code == 200, r.text
    m = _wait_model(client, "echo", "q8-bg")
    assert m["complete"] is True and m["state"]["state"] == "installed"


def test_hf_install_resumes_part_file(client, hf_srv):
    data = HF_FILES["pokka-q8/model.safetensors"]
    base = Path(client.app.state.avakit.settings.data_dir) / "models" / "echo" / "pokka-q8"
    base.mkdir(parents=True, exist_ok=True)
    (base / "model.safetensors.part").write_bytes(data[:100])
    r = client.post(
        "/api/models/hf/install",
        params={"wait": "true"},
        json={
            "url": f"{hf_srv.base}/{REPO}/tree/main/pokka-q8",
            "engine_id": "echo",
            "model_id": "pokka-q8",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["complete"] is True
    ranges = [rng for path, rng in hf_srv.requests if path.endswith("/pokka-q8/model.safetensors")]
    assert "bytes=100-" in ranges


def test_hf_install_retry_after_download_error(client, hf_srv):
    hf_srv.fail_downloads = 1
    r = client.post(
        "/api/models/hf/install",
        params={"wait": "true"},
        json={
            "url": f"{hf_srv.base}/{REPO}/tree/main/pokka-q8",
            "engine_id": "echo",
            "model_id": "pokka-q8",
        },
    )
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["complete"] is False and m["state"]["state"] == "error"
    # retry with the same button: downloads the missing files from the stored file list
    r = client.post("/api/models/echo/pokka-q8/download", params={"wait": "true"}, json={})
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["complete"] is True and m["state"]["state"] == "installed"


def test_hf_install_hash_mismatch_sets_error(client, hf_srv):
    hf_srv.corrupt_sha = True
    r = client.post(
        "/api/models/hf/install",
        params={"wait": "true"},
        json={
            "url": f"{hf_srv.base}/{REPO}/tree/main/pokka-q8",
            "engine_id": "echo",
            "model_id": "pokka-q8",
        },
    )
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["complete"] is False
    assert m["state"]["state"] == "error"
    assert "sha256" in (m["state"]["error"] or "")


def test_hf_install_rejects_manifest_model_id_collision(client, hf_srv):
    data_dir = Path(client.app.state.avakit.settings.data_dir)
    eng = data_dir / "engines" / "echo" / "engine.json"
    manifest = json.loads(eng.read_text(encoding="utf-8"))
    manifest["models"] = [{"id": "m1", "default": True, "files": [{"name": "m.bin"}]}]
    eng.write_text(json.dumps(manifest), encoding="utf-8")
    assert client.post("/api/engines/scan").status_code == 200
    r = client.post(
        "/api/models/hf/install",
        params={"wait": "true"},
        json={
            "url": f"{hf_srv.base}/{REPO}/tree/main/pokka-q8",
            "engine_id": "echo",
            "model_id": "m1",
        },
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_model"


def test_delete_installed_model_removes_files_and_row(client, hf_srv):
    r = client.post(
        "/api/models/hf/install",
        params={"wait": "true"},
        json={
            "url": f"{hf_srv.base}/{REPO}/tree/main/pokka-q8",
            "engine_id": "echo",
            "model_id": "pokka-q8",
        },
    )
    assert r.status_code == 200 and r.json()["complete"] is True
    r = client.delete("/api/models/echo/pokka-q8")
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] is True
    base = Path(client.app.state.avakit.settings.data_dir) / "models" / "echo" / "pokka-q8"
    assert not base.exists()
    assert client.get("/api/models/echo/pokka-q8").status_code == 400
    assert all(m["model_id"] != "pokka-q8" for m in client.get("/api/models").json()["models"])


def test_delete_manifest_model_is_rejected(client):
    data_dir = Path(client.app.state.avakit.settings.data_dir)
    eng = data_dir / "engines" / "echo" / "engine.json"
    manifest = json.loads(eng.read_text(encoding="utf-8"))
    manifest["models"] = [{"id": "m1", "default": True, "files": [{"name": "m.bin"}]}]
    eng.write_text(json.dumps(manifest), encoding="utf-8")
    assert client.post("/api/engines/scan").status_code == 200
    r = client.delete("/api/models/echo/m1")
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_request"


# ---------------------------------------------------------------- zip (simple structure)
def test_install_zip_upload_registers_custom_model(client):
    data = _zip_bytes(
        {
            "my-model/config.json": b"{}",
            "my-model/voices/x.bin": b"abc",
            "my-model/model.json": json.dumps(
                {
                    "id": "my-model",
                    "name": "My Model",
                    "engine": "echo",
                    "license": "MIT",
                    "commercial_use": True,
                }
            ),
        }
    )
    r = client.post(
        "/api/models/install-zip-upload",
        data={"engine_id": "echo", "model_id": "my-model"},
        files={"file": ("my-model.zip", data, "application/zip")},
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["complete"] is True and d["source"] == "zip" and d["custom"] is True
    assert d["name"] == "My Model" and d["license"] == "MIT" and d["commercial_use"] is True
    assert sorted(f["name"] for f in d["files"]) == ["config.json", "voices/x.bin"]
    assert all(f["verified"] and f["expected_sha256"] for f in d["files"])
    base = Path(client.app.state.avakit.settings.data_dir) / "models" / "echo" / "my-model"
    assert (base / "config.json").read_bytes() == b"{}"
    assert (base / "voices" / "x.bin").read_bytes() == b"abc"
    assert not (base / "model.json").exists()
    eng = client.get("/api/engines/echo").json()
    assert "my-model" in [m["id"] for m in eng["models"]]


def test_install_zip_path_uses_model_json_id(client, tmp_path):
    pack = tmp_path / "pack.zip"
    pack.write_bytes(
        _zip_bytes(
            {
                "wrapper/config.json": b"{}",
                "wrapper/model.json": json.dumps(
                    {"id": "meta-id", "engine": "echo", "name": "Meta Model"}
                ),
            }
        )
    )
    r = client.post(
        "/api/models/install-zip",
        json={"engine_id": "echo", "model_id": None, "source_path": str(pack)},
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["model_id"] == "meta-id" and d["name"] == "Meta Model"
    assert d["complete"] is True
    assert [f["name"] for f in d["files"]] == ["config.json"]


def test_install_zip_skips_unsafe_and_hidden_entries(client):
    data = _zip_bytes(
        {
            "../evil.txt": b"x",
            ".DS_Store": b"y",
            "__MACOSX/._a": b"z",
            "clean/.hidden": b"h",
            "clean/../escape.txt": b"e",
            "clean/config.json": b"{}",
        }
    )
    r = client.post(
        "/api/models/install-zip-upload",
        data={"engine_id": "echo", "model_id": "clean-model"},
        files={"file": ("pack.zip", data, "application/zip")},
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert [f["name"] for f in d["files"]] == ["config.json"]
    base = Path(client.app.state.avakit.settings.data_dir) / "models" / "echo" / "clean-model"
    assert [p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file()] == [
        "config.json"
    ]
    assert not (base.parent / "evil.txt").exists()
    assert not (base / "escape.txt").exists()


def test_install_zip_rejects_bad_zip_engine_mismatch_and_manifest_collision(client, tmp_path):
    r = client.post(
        "/api/models/install-zip-upload",
        data={"engine_id": "echo", "model_id": "x"},
        files={"file": ("bad.zip", b"not a zip", "application/zip")},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_input"

    mismatch = _zip_bytes(
        {
            "m/config.json": b"{}",
            "m/model.json": json.dumps({"id": "m", "engine": "other"}),
        }
    )
    r = client.post(
        "/api/models/install-zip-upload",
        data={"engine_id": "echo", "model_id": "m"},
        files={"file": ("m.zip", mismatch, "application/zip")},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_input"
    assert "engine" in r.json()["message"]

    data_dir = Path(client.app.state.avakit.settings.data_dir)
    eng = data_dir / "engines" / "echo" / "engine.json"
    manifest = json.loads(eng.read_text(encoding="utf-8"))
    manifest["models"] = [{"id": "m1", "default": True, "files": [{"name": "m.bin"}]}]
    eng.write_text(json.dumps(manifest), encoding="utf-8")
    assert client.post("/api/engines/scan").status_code == 200
    pack = tmp_path / "collide.zip"
    pack.write_bytes(_zip_bytes({"m1/config.json": b"{}"}))
    r = client.post(
        "/api/models/install-zip",
        json={"engine_id": "echo", "model_id": "m1", "source_path": str(pack)},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_model"


def test_patch_custom_model_usage_type_and_license(client):
    data = _zip_bytes({"m/config.json": b"{}"})
    r = client.post(
        "/api/models/install-zip-upload",
        data={"engine_id": "echo", "model_id": "m"},
        files={"file": ("m.zip", data, "application/zip")},
    )
    assert r.status_code == 200, r.text
    assert r.json()["commercial_use"] is None  # no license info in the zip

    # set non-commercial
    r = client.patch("/api/models/echo/m", json={"commercial_use": False})
    assert r.status_code == 200, r.text
    assert r.json()["commercial_use"] is False
    # set commercial + license
    r = client.patch("/api/models/echo/m", json={"commercial_use": True, "license": "CC BY 4.0"})
    assert r.status_code == 200, r.text
    assert r.json()["commercial_use"] is True and r.json()["license"] == "CC BY 4.0"
    # back to unknown (explicit null)
    r = client.patch("/api/models/echo/m", json={"commercial_use": None})
    assert r.status_code == 200, r.text
    assert r.json()["commercial_use"] is None and r.json()["license"] == "CC BY 4.0"
    listed = {x["model_id"]: x for x in client.get("/api/models").json()["models"]}
    assert listed["m"]["commercial_use"] is None
    # empty body changes nothing
    r = client.patch("/api/models/echo/m", json={})
    assert r.status_code == 200, r.text
    assert r.json()["license"] == "CC BY 4.0"

    # unknown model -> 400 invalid_model
    r = client.patch("/api/models/echo/nope", json={"commercial_use": True})
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_model"
    # manifest models take their license from engine.json and are not editable
    data_dir = Path(client.app.state.avakit.settings.data_dir)
    eng = data_dir / "engines" / "echo" / "engine.json"
    manifest = json.loads(eng.read_text(encoding="utf-8"))
    manifest["models"] = [{"id": "m1", "default": True, "files": [{"name": "m.bin"}]}]
    eng.write_text(json.dumps(manifest), encoding="utf-8")
    assert client.post("/api/engines/scan").status_code == 200
    r = client.patch("/api/models/echo/m1", json={"commercial_use": True})
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_request"


def test_install_zip_requires_token(client):
    data = _zip_bytes({"m/config.json": b"{}"})
    r = client.post(
        "/api/models/install-zip-upload",
        headers={"X-Avakit-Token": ""},
        data={"engine_id": "echo", "model_id": "m"},
        files={"file": ("m.zip", data, "application/zip")},
    )
    assert r.status_code == 403


# ---------------------------------------------------------------- local single-file model (GGUF)
def test_install_local_file_path_registers_custom_model(client, tmp_path):
    data = b"GGUF" + b"x" * 1000
    src = tmp_path / "my-local-q4.gguf"
    src.write_bytes(data)
    r = client.post(
        "/api/models/install-file",
        json={"engine_id": "echo", "model_id": None, "source_path": str(src)},
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["model_id"] == "my-local-q4"
    assert d["complete"] is True and d["installed"] is True
    assert d["source"] == "local" and d["custom"] is True
    assert [f["name"] for f in d["files"]] == ["my-local-q4.gguf"]
    assert d["files"][0]["verified"] is True
    assert d["files"][0]["expected_sha256"] == _sha256(data)
    assert d["files"][0]["expected_size"] == len(data)
    base = Path(client.app.state.avakit.settings.data_dir) / "models" / "echo" / "my-local-q4"
    assert (base / "my-local-q4.gguf").read_bytes() == data
    listed = client.get("/api/models").json()["models"]
    assert any(
        m["engine_id"] == "echo" and m["model_id"] == "my-local-q4" and m["source"] == "local"
        for m in listed
    )
    eng = client.get("/api/engines/echo").json()
    assert "my-local-q4" in [m["id"] for m in eng["models"]]
    # usable in a job with model_id (no explicit model_dir)
    r = client.post(
        "/api/jobs",
        json={
            "engine_id": "echo",
            "model_id": "my-local-q4",
            "inputs": [{"type": "text", "text": "سلام"}],
        },
    )
    assert r.status_code == 200, r.text
    job = _wait_job(client, r.json()["id"])
    assert job["status"] == "done", job
    assert job["model_id"] == "my-local-q4"
    # deleting removes the copied file
    r = client.delete("/api/models/echo/my-local-q4")
    assert r.status_code == 200, r.text
    assert not base.exists()


def test_install_local_file_upload_sanitizes_and_ignores_generic_upload_limit(client, tmp_path):
    # max_upload_bytes caps generic job-input uploads, not model files (a GGUF model is often
    # larger than 512 MB).
    r = client.put("/api/settings", json={"values": {"max_upload_bytes": 1024}})
    assert r.status_code == 200, r.text
    data = b"GGUF-upload" * 100
    r = client.post(
        "/api/models/install-file-upload",
        data={"engine_id": "echo"},
        files={"file": ("../../My Local Model (Q4).GGUF", data, "application/octet-stream")},
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["model_id"] == "My-Local-Model-Q4"
    assert d["complete"] is True and d["source"] == "local"
    assert [f["name"] for f in d["files"]] == ["My_Local_Model_Q4.GGUF"]
    base = (
        Path(client.app.state.avakit.settings.data_dir) / "models" / "echo" / d["model_id"]
    )
    assert (base / "My_Local_Model_Q4.GGUF").read_bytes() == data
    assert not (base.parent / "My Local Model (Q4).GGUF").exists()


def test_install_local_file_validation_and_errors(client, tmp_path):
    # empty upload rejected
    r = client.post(
        "/api/models/install-file-upload",
        data={"engine_id": "echo", "model_id": "empty"},
        files={"file": ("empty.gguf", b"", "application/octet-stream")},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_input"
    # missing path
    r = client.post(
        "/api/models/install-file",
        json={"engine_id": "echo", "source_path": str(tmp_path / "missing.gguf")},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_input"
    # unknown engine
    f = tmp_path / "x.gguf"
    f.write_bytes(b"x")
    r = client.post(
        "/api/models/install-file",
        json={"engine_id": "nope", "source_path": str(f)},
    )
    assert r.status_code == 404
    assert r.json()["code"] == "engine_not_found"
    # requires token
    r = client.post(
        "/api/models/install-file",
        headers={"X-Avakit-Token": ""},
        json={"engine_id": "echo", "source_path": str(f)},
    )
    assert r.status_code == 403
    # manifest model id collision
    data_dir = Path(client.app.state.avakit.settings.data_dir)
    eng = data_dir / "engines" / "echo" / "engine.json"
    manifest = json.loads(eng.read_text(encoding="utf-8"))
    manifest["models"] = [{"id": "m1", "default": True, "files": [{"name": "m.bin"}]}]
    eng.write_text(json.dumps(manifest), encoding="utf-8")
    assert client.post("/api/engines/scan").status_code == 200
    r = client.post(
        "/api/models/install-file",
        json={"engine_id": "echo", "model_id": "m1", "source_path": str(f)},
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_model"
