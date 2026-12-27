"""ModelManager tests: status/verification, resumable download (Range), SHA-256 mismatch,
local import, .gz handling with uncompressed_sha256/size, path safety, persistence."""
import asyncio
import gzip
import hashlib
import http.server as _http_server
import threading
import time
from pathlib import Path

import httpx
import pytest

from avakit.domain.engine import EngineDescriptor, EngineManifest
from avakit.domain.errors import DomainError, ErrorCode
from avakit.infrastructure.db import Database
from avakit.infrastructure.model_manager import ModelManager, verify_file


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _descriptor(files: list[dict], model_id: str = "m1", engine_id: str = "eng1") -> EngineDescriptor:
    manifest = EngineManifest.from_dict(
        {
            "protocol": 1,
            "id": engine_id,
            "version": "0.1.0",
            "kind": "stt",
            "exec": "engine-eng1",
            "accepts": [{"type": "text"}],
            "models": [
                {
                    "id": model_id,
                    "default": True,
                    "license": "MIT",
                    "commercial_use": True,
                    "files": files,
                }
            ],
        }
    )
    return EngineDescriptor(manifest=manifest, engine_dir=Path("/tmp/eng1"))


class _RangeHTTPServer:
    """Tiny HTTP server with Range support and request logging."""

    def __init__(self, blobs: dict[str, bytes], ignore_range: bool = False):
        self.blobs = blobs
        self.ignore_range = ignore_range
        self.requests: list[dict] = []
        outer = self

        class Handler(_http_server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # noqa: D401 - silence
                pass

            def do_GET(self):  # noqa: N802
                name = self.path.lstrip("/")
                outer.requests.append(
                    {"path": self.path, "range": self.headers.get("Range")}
                )
                if name not in outer.blobs:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = outer.blobs[name]
                rng = self.headers.get("Range")
                if rng and not outer.ignore_range:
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
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
                self.wfile.write(body)

        self.httpd = _http_server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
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


@pytest.fixture()
def mgr(tmp_path: Path):
    db = Database(tmp_path / "avakit.db")
    m = ModelManager(db, tmp_path / "models")
    yield m
    db.close()


def test_migration_v2_creates_model_state(tmp_path):
    from avakit.infrastructure.db import SCHEMA_VERSION

    db = Database(tmp_path / "avakit.db")
    assert db.schema_version() == SCHEMA_VERSION >= 2
    cols = [r["name"] for r in db.conn.execute("PRAGMA table_info(model_state)").fetchall()]
    assert set(cols) == {
        "engine_id",
        "model_id",
        "state",
        "total_bytes",
        "downloaded_bytes",
        "error",
        "updated_at",
    }
    db.close()


def test_verify_file_sha_and_size(tmp_path):
    from avakit.domain.engine import ModelFile

    p = tmp_path / "a.bin"
    data = b"hello world"
    p.write_bytes(data)
    ok, digest, problem = verify_file(
        p, ModelFile(name="a.bin", sha256=_sha(data), size=len(data))
    )
    assert ok and digest == _sha(data) and problem is None
    ok, digest, problem = verify_file(p, ModelFile(name="a.bin", sha256="0" * 64))
    assert not ok and "sha256" in problem
    ok, digest, problem = verify_file(p, ModelFile(name="a.bin", sha256=_sha(data), size=5))
    assert not ok and "size" in problem
    ok, digest, problem = verify_file(tmp_path / "missing.bin", ModelFile(name="missing.bin"))
    assert not ok and problem == "file missing"


def test_verify_gz_uncompressed(tmp_path):
    from avakit.domain.engine import ModelFile

    raw = b"TZF3" + b"x" * 1000
    gz = gzip.compress(raw)
    p = tmp_path / "en-fa.tzf.gz"
    p.write_bytes(gz)
    spec = ModelFile(
        name="en-fa.tzf.gz",
        sha256=_sha(gz),
        size=len(gz),
        uncompressed_sha256=_sha(raw),
        uncompressed_size=len(raw),
    )
    ok, digest, problem = verify_file(p, spec)
    assert ok, problem
    assert digest == _sha(gz)
    bad = ModelFile(
        name="en-fa.tzf.gz",
        sha256=_sha(gz),
        size=len(gz),
        uncompressed_sha256="1" * 64,
        uncompressed_size=len(raw),
    )
    ok, _, problem = verify_file(p, bad)
    assert not ok and "uncompressed sha256" in problem
    bad_size = ModelFile(
        name="en-fa.tzf.gz",
        sha256=_sha(gz),
        size=len(gz),
        uncompressed_size=len(raw) + 1,
    )
    ok, _, problem = verify_file(p, bad_size)
    assert not ok and "uncompressed size" in problem


def test_verify_gz_non_gzip_content(tmp_path):
    from avakit.domain.engine import ModelFile

    p = tmp_path / "x.gz"
    p.write_bytes(b"not gzip at all")
    spec = ModelFile(name="x.gz", uncompressed_sha256="0" * 64)
    ok, _, problem = verify_file(p, spec)
    assert not ok and "not gzip" in problem


def test_status_missing_then_installed(tmp_path, mgr):
    data = b"model-bytes" * 10
    desc = _descriptor([{"name": "m.bin", "sha256": _sha(data), "size": len(data)}])
    st = mgr.engine_models(desc)[0]
    assert st.installed is False and st.complete is False
    f = st.files[0]
    assert f.present is False and f.expected_sha256 == _sha(data) and f.size is None
    assert st.total_bytes == len(data)
    # create the file manually -> complete
    d = mgr.file_path("eng1", "m1", "m.bin")
    d.parent.mkdir(parents=True, exist_ok=True)
    d.write_bytes(data)
    st = mgr.engine_models(desc)[0]
    assert st.installed and st.complete and st.problem is None
    assert st.files[0].sha256 == _sha(data)
    assert mgr.model_dir_if_installed(desc, "m1") == st.dir


def test_status_corrupt_file_detected(tmp_path, mgr):
    data = b"expected"
    desc = _descriptor([{"name": "m.bin", "sha256": _sha(data), "size": len(data)}])
    d = mgr.file_path("eng1", "m1", "m.bin")
    d.parent.mkdir(parents=True, exist_ok=True)
    d.write_bytes(b"corrupt!")
    st = mgr.engine_models(desc)[0]
    assert st.installed is True and st.complete is False
    assert "sha256" in (st.files[0].problem or "")
    assert mgr.model_dir_if_installed(desc, "m1") is None


def test_download_new_file(mgr):
    data = b"A" * 5000
    with _RangeHTTPServer({"m.bin": data}) as srv:
        desc = _descriptor(
            [{"name": "m.bin", "url": f"{srv.base}/m.bin", "sha256": _sha(data), "size": len(data)}]
        )
        st = asyncio.run(mgr.download_model(desc, "m1"))
        assert st.complete and st.installed
        assert mgr.file_path("eng1", "m1", "m.bin").read_bytes() == data
        assert mgr.get_state("eng1", "m1")["state"] == "installed"
        assert srv.requests == [{"path": "/m.bin", "range": None}]


def test_download_resumes_from_part(mgr):
    data = b"B" * 10000
    part = mgr.file_path("eng1", "m1", "m.bin")
    part.parent.mkdir(parents=True, exist_ok=True)
    (part.parent / "m.bin.part").write_bytes(data[:4000])
    with _RangeHTTPServer({"m.bin": data}) as srv:
        desc = _descriptor(
            [{"name": "m.bin", "url": f"{srv.base}/m.bin", "sha256": _sha(data), "size": len(data)}]
        )
        st = asyncio.run(mgr.download_model(desc, "m1"))
        assert st.complete
        assert mgr.file_path("eng1", "m1", "m.bin").read_bytes() == data
        assert srv.requests == [{"path": "/m.bin", "range": "bytes=4000-"}]
        assert not (part.parent / "m.bin.part").exists()


def test_download_server_ignores_range_restarts(mgr):
    data = b"C" * 3000
    target = mgr.file_path("eng1", "m1", "m.bin")
    target.parent.mkdir(parents=True, exist_ok=True)
    (target.parent / "m.bin.part").write_bytes(data[:1000])
    with _RangeHTTPServer({"m.bin": data}, ignore_range=True) as srv:
        desc = _descriptor(
            [{"name": "m.bin", "url": f"{srv.base}/m.bin", "sha256": _sha(data), "size": len(data)}]
        )
        st = asyncio.run(mgr.download_model(desc, "m1"))
        assert st.complete
        assert target.read_bytes() == data


def test_download_truncated_transfer_keeps_part_then_resumes(mgr):
    data = b"D" * 8000
    with _RangeHTTPServer({"m.bin": data[:5000]}) as srv:  # server sends a short file
        desc = _descriptor(
            [{"name": "m.bin", "url": f"{srv.base}/m.bin", "sha256": _sha(data), "size": len(data)}]
        )
        with pytest.raises(DomainError) as ei:
            asyncio.run(mgr.download_model(desc, "m1"))
        assert ei.value.code == ErrorCode.MODEL_LOAD_FAILED
        part = mgr.file_path("eng1", "m1", "m.bin").with_name("m.bin.part")
        # short transfer (< expected size) stays on disk to be resumed
        assert part.is_file() and part.stat().st_size == 5000
        assert mgr.get_state("eng1", "m1")["state"] == "error"
        assert "size" in (mgr.get_state("eng1", "m1")["error"] or "")
    with _RangeHTTPServer({"m.bin": data}) as srv2:
        desc = _descriptor(
            [{"name": "m.bin", "url": f"{srv2.base}/m.bin", "sha256": _sha(data), "size": len(data)}]
        )
        st = asyncio.run(mgr.download_model(desc, "m1"))
        assert st.complete
        assert mgr.file_path("eng1", "m1", "m.bin").read_bytes() == data
        assert srv2.requests == [{"path": "/m.bin", "range": "bytes=5000-"}]


def test_download_hash_mismatch_deletes_complete_part(mgr):
    data = b"E" * 4000
    wrong = b"F" * 4000
    with _RangeHTTPServer({"m.bin": wrong}) as srv:
        desc = _descriptor(
            [{"name": "m.bin", "url": f"{srv.base}/m.bin", "sha256": _sha(data), "size": len(data)}]
        )
        with pytest.raises(DomainError) as ei:
            asyncio.run(mgr.download_model(desc, "m1"))
        assert ei.value.code == ErrorCode.MODEL_LOAD_FAILED
        assert "sha256" in ei.value.message
        part = mgr.file_path("eng1", "m1", "m.bin").with_name("m.bin.part")
        assert not part.exists()
        assert not mgr.file_path("eng1", "m1", "m.bin").exists()


def test_download_416_with_wrong_part_removes_part(mgr):
    data = b"H" * 4000
    wrong = b"I" * 4000
    with _RangeHTTPServer({"m.bin": data}) as srv:
        desc = _descriptor(
            [{"name": "m.bin", "url": f"{srv.base}/m.bin", "sha256": _sha(data), "size": len(data)}]
        )
        part = mgr.file_path("eng1", "m1", "m.bin").with_name("m.bin.part")
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(wrong)
        with pytest.raises(DomainError) as ei:
            asyncio.run(mgr.download_model(desc, "m1"))
        assert ei.value.code == ErrorCode.MODEL_LOAD_FAILED
        assert srv.requests == [{"path": "/m.bin", "range": "bytes=4000-"}]
        # The stale .part is removed so the next download does not loop on HTTP 416.
        assert not part.exists()


def test_verify_cache_invalidated_when_uncompressed_size_changes(mgr):
    from avakit.domain.engine import ModelFile

    raw = b"TZF3" + b"x" * 100
    gz = gzip.compress(raw)
    target = mgr.file_path("eng1", "m1", "en-fa.tzf.gz")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(gz)
    good = ModelFile(
        name="en-fa.tzf.gz",
        sha256=_sha(gz),
        size=len(gz),
        uncompressed_sha256=_sha(raw),
        uncompressed_size=len(raw),
    )
    ok, _, problem = mgr._verify_cached(target, good)
    assert ok, problem
    bad = ModelFile(
        name="en-fa.tzf.gz",
        sha256=_sha(gz),
        size=len(gz),
        uncompressed_sha256=_sha(raw),
        uncompressed_size=len(raw) + 1,
    )
    ok, _, problem = mgr._verify_cached(target, bad)
    assert not ok and "uncompressed size" in (problem or "")


def test_download_404_model_not_found(mgr):
    with _RangeHTTPServer({}) as srv:
        desc = _descriptor(
            [{"name": "m.bin", "url": f"{srv.base}/m.bin", "sha256": _sha(b""), "size": 0}]
        )
        with pytest.raises(DomainError) as ei:
            asyncio.run(mgr.download_model(desc, "m1"))
        assert ei.value.code == ErrorCode.MODEL_NOT_FOUND


def test_download_without_url_requires_import(mgr):
    desc = _descriptor([{"name": "m.bin", "sha256": _sha(b"x"), "size": 1}])
    with pytest.raises(DomainError) as ei:
        asyncio.run(mgr.download_model(desc, "m1"))
    assert ei.value.code == ErrorCode.MODEL_NOT_FOUND


def test_download_skips_already_valid_file(mgr):
    data = b"G" * 2000
    target = mgr.file_path("eng1", "m1", "m.bin")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    with _RangeHTTPServer({"m.bin": data}) as srv:
        desc = _descriptor(
            [{"name": "m.bin", "url": f"{srv.base}/m.bin", "sha256": _sha(data), "size": len(data)}]
        )
        st = asyncio.run(mgr.download_model(desc, "m1"))
        assert st.complete
        assert srv.requests == []


def test_download_replaces_corrupt_existing_file(mgr):
    data = b"H" * 2000
    target = mgr.file_path("eng1", "m1", "m.bin")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"corrupt")
    with _RangeHTTPServer({"m.bin": data}) as srv:
        desc = _descriptor(
            [{"name": "m.bin", "url": f"{srv.base}/m.bin", "sha256": _sha(data), "size": len(data)}]
        )
        st = asyncio.run(mgr.download_model(desc, "m1"))
        assert st.complete
        assert target.read_bytes() == data


