"""Card 15: OCR of a multi-page PDF (10 pages) through the real bina engine:
- progress events (one `job://progress` with page/page_count per page) over the WebSocket hub;
- cancel between pages: previous pages are kept, job ends `cancelled`.
"""
import asyncio
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from avakit.config import Settings
from avakit.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[4]
MODELS_DIR = Path(os.environ.get("AVAKIT_MODELS_DIR", str(Path.home() / "avakit-data" / "models")))
INPUTS_DIR = Path(os.environ.get("AVAKIT_TEST_INPUTS", str(Path.home() / "avakit-data" / "test-inputs")))
BINA_MODELS = MODELS_DIR / "bina" / "microscopy"
BASE_PDF = INPUTS_DIR / "ocr-test-2page.pdf"
TOKEN = "test-token-card15"
H = {"X-Avakit-Token": TOKEN}


def _ensure_binary(pkg: str, binary: str) -> Path:
    env = dict(os.environ)
    env.setdefault("SHERPA_ONNX_ARCHIVE_DIR", str(Path.home() / "avakit-data" / "build" / "sherpa-onnx"))
    env.setdefault("ORT_LIB_PATH", str(Path.home() / "avakit-data" / "build" / "ort" / "lib"))
    subprocess.run(
        ["cargo", "build", "--release", "-p", pkg],
        cwd=str(REPO_ROOT), check=True, capture_output=True, text=True, env=env,
    )
    b = REPO_ROOT / "target" / "release" / binary
    assert b.is_file(), b
    return b


@pytest.fixture(scope="module")
def bina_binary():
    pytest.importorskip("pypdfium2")
    need = ["reader.onnx", "det_main.onnx", "det_print.onnx", "vocab.json", "vocab_bidi.json"]
    if not all((BINA_MODELS / f).is_file() for f in need):
        pytest.skip("Bina models not present under ~/avakit-data/models/bina/microscopy")
    if not BASE_PDF.is_file():
        pytest.skip("ocr-test-2page.pdf not present")
    return _ensure_binary("engine-bina", "engine-bina")


def _make_10page_pdf(tmp_path: Path) -> Path:
    import pypdfium2 as pdfium

    out = tmp_path / "ocr-test-10page.pdf"
    src = pdfium.PdfDocument(str(BASE_PDF))
    try:
        doc = pdfium.PdfDocument.new()
        for _ in range(5):
            doc.import_pages(src)
        doc.save(str(out))
        doc.close()
    finally:
        src.close()
    return out


@pytest.fixture()
def client(tmp_path, bina_binary):
    data_dir = tmp_path / "data"
    dst = data_dir / "engines" / "bina"
    dst.mkdir(parents=True)
    shutil.copy(REPO_ROOT / "engines" / "bina" / "engine.json", dst / "engine.json")
    shutil.copy(bina_binary, dst / "engine-bina")
    os.chmod(dst / "engine-bina", 0o755)
    app = create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)
    with TestClient(app, base_url="http://localhost:8765", headers=H) as c:
        yield c


def _collect_events(client: TestClient) -> list[dict]:
    q = client.app.state.avakit.events.subscribe()
    events: list[dict] = []
    while not q.empty():
        events.append(q.get_nowait())
    return events


def _drain(q: asyncio.Queue) -> list[dict]:
    out = []
    while True:
        try:
            out.append(q.get_nowait())
        except asyncio.QueueEmpty:
            return out


def test_ocr_10page_pdf_reports_progress_per_page(client, tmp_path):
    pdf = _make_10page_pdf(tmp_path)
    state = client.app.state.avakit
    q = state.events.subscribe()
    r = client.post(
        "/api/jobs",
        json={
            "engine_id": "bina",
            "model_dir": str(BINA_MODELS),
            "params": {"threads": 4, "reader": "reader.onnx"},
            "inputs": [{"type": "file", "path": str(pdf), "mime": "application/pdf"}],
        },
    )
    assert r.status_code == 200, r.text
    jid = r.json()["id"]
    deadline = time.time() + 240
    job = None
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{jid}").json()
        if job["status"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.1)
    events = _drain(q)
    assert job is not None and job["status"] == "done", job
    result = job["result"]
    assert result["meta"]["page_count"] == 10
    pages = sorted({line["page"] for line in result["lines"]})
    assert pages == list(range(1, 11)), pages
    # every page's text is present (the 2-page fixture repeated 5 times)
    assert job["text"].count("صفحه اول سند آزمایشی") == 5
    assert job["text"].count("صفحه دوم سند آزمایشی") == 5
    progress = [
        e
        for e in events
        if e.get("event") == "job://progress" and e.get("job_id") == jid and "page" in e
    ]
    assert [e["page"] for e in progress] == list(range(1, 11)), [e.get("page") for e in progress]
    assert all(e["page_count"] == 10 for e in progress)


