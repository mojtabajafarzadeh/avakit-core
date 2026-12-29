"""Translate kind, addon API and translate artifact/pipeline integration tests."""
import gzip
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

TOKEN = "test-token-translate"
H = {"X-Avakit-Token": TOKEN}


def _sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class _Server:
    def __init__(self, blobs: dict[str, bytes]):
        self.blobs = blobs
        self.requests: list[str] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                name = self.path.lstrip("/")
                outer.requests.append(name)
                if name not in outer.blobs:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = outer.blobs[name]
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


def _gz_spec(name: str, raw: bytes, base_url: str) -> dict:
    gz = gzip.compress(raw)
    return {
        "name": name,
        "url": f"{base_url}/{name}.gz",
        "sha256": _sha256(gz),
        "size": len(gz),
        "uncompressed_sha256": _sha256(raw),
        "uncompressed_size": len(raw),
    }, gz


def _prepare_engine(data_dir: Path, echo_engine_dir: Path, blobs: dict[str, bytes], base_url: str) -> None:
    dst = data_dir / "engines" / "echo"
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy(echo_engine_dir / "engine.json", dst / "engine.json")
    shutil.copy(echo_engine_dir / "engine-echo", dst / "engine-echo")
    (dst / "engine-echo").chmod(0o755)
    manifest = json.loads((dst / "engine.json").read_text(encoding="utf-8"))
    manifest["kind"] = "translate"
    manifest["params"]["source_lang"] = {
        "type": "enum",
        "default": "fa",
        "options": ["fa", "en", "xx"],
        "option_labels": {"fa": "فارسی (Persian)", "en": "English", "xx": "XX Language"},
        "label": "زبان مبدأ",
    }
    manifest["params"]["target_lang"] = {
        "type": "enum",
        "default": "en",
        "options": ["fa", "en", "xx"],
        "option_labels": {"fa": "فارسی (Persian)", "en": "English", "xx": "XX Language"},
        "label": "زبان مقصد",
    }
    specs = []
    for name, raw in [("core.ttpack", b"core-data" * 20), ("fa.ttpack", b"fa-data" * 20), ("en.ttpack", b"en-data" * 20)]:
        spec, gz = _gz_spec(name, raw, base_url)
        blobs[f"{name}.gz"] = gz
        specs.append(spec)
    addon_spec, addon_gz = _gz_spec("xx.ttpack", b"xx-data" * 20, base_url)
    blobs["xx.ttpack.gz"] = addon_gz
    manifest["models"] = [
        {
            "id": "default",
            "default": True,
            "files": specs,
            "addons": [{"id": "xx", "name": "XX Language", "files": [addon_spec]}],
        }
    ]
    (dst / "engine.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")


@pytest.fixture()
def client(tmp_path, echo_engine_dir):
    blobs: dict[str, bytes] = {}
    with _Server(blobs) as srv:
        data_dir = tmp_path / "data"
        _prepare_engine(data_dir, echo_engine_dir, blobs, srv.base)
        app = create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)
        with TestClient(app, base_url="http://localhost:8765", headers=H) as c:
            yield c, srv


def _wait_job(client: TestClient, job_id: str, timeout_s: float = 20.0) -> dict:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("done", "error", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish: {job}")


def test_engine_descriptor_and_addon_download_remove(client):
    c, srv = client
    eng = c.get("/api/engines/echo").json()
    assert eng["kind"] == "translate"
    assert eng["params"]["source_lang"]["option_labels"]["fa"] == "فارسی (Persian)"
    assert eng["models"][0]["addons"][0]["id"] == "xx"

    m = c.get("/api/models/echo/default").json()
    assert [a["id"] for a in m["addons"]] == ["xx"]
    assert m["addons"][0]["complete"] is False
    assert m["addons"][0]["state"]["state"] == "idle"

    r = c.post("/api/models/echo/default/addons/xx/download", params={"wait": "true"})
    assert r.status_code == 200, r.text
    d = r.json()
    addon = d["addons"][0]
    assert addon["complete"] is True and addon["installed"] is True
    assert addon["state"]["state"] == "installed"
    assert addon["files"][0]["name"] == "xx.ttpack"
    base = Path(c.app.state.avakit.settings.data_dir) / "models" / "echo" / "default"
    assert (base / "xx.ttpack").read_bytes() == b"xx-data" * 20
    assert srv.requests[-1] == "xx.ttpack.gz"

    r = c.delete("/api/models/echo/default/addons/xx")
    assert r.status_code == 200, r.text
    after = c.get("/api/models/echo/default").json()["addons"][0]
    assert after["complete"] is False and after["installed"] is False
    assert not (base / "xx.ttpack").exists()

    r = c.post("/api/models/echo/default/addons/nope/download", params={"wait": "true"})
    assert r.status_code == 400 and r.json()["code"] == "invalid_model"


def test_translate_job_and_pipeline_create_text_artifacts(client):
    c, _srv = client
    r = c.post(
        "/api/jobs",
        json={
            "engine_id": "echo",
            "model_dir": "/tmp",
            "params": {},
            "inputs": [{"type": "text", "text": "سلام دنیا"}],
        },
    )
    assert r.status_code == 200, r.text
    job = _wait_job(c, r.json()["id"])
    assert job["status"] == "done", job
    assert job["text"] == "سلام دنیا"
    art = c.get(f"/api/artifacts/{job['artifact_id']}").json()
    assert art["kind"] == "text"
    assert art["meta"]["engine_kind"] == "translate"
    assert c.get(f"/api/artifacts/{job['artifact_id']}/content").text == "سلام دنیا"

    r = c.post(
        "/api/pipelines",
        json={"name": "ترجمه", "steps": [{"kind": "translate", "engine_id": "echo"}]},
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    r = c.post(
        f"/api/pipelines/{pid}/run",
        json={"inputs": [{"type": "text", "text": "متن آزمایشی"}], "model_dir": "/tmp"},
    )
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    deadline = time.time() + 20
    rec = None
    while time.time() < deadline:
        rec = c.get(f"/api/pipeline-runs/{run_id}").json()
        if rec["status"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.02)
    assert rec is not None and rec["status"] == "done", rec
    assert rec["steps"][0]["kind"] == "translate"
    assert rec["steps"][0]["text"] == "متن آزمایشی"
    art = c.get(f"/api/artifacts/{rec['artifacts'][0]}").json()
    assert art["kind"] == "text" and art["meta"]["engine_kind"] == "translate"