def test_download_multi_file_with_gz_and_subdirs(mgr):
    raw = b"TZF3payload"
    gz = gzip.compress(raw)
    a = b"model weights"
    blobs = {"m.bin": a, "assets/en.gz": gz}
    with _RangeHTTPServer(blobs) as srv:
        desc = _descriptor(
            [
                {"name": "m.bin", "url": f"{srv.base}/m.bin", "sha256": _sha(a), "size": len(a)},
                {
                    "name": "assets/en.gz",
                    "url": f"{srv.base}/assets/en.gz",
                    "sha256": _sha(gz),
                    "size": len(gz),
                    "uncompressed_sha256": _sha(raw),
                    "uncompressed_size": len(raw),
                },
            ]
        )
        st = asyncio.run(mgr.download_model(desc, "m1"))
        assert st.complete
        assert (mgr.model_dir("eng1", "m1") / "assets" / "en.gz").read_bytes() == gz
        assert [f.verified for f in st.files] == [True, True]
        assert st.files[1].gz is True


def test_import_file_ok_and_mismatch(mgr, tmp_path):
    data = b"I" * 1500
    desc = _descriptor([{"name": "m.bin", "sha256": _sha(data), "size": len(data)}])
    src = tmp_path / "src.bin"
    src.write_bytes(data)
    fs = mgr.import_file(desc, "m1", "m.bin", str(src))
    assert fs.present and fs.verified and fs.sha256 == _sha(data)
    assert mgr.model_dir_if_installed(desc, "m1") is not None
    # wrong content -> INVALID_MODEL and the stored file is untouched
    bad = tmp_path / "bad.bin"
    bad.write_bytes(b"X" * len(data))
    with pytest.raises(DomainError) as ei:
        mgr.import_file(desc, "m1", "m.bin", str(bad))
    assert ei.value.code == ErrorCode.INVALID_MODEL
    assert mgr.file_path("eng1", "m1", "m.bin").read_bytes() == data
    # missing source -> INVALID_INPUT; unknown file name -> INVALID_MODEL
    with pytest.raises(DomainError) as ei:
        mgr.import_file(desc, "m1", "m.bin", str(tmp_path / "nope.bin"))
    assert ei.value.code == ErrorCode.INVALID_INPUT
    with pytest.raises(DomainError) as ei:
        mgr.import_file(desc, "m1", "other.bin", str(src))
    assert ei.value.code == ErrorCode.INVALID_MODEL


