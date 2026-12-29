"""ModelManager add-on tests: status, gzip/git_sha1 download, resume, remove."""
import asyncio
import gzip
import hashlib
import http.server
import threading
from pathlib import Path

import pytest

from avakit.domain.engine import EngineDescriptor, EngineManifest
from avakit.domain.errors import DomainError, ErrorCode
from avakit.infrastructure.db import Database, SCHEMA_VERSION
from avakit.infrastructure.model_manager import ModelManager


def _git_sha1(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode("ascii") + data).hexdigest()


def _pack(name: str, url: str, raw: bytes) -> dict:
    gz = gzip.compress(raw)
    return {
        "name": name,
        "url": url,
        "git_sha1": _git_sha1(gz),
        "size": len(gz),
        "uncompressed_size": len(raw),
    }


class _Server:
    def __init__(self, blobs: dict[str, bytes]):
        self.blobs = blobs
        self.requests: list[tuple[str, str | None]] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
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
                    self.send_header(
                        "Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}"
                    )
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


def _descriptor(base_url: str) -> tuple[EngineDescriptor, dict[str, bytes]]:
    core_raw = b"CORE-" * 100
    fa_raw = b"FA-" * 100
    xx_raw = b"XX-" * 100
    yy_raw = b"YY-" * 100
    blobs: dict[str, bytes] = {}
    def add(name: str, raw: bytes) -> dict:
        gz = gzip.compress(raw)
        blobs[f"{name}.gz"] = gz
        return _pack(name, f"{base_url}/{name}.gz", raw)

    manifest = EngineManifest.from_dict(
        {
            "protocol": 1,
            "id": "tr",
            "version": "0.1.0",
            "kind": "translate",
            "exec": "engine-tr",
            "models": [
                {
                    "id": "default",
                    "default": True,
                    "license": "Apache-2.0",
                    "commercial_use": True,
                    "files": [add("core.ttpack", core_raw), add("fa.ttpack", fa_raw)],
                    "addons": [
                        {
                            "id": "xx",
                            "name": "Language XX",
                            "files": [
                                add("xx.ttpack", xx_raw),
                                add("xx_in.ttpack", xx_raw),
                            ],
                        },
                        {
                            "id": "yy",
                            "name": "Language YY",
                            "files": [add("yy.ttpack", yy_raw)],
                        },
                    ],
                }
            ],
        }
    )
    return EngineDescriptor(manifest=manifest, engine_dir=Path("/tmp/tr")), blobs


def test_migration_7_creates_addon_state(tmp_path):
    db = Database(tmp_path / "avakit.db")
    assert SCHEMA_VERSION >= 7
    cols = [r["name"] for r in db.conn.execute("PRAGMA table_info(model_addon_state)").fetchall()]
    assert set(cols) == {
        "engine_id",
        "model_id",
        "addon_id",
        "state",
        "total_bytes",
        "downloaded_bytes",
        "error",
        "updated_at",
    }
    db.close()


def test_addon_download_decompresses_and_verifies_then_remove(tmp_path):
    db = Database(tmp_path / "avakit.db")
    mgr = ModelManager(db, tmp_path / "models")
    # Build URLs after the server picks its port.
    with _Server({}) as srv:
        desc, blobs = _descriptor(srv.base)
        srv.blobs.update(blobs)
        st = mgr.model_status(desc, desc.manifest.models[0])
        assert st.complete is False
        assert [a.id for a in st.addons] == ["xx", "yy"]
        assert all(not a.installed and not a.complete and a.active is False for a in st.addons)
        assert st.addons[0].total_bytes > 0
        assert st.to_dict()["addons"][0]["state"]["state"] == "idle"

        addon = asyncio.run(mgr.download_addon(desc, "default", "xx"))
        assert addon.complete and addon.installed and addon.problem is None
        assert addon.state["state"] == "installed"
        base = mgr.model_dir("tr", "default")
        assert (base / "xx.ttpack").read_bytes() == b"XX-" * 100
        assert (base / "xx_in.ttpack").read_bytes() == b"XX-" * 100
        # base model remains incomplete; addon status is still shown
        status = mgr.model_status(desc, desc.manifest.models[0])
        assert status.complete is False
        assert {a.id: a.complete for a in status.addons} == {"xx": True, "yy": False}
        # re-download is a no-op (already valid)
        before = len(srv.requests)
        again = asyncio.run(mgr.download_addon(desc, "default", "xx"))
        assert again.complete and len(srv.requests) == before
        # remove deletes the addon files and state
        removed = mgr.remove_addon(desc, "default", "xx")
        assert not removed.complete and not removed.installed
        assert not (base / "xx.ttpack").exists()
        assert not (base / "xx_in.ttpack").exists()
        assert mgr.get_addon_state("tr", "default", "xx")["state"] == "idle"
        # unknown addon/model
        with pytest.raises(DomainError) as ei:
            mgr.remove_addon(desc, "default", "nope")
        assert ei.value.code == ErrorCode.INVALID_MODEL
        with pytest.raises(DomainError) as ei:
            asyncio.run(mgr.download_addon(desc, "nope", "xx"))
        assert ei.value.code == ErrorCode.INVALID_MODEL
    db.close()


def test_addon_download_resumes_and_retries_after_error(tmp_path):
    db = Database(tmp_path / "avakit.db")
    mgr = ModelManager(db, tmp_path / "models")
    with _Server({}) as srv:
        desc, blobs = _descriptor(srv.base)
        srv.blobs.update(blobs)
        # Pre-create a partial file for the first addon file; download should resume and verify.
        base = mgr.model_dir("tr", "default")
        base.mkdir(parents=True, exist_ok=True)
        target = base / "xx.ttpack"
        gz = blobs["xx.ttpack.gz"]
        raw = gzip.decompress(gz)
        part_len = len(gz) // 2
        (base / "xx.ttpack.part").write_bytes(gz[:part_len])
        addon = asyncio.run(mgr.download_addon(desc, "default", "xx"))
        assert addon.complete
        assert target.read_bytes() == raw
        assert srv.requests[0] == ("/xx.ttpack.gz", f"bytes={part_len}-")
        assert srv.requests[1][0] == "/xx_in.ttpack.gz"

        # Error case: wrong server content leaves state error and no stored file.
        mgr.remove_addon(desc, "default", "yy")
        srv.blobs["yy.ttpack.gz"] = gzip.compress(b"WRONG-" * 100)
        with pytest.raises(DomainError) as ei:
            asyncio.run(mgr.download_addon(desc, "default", "yy"))
        assert ei.value.code == ErrorCode.MODEL_LOAD_FAILED
        assert not (base / "yy.ttpack").exists()
        state = mgr.get_addon_state("tr", "default", "yy")
        assert state["state"] == "error"
        assert state["error"]
    db.close()