def test_ocr_10page_pdf_cancel_keeps_previous_pages(client, tmp_path):
    pdf = _make_10page_pdf(tmp_path)
    state = client.app.state.avakit
    q = state.events.subscribe()
    r = client.post(
        "/api/jobs",
        json={
            "engine_id": "bina",
            "model_dir": str(BINA_MODELS),
            "params": {"threads": 4, "reader": "reader.onnx"},
            "inputs": [{"type": "file", "path": str(pdf), "mime": "application/pdf"}],
        },
    )
    assert r.status_code == 200, r.text
    jid = r.json()["id"]
    # wait until page 2 has been reported, then cancel
    deadline = time.time() + 120
    seen: list[dict] = []
    cancelled_sent = False
    while time.time() < deadline:
        seen += _drain(q)
        done_pages = [
            e
            for e in seen
            if e.get("event") == "job://progress" and e.get("job_id") == jid and "page" in e
        ]
        if len(done_pages) >= 2 and not cancelled_sent:
            rr = client.post(f"/api/jobs/{jid}/cancel")
            assert rr.status_code == 200, rr.text
            cancelled_sent = True
        job = client.get(f"/api/jobs/{jid}").json()
        if job["status"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.02)
    assert cancelled_sent, "engine was too fast to cancel after page 2"
    assert job["status"] == "cancelled", job
    # drain events published after the terminal state
    seen += _drain(q)
    done_pages = [
        e["page"]
        for e in seen
        if e.get("event") == "job://progress" and e.get("job_id") == jid and "page" in e
    ]
    assert done_pages == list(range(1, len(done_pages) + 1)), done_pages
    assert 2 <= len(done_pages) < 10, done_pages
    # partial text from finished pages is kept: one occurrence per finished page of the 2-page fixture
    assert "صفحه اول سند آزمایشی" in job["text"]
    assert "صفحه دوم سند آزمایشی" in job["text"]
    total = job["text"].count("صفحه اول سند آزمایشی") + job["text"].count("صفحه دوم سند آزمایشی")
    assert total == len(done_pages), (total, done_pages)


def test_bina_model_installed_from_zip_pack_then_ocr(tmp_path, bina_binary):
    """PLAN card 15: the Bina model is installed as a zip model pack; then OCR runs with no
    explicit model_dir (the host resolves the verified installed model)."""
    import zipfile

    need = ["reader.onnx", "det_main.onnx", "det_print.onnx", "vocab.json", "vocab_bidi.json"]
    pack = tmp_path / "bina-microscopy-pack.zip"
    with zipfile.ZipFile(pack, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in need:
            zf.write(BINA_MODELS / name, arcname=f"microscopy/{name}")

    data_dir = tmp_path / "data-pack"
    dst = data_dir / "engines" / "bina"
    dst.mkdir(parents=True)
    shutil.copy(REPO_ROOT / "engines" / "bina" / "engine.json", dst / "engine.json")
    shutil.copy(bina_binary, dst / "engine-bina")
    os.chmod(dst / "engine-bina", 0o755)

    app = create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)
    with TestClient(app, base_url="http://localhost:8765", headers=H) as c:
        r = c.post("/api/models/bina/microscopy/import-zip-upload", files={"file": ("pack.zip", pack.read_bytes(), "application/zip")})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["complete"] is True, d
        assert d["commercial_use"] is False and d["license"] == "CC BY-NC 4.0"
        assert all(f["verified"] for f in d["files"])

        png = INPUTS_DIR / "ocr-test.png"
        if not png.is_file():
            pytest.skip("ocr-test.png not present")
        r = c.post(
            "/api/jobs",
            json={
                "engine_id": "bina",
                "params": {"threads": 4, "reader": "reader.onnx"},
                "inputs": [{"type": "file", "path": str(png), "mime": "image/png"}],
            },
        )
        assert r.status_code == 200, r.text
        jid = r.json()["id"]
        deadline = time.time() + 120
        job = None
        while time.time() < deadline:
            job = c.get(f"/api/jobs/{jid}").json()
            if job["status"] in ("done", "error", "cancelled"):
                break
            time.sleep(0.05)
        assert job is not None and job["status"] == "done", job
        assert "این یک متن آزمایشی فارسی است." in job["text"]