def test_import_gz_verifies_compressed_and_uncompressed(mgr, tmp_path):
    raw = b"TZF3" + b"z" * 500
    gz = gzip.compress(raw)
    desc = _descriptor(
        [
            {
                "name": "en-fa.tzf.gz",
                "sha256": _sha(gz),
                "size": len(gz),
                "uncompressed_sha256": _sha(raw),
                "uncompressed_size": len(raw),
            }
        ]
    )
    src = tmp_path / "en-fa.tzf.gz"
    src.write_bytes(gz)
    fs = mgr.import_file(desc, "m1", "en-fa.tzf.gz", str(src))
    assert fs.verified and fs.gz
    assert mgr.file_path("eng1", "m1", "en-fa.tzf.gz").read_bytes() == gz


def test_path_safety(mgr):
    with pytest.raises(DomainError):
        mgr.model_dir("../evil", "m1")
    with pytest.raises(DomainError):
        mgr.model_dir("eng1", "../m1")
    with pytest.raises(DomainError):
        mgr.file_path("eng1", "m1", "../escape.bin")
    with pytest.raises(DomainError):
        mgr.file_path("eng1", "m1", "/etc/passwd")


def test_default_model_dir_and_find_model(tmp_path, mgr):
    desc = _descriptor([{"name": "m.bin"}])
    spec, is_default = mgr.find_model(desc, None)
    assert spec.id == "m1" and is_default
    spec, is_default = mgr.find_model(desc, "m1")
    assert spec.id == "m1" and not is_default
    assert mgr.find_model(desc, "nope") == (None, False)
    assert mgr.default_model_dir(desc, None) == str(mgr.model_dir("eng1", "m1"))
    assert mgr.model_dir_if_installed(desc, None) is None  # file not written yet


def test_engine_without_models_has_no_model_dir(mgr, tmp_path):
    desc = EngineDescriptor(
        manifest=EngineManifest.from_dict(
            {"protocol": 1, "id": "echo", "version": "0.1.0", "kind": "stt", "exec": "e"}
        ),
        engine_dir=tmp_path,
    )
    assert mgr.default_model_dir(desc, None) is None
    assert mgr.engine_models(desc) == []


def test_download_rejects_concurrent_same_model(mgr):
    data = b"J" * 2000
    with _RangeHTTPServer({"m.bin": data}) as srv:
        desc = _descriptor(
            [{"name": "m.bin", "url": f"{srv.base}/m.bin", "sha256": _sha(data), "size": len(data)}]
        )

        async def go():
            t1 = asyncio.create_task(mgr.download_model(desc, "m1"))
            await asyncio.sleep(0)  # let t1 mark the model active
            with pytest.raises(DomainError) as ei:
                await mgr.download_model(desc, "m1")
            assert ei.value.code == ErrorCode.BUSY
            return await t1

        st = asyncio.run(go())
        assert st.complete


def test_httpx_client_is_injected_not_created(mgr):
    """Passing a client means the manager never creates its own client (no network setup)."""
    data = b"K" * 100
    with _RangeHTTPServer({"m.bin": data}) as srv:
        desc = _descriptor(
            [{"name": "m.bin", "url": f"{srv.base}/m.bin", "sha256": _sha(data), "size": len(data)}]
        )

        async def go():
            async with httpx.AsyncClient() as client:
                return await mgr.download_model(desc, "m1", client=client)

        st = asyncio.run(go())
        assert st.complete


def test_download_gz_source_for_plain_target_is_decompressed(mgr):
    """tinyasr-style manifest: name `en-fa.tzf` (plain), sha256/size of the .gz source,
    uncompressed_sha256/size of the plain file -> stored file is decompressed and verified."""
    raw = b"TZF3" + b"speech-model-payload" * 50
    gz = gzip.compress(raw)
    with _RangeHTTPServer({"en-fa.tzf.gz": gz}) as srv:
        desc = _descriptor(
            [
                {
                    "name": "en-fa.tzf",
                    "url": f"{srv.base}/en-fa.tzf.gz",
                    "sha256": _sha(gz),
                    "size": len(gz),
                    "uncompressed_sha256": _sha(raw),
                    "uncompressed_size": len(raw),
                }
            ]
        )
        st = asyncio.run(mgr.download_model(desc, "m1"))
        assert st.complete, st.problem
        stored = mgr.file_path("eng1", "m1", "en-fa.tzf")
        assert stored.read_bytes() == raw
        assert not stored.with_name("en-fa.tzf.part").exists()
        assert st.files[0].sha256 == _sha(raw)
        assert st.files[0].verified is True


def test_import_gz_source_for_plain_target(mgr, tmp_path):
    raw = b"TZF5" + b"x" * 700
    gz = gzip.compress(raw)
    desc = _descriptor(
        [
            {
                "name": "shenava.tzf",
                "sha256": _sha(gz),
                "size": len(gz),
                "uncompressed_sha256": _sha(raw),
                "uncompressed_size": len(raw),
            }
        ]
    )
    src = tmp_path / "shenava.tzf.gz"
    src.write_bytes(gz)
    fs = mgr.import_file(desc, "m1", "shenava.tzf", str(src))
    assert fs.verified
    assert mgr.file_path("eng1", "m1", "shenava.tzf").read_bytes() == raw


def test_import_plain_source_for_plain_target_with_uncompressed_fields(mgr, tmp_path):
    raw = b"TZF3" + b"already-plain" * 20
    desc = _descriptor(
        [
            {
                "name": "plain.tzf",
                "sha256": _sha(gzip.compress(raw)),
                "size": 10,
                "uncompressed_sha256": _sha(raw),
                "uncompressed_size": len(raw),
            }
        ]
    )
    src = tmp_path / "plain.tzf"
    src.write_bytes(raw)
    fs = mgr.import_file(desc, "m1", "plain.tzf", str(src))
    assert fs.verified
    assert mgr.file_path("eng1", "m1", "plain.tzf").read_bytes() == raw


def test_import_wrong_content_for_plain_target_rejected(mgr, tmp_path):
    raw = b"TZF3" + b"expected" * 10
    gz = gzip.compress(raw)
    desc = _descriptor(
        [
            {
                "name": "en-fa.tzf",
                "sha256": _sha(gz),
                "size": len(gz),
                "uncompressed_sha256": _sha(raw),
                "uncompressed_size": len(raw),
            }
        ]
    )
    src = tmp_path / "wrong.tzf.gz"
    src.write_bytes(gzip.compress(b"TZF3wrong"))
    from avakit.domain.errors import DomainError as DE

    with pytest.raises(DE) as ei:
        mgr.import_file(desc, "m1", "en-fa.tzf", str(src))
    assert ei.value.code == ErrorCode.INVALID_MODEL
    assert not mgr.file_path("eng1", "m1", "en-fa.tzf").exists()


def test_stored_gz_name_stays_compressed(mgr, tmp_path):
    raw = b"TZF3payload" * 10
    gz = gzip.compress(raw)
    desc = _descriptor(
        [
            {
                "name": "assets/en.gz",
                "sha256": _sha(gz),
                "size": len(gz),
                "uncompressed_sha256": _sha(raw),
                "uncompressed_size": len(raw),
            }
        ]
    )
    src = tmp_path / "en.gz"
    src.write_bytes(gz)
    fs = mgr.import_file(desc, "m1", "assets/en.gz", str(src))
    assert fs.verified and fs.gz
    # stored file keeps the gzip bytes (engines like pokka read assets/*.gz directly)
    assert mgr.file_path("eng1", "m1", "assets/en.gz").read_bytes() == gz
    assert fs.sha256 == _sha(gz)


# ---------------------------------------------------------------- model pack (zip)
def _make_zip(path: Path, entries: dict[str, bytes]) -> Path:
    import zipfile

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


def test_import_zip_installs_all_files(tmp_path, mgr):
    b1 = b"WEIGHTS-" * 100
    b2 = b'{"vocab": 1}'
    desc = _descriptor(
        [
            {"name": "weights.bin", "sha256": _sha(b1), "size": len(b1)},
            {"name": "sub/vocab.json", "sha256": _sha(b2), "size": len(b2)},
        ]
    )
    zp = _make_zip(tmp_path / "pack.zip", {"weights.bin": b1, "sub/vocab.json": b2, "README.txt": b"x"})
    st = mgr.import_zip(desc, "m1", str(zp))
    assert st.complete and st.installed
    assert (mgr.models_dir / "eng1" / "m1" / "weights.bin").read_bytes() == b1
    assert (mgr.models_dir / "eng1" / "m1" / "sub" / "vocab.json").read_bytes() == b2
    # unknown extra entries are not extracted
    assert not (mgr.models_dir / "eng1" / "m1" / "README.txt").exists()
    assert mgr.get_state("eng1", "m1")["state"] == "installed"


def test_import_zip_with_leading_folder(tmp_path, mgr):
    b1 = b"abc" * 50
    desc = _descriptor([{"name": "w.bin", "sha256": _sha(b1), "size": len(b1)}])
    zp = _make_zip(tmp_path / "pack.zip", {"my-model/w.bin": b1})
    st = mgr.import_zip(desc, "m1", str(zp))
    assert st.complete


def test_import_zip_missing_file_rejected_before_extracting(tmp_path, mgr):
    b1 = b"abc" * 50
    desc = _descriptor(
        [
            {"name": "a.bin", "sha256": _sha(b1), "size": len(b1)},
            {"name": "b.bin", "sha256": _sha(b1), "size": len(b1)},
        ]
    )
    zp = _make_zip(tmp_path / "pack.zip", {"a.bin": b1})
    with pytest.raises(DomainError) as ei:
        mgr.import_zip(desc, "m1", str(zp))
    assert ei.value.code == ErrorCode.INVALID_MODEL
    assert "b.bin" in ei.value.message
    assert not (mgr.models_dir / "eng1" / "m1" / "a.bin").exists()


def test_import_zip_bad_hash_rejected(tmp_path, mgr):
    b1 = b"abc" * 50
    desc = _descriptor([{"name": "a.bin", "sha256": _sha(b"other"), "size": len(b1)}])
    zp = _make_zip(tmp_path / "pack.zip", {"a.bin": b1})
    with pytest.raises(DomainError) as ei:
        mgr.import_zip(desc, "m1", str(zp))
    assert ei.value.code == ErrorCode.INVALID_MODEL
    assert not (mgr.models_dir / "eng1" / "m1" / "a.bin").exists()


def test_import_zip_not_a_zip(tmp_path, mgr):
    desc = _descriptor([{"name": "a.bin", "sha256": _sha(b"x"), "size": 1}])
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    with pytest.raises(DomainError) as ei:
        mgr.import_zip(desc, "m1", str(bad))
    assert ei.value.code == ErrorCode.INVALID_INPUT


def test_import_zip_missing_path(tmp_path, mgr):
    desc = _descriptor([{"name": "a.bin", "sha256": _sha(b"x"), "size": 1}])
    with pytest.raises(DomainError) as ei:
        mgr.import_zip(desc, "m1", str(tmp_path / "nope.zip"))
    assert ei.value.code == ErrorCode.INVALID_INPUT


def test_import_zip_rejects_path_traversal_entries(tmp_path, mgr):
    b1 = b"abc" * 50
    desc = _descriptor([{"name": "a.bin", "sha256": _sha(b1), "size": len(b1)}])
    zp = _make_zip(tmp_path / "pack.zip", {"../../a.bin": b1})
    with pytest.raises(DomainError) as ei:
        mgr.import_zip(desc, "m1", str(zp))
    assert ei.value.code == ErrorCode.INVALID_MODEL
    assert not (tmp_path / "a.bin").exists()


def test_import_zip_size_limit(tmp_path, mgr):
    b1 = b"abc" * 100
    desc = _descriptor([{"name": "a.bin", "sha256": _sha(b1), "size": len(b1)}])
    zp = _make_zip(tmp_path / "pack.zip", {"a.bin": b1})
    with pytest.raises(DomainError) as ei:
        mgr.import_zip(desc, "m1", str(zp), max_bytes=10)
    assert ei.value.code == ErrorCode.RESOURCE_EXHAUSTED


def test_import_zip_gz_source_is_decompressed(tmp_path, mgr):
    plain = b"PLAIN-CONTENT-" * 20
    gz = gzip.compress(plain)
    desc = _descriptor(
        [
            {
                "name": "m.bin",
                "sha256": _sha(gz),
                "size": len(gz),
                "uncompressed_sha256": _sha(plain),
                "uncompressed_size": len(plain),
            }
        ]
    )
    zp = _make_zip(tmp_path / "pack.zip", {"m.bin": gz})
    st = mgr.import_zip(desc, "m1", str(zp))
    assert st.complete
    assert (mgr.models_dir / "eng1" / "m1" / "m.bin").read_bytes() == plain


def test_import_zip_unknown_model(tmp_path, mgr):
    zp = _make_zip(tmp_path / "pack.zip", {"a.bin": b"1"})
    desc = _descriptor([{"name": "a.bin", "sha256": _sha(b"1"), "size": 1}])
    with pytest.raises(DomainError) as ei:
        mgr.import_zip(desc, "nope", str(zp))
    assert ei.value.code == ErrorCode.INVALID_MODEL


# ---------------------------------------------------------------- progress, retry, errors
class _DropServer:
    """Sends `bytes_before_drop` of a file then closes the connection (simulates a dropped
    network); subsequent requests are served normally (with Range support)."""

    def __init__(self, data: bytes, drop_count: int = 1, bytes_before_drop: int | None = None):
        self.data = data
        self.drop_count = drop_count
        self.bytes_before_drop = bytes_before_drop
        self.requests: list[str | None] = []
        outer = self

        class Handler(_http_server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                rng = self.headers.get("Range")
                outer.requests.append(rng)
                start = 0
                if rng:
                    start = int(rng.split("=")[1].split("-")[0])
                body = outer.data[start:]
                if outer.drop_count > 0:
                    outer.drop_count -= 1
                    n = outer.bytes_before_drop if outer.bytes_before_drop is not None else len(body) // 2
                    self.send_response(200 if not rng else 206)
                    if rng:
                        self.send_header(
                            "Content-Range", f"bytes {start}-{len(outer.data) - 1}/{len(outer.data)}"
                        )
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    try:
                        self.wfile.write(body[:n])
                        self.wfile.flush()
                    except OSError:
                        pass
                    self.close_connection = True
                    return
                self.send_response(206 if rng else 200)
                if rng:
                    self.send_header(
                        "Content-Range", f"bytes {start}-{len(outer.data) - 1}/{len(outer.data)}"
                    )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = _http_server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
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


def test_download_retries_after_connection_drop_and_resumes(tmp_path, mgr):
    data = b"R" * 200_000
    with _DropServer(data, drop_count=1, bytes_before_drop=50_000) as srv:
        desc = _descriptor(
            [{"name": "m.bin", "url": f"{srv.base}/m.bin", "sha256": _sha(data), "size": len(data)}]
        )
        mgr.retry_delay = 0.01
        st = asyncio.run(mgr.download_model(desc, "m1"))
        assert st.complete
        assert mgr.file_path("eng1", "m1", "m.bin").read_bytes() == data
        # first attempt without Range, retry resumed from the .part offset
        assert srv.requests[0] is None
        assert any(r and r.startswith("bytes=") and int(r[6:-1]) > 0 for r in srv.requests), srv.requests


def test_download_error_message_is_readable_after_all_attempts(tmp_path, mgr):
    data = b"S" * 100_000
    with _DropServer(data, drop_count=5, bytes_before_drop=1000) as srv:
        desc = _descriptor(
            [{"name": "m.bin", "url": f"{srv.base}/m.bin", "sha256": _sha(data), "size": len(data)}]
        )
        mgr.download_attempts = 3
        mgr.retry_delay = 0.01
        with pytest.raises(DomainError) as ei:
            asyncio.run(mgr.download_model(desc, "m1"))
        assert ei.value.code == ErrorCode.RUNTIME_ERROR
        msg = ei.value.message
        assert "after 3 attempts" in msg, msg
        # the httpx exception class name is present (str(e) is empty for these exceptions)
        assert ":" in msg.split("failed")[-1] or "Error" in msg or "Timeout" in msg, msg
        assert msg.rstrip().endswith(("Error", "Timeout", "attempts")) or len(msg) > 40
        # the .part stays on disk for a later resume
        part = mgr.file_path("eng1", "m1", "m.bin").with_name("m.bin.part")
        assert part.is_file() and part.stat().st_size > 0


def test_describe_http_error_includes_class_name():
    from avakit.infrastructure.model_manager import ModelManager

    assert ModelManager.describe_http_error(httpx.ReadTimeout("")) == "ReadTimeout"
    assert ModelManager.describe_http_error(httpx.ConnectTimeout("")) == "ConnectTimeout"
    assert ModelManager.describe_http_error(httpx.ReadError("boom")) == "ReadError: boom"


def test_download_progress_updates_during_large_file(tmp_path, mgr):
    """While one file streams, `model_state.downloaded_bytes` is updated (throttled) so the
    UI progress bar moves before the file completes."""
    data = b"P" * (12 * 1024 * 1024)

    class SlowHandler(_http_server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            for i in range(0, len(data), 256 * 1024):
                self.wfile.write(data[i : i + 256 * 1024])
                self.wfile.flush()
                time.sleep(0.01)

    httpd = _http_server.ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        desc = _descriptor(
            [{"name": "m.bin", "url": f"http://127.0.0.1:{port}/m.bin", "sha256": _sha(data), "size": len(data)}]
        )
        seen: list[tuple[int, bool]] = []

        async def go():
            task = asyncio.create_task(mgr.download_model(desc, "m1"))
            while not task.done():
                s = mgr.get_state("eng1", "m1")
                seen.append((s["downloaded_bytes"] or 0, mgr.is_active("eng1", "m1")))
                await asyncio.sleep(0.02)
            return await task

        st = asyncio.run(go())
        assert st.complete
        # at least one intermediate value strictly between 0 and total while the model was active
        intermediate = [b for b, active in seen if active and 0 < b < len(data)]
        assert intermediate, seen
        # progress is monotonic
        values = [b for b, _ in seen if b is not None]
        assert values == sorted(values), values
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_stale_downloading_state_reported_as_idle_when_not_active(mgr):
    mgr._set_state("eng1", "m1", "downloading", 1000, 500)
    st = mgr.get_state("eng1", "m1")
    assert st["state"] == "idle"
    assert mgr.is_active("eng1", "m1") is False
