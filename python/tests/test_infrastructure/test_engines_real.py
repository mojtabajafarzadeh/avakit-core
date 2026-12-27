"""Integration tests with the real engines (tinyasr STT, pokka TTS) and real models.

Models live outside the repo under `~/avakit-data/models/` (override with
`AVAKIT_MODELS_DIR`). Tests are skipped when the models are not present.
The engines are built in release (offline) and copied into temporary engine folders.
"""
import asyncio
import json
import os
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from avakit.domain.engine import EngineDescriptor, EngineManifest
from avakit.domain.errors import DomainError, ErrorCode
from avakit.infrastructure.supervisor import Supervisor

REPO_ROOT = Path(__file__).resolve().parents[4]
MODELS_DIR = Path(os.environ.get("AVAKIT_MODELS_DIR", str(Path.home() / "avakit-data" / "models")))
TINYASR_MODELS = MODELS_DIR / "tinyasr"
POKKA_BUNDLE = MODELS_DIR / "pokka-mini-q8"
TEST_WAV = Path("/home/amiram/avakit-test/stt-fa.wav")


def _build_release(pkg: str, binary_name: str) -> Path:
    subprocess.run(
        ["cargo", "build", "--offline", "--release", "-p", pkg],
        cwd=str(REPO_ROOT),
        check=True,
        capture_output=True,
        text=True,
    )
    b = REPO_ROOT / "target" / "release" / binary_name
    assert b.is_file(), b
    return b


def _make_engine_dir(tmp_path: Path, name: str, binary: Path) -> EngineDescriptor:
    src = REPO_ROOT / "engines" / name
    dst = tmp_path / "engines" / name
    dst.mkdir(parents=True)
    shutil.copy(src / "engine.json", dst / "engine.json")
    shutil.copy(binary, dst / src_manifest_exec(src / "engine.json"))
    os.chmod(dst / src_manifest_exec(src / "engine.json"), 0o755)
    manifest = EngineManifest.from_dict(json.loads((dst / "engine.json").read_text(encoding="utf-8")))
    return EngineDescriptor(manifest=manifest, engine_dir=dst)


def src_manifest_exec(manifest_path: Path) -> str:
    return json.loads(manifest_path.read_text(encoding="utf-8"))["exec"]


def _source_wav() -> Path:
    if not TEST_WAV.is_file():
        pytest.skip("test WAV not present (set AVAKIT_TEST_WAV)")
    return TEST_WAV


def _short_audio_raw(tmp_path: Path, seconds: float = 5.0) -> list[float]:
    """Decode the first `seconds` of the test WAV to 16 kHz mono f32 with ffmpeg."""
    out = tmp_path / "clip.raw"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(_source_wav()), "-t", str(seconds),
            "-ac", "1", "-ar", "16000", "-f", "f32le", str(out),
        ],
        check=True,
    )
    raw = out.read_bytes()
    return list(struct.unpack(f"<{len(raw) // 4}f", raw))


def _short_audio_raw_at(tmp_path: Path, rate: int, seconds: float = 5.0) -> list[float]:
    """Decode the first `seconds` of the test WAV to mono f32 at `rate` with ffmpeg."""
    out = tmp_path / f"clip-{rate}.raw"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(_source_wav()), "-t", str(seconds),
            "-ac", "1", "-ar", str(rate), "-f", "f32le", str(out),
        ],
        check=True,
    )
    raw = out.read_bytes()
    return list(struct.unpack(f"<{len(raw) // 4}f", raw))

def _thread_names(pid: int) -> list[str]:
    names = []
    for task in Path(f"/proc/{pid}/task").iterdir():
        try:
            names.append((task / "comm").read_text().strip())
        except OSError:
            pass
    return names


# ---------------------------------------------------------------- tinyasr (STT)
@pytest.fixture(scope="module")
def tinyasr_binary() -> Path:
    if not (TINYASR_MODELS / "en-fa.tzf").is_file() or not (TINYASR_MODELS / "silero_vad.onnx").is_file():
        pytest.skip("tinyasr models not present under ~/avakit-data/models/tinyasr")
    return _build_release("engine-tinyasr", "engine-tinyasr")


def test_tinyasr_engine_transcribes_real_audio(tmp_path, tinyasr_binary):
    desc = _make_engine_dir(tmp_path, "tinyasr", tinyasr_binary)
    samples = _short_audio_raw(tmp_path, 5.0)
    sup = Supervisor(log_dir=tmp_path / "logs", load_timeout=30)

    async def go():
        ep = await sup.load(desc, "en-fa", str(TINYASR_MODELS), {"threads": 4, "beam": 4})
        partials = []
        res = await sup.run_job(
            ep,
            "job-stt-1",
            {"language": "fa", "beam": 4},
            [{"type": "audio", "samples": samples, "rate": 16000, "channels": 1}],
            on_message=lambda f: partials.append(f.type) if f.type == "partial" else None,
        )
        await sup.shutdown("tinyasr")
        return ep, res, partials

    ep, res, partials = asyncio.run(go())
    assert res["status"] == "done", res["error_message"]
    assert len(partials) > 0, "expected live partial messages"
    result = res["result"]
    assert result["meta"]["language"] == "fa"
    assert result["meta"]["sample_rate"] == 16000
    assert len(result["segments"]) >= 1
    assert len(result["text"]) > 10
    assert ep.proc.returncode == 0


def test_tinyasr_engine_switches_between_two_models(tmp_path, tinyasr_binary):
    if not (TINYASR_MODELS / "shenava-rizeh-v1.6.tzf").is_file():
        pytest.skip("shenava model not present")
    desc = _make_engine_dir(tmp_path, "tinyasr", tinyasr_binary)
    samples = _short_audio_raw(tmp_path, 5.0)
    sup = Supervisor(log_dir=tmp_path / "logs", load_timeout=30)

    async def go():
        ep = await sup.load(desc, "en-fa", str(TINYASR_MODELS), {"threads": 4})
        r1 = await sup.run_job(ep, "j1", {"language": "fa"}, [{"type": "audio", "samples": samples, "rate": 16000, "channels": 1}])
        ep = await sup.load(desc, "shenava-rizeh-v1.6", str(TINYASR_MODELS), {"threads": 4})
        r2 = await sup.run_job(ep, "j2", {"language": "fa"}, [{"type": "audio", "samples": samples, "rate": 16000, "channels": 1}])
        await sup.shutdown("tinyasr")
        return r1, r2

    r1, r2 = asyncio.run(go())
    assert r1["status"] == "done" and r2["status"] == "done"
    assert len(r1["result"]["text"]) > 10 and len(r2["result"]["text"]) > 10


def test_tinyasr_engine_missing_model_dir(tmp_path, tinyasr_binary):
    desc = _make_engine_dir(tmp_path, "tinyasr", tinyasr_binary)
    sup = Supervisor(log_dir=tmp_path / "logs", load_timeout=10)

    async def go():
        try:
            await sup.load(desc, "no-such-model", str(tmp_path / "missing"), {})
        except DomainError as e:
            return e
        finally:
            await sup.shutdown("tinyasr")

    err = asyncio.run(go())
    assert err.code == ErrorCode.MODEL_NOT_FOUND


def test_tinyasr_engine_invalid_language(tmp_path, tinyasr_binary):
    desc = _make_engine_dir(tmp_path, "tinyasr", tinyasr_binary)
    samples = _short_audio_raw(tmp_path, 1.0)
    sup = Supervisor(log_dir=tmp_path / "logs", load_timeout=30)

    async def go():
        ep = await sup.load(desc, "en-fa", str(TINYASR_MODELS), {"threads": 4})
        res = await sup.run_job(ep, "j", {"language": "xx"}, [{"type": "audio", "samples": samples, "rate": 16000, "channels": 1}])
        await sup.shutdown("tinyasr")
        return res

    res = asyncio.run(go())
    assert res["status"] == "error"
    assert res["error_code"] == "invalid_input"


def test_tinyasr_engine_cancel(tmp_path, tinyasr_binary):
    desc = _make_engine_dir(tmp_path, "tinyasr", tinyasr_binary)
    samples = _short_audio_raw(tmp_path, 20.0)
    sup = Supervisor(log_dir=tmp_path / "logs", load_timeout=30, cancel_timeout=5)

    async def go():
        ep = await sup.load(desc, "en-fa", str(TINYASR_MODELS), {"threads": 4})
        cancel = asyncio.Event()

        async def trigger():
            await asyncio.sleep(0.3)
            cancel.set()

        t = asyncio.create_task(trigger())
        res = await sup.run_job(
            ep,
            "j-cancel",
            {"language": "fa"},
            [{"type": "audio", "samples": samples, "rate": 16000, "channels": 1}],
            cancel_event=cancel,
        )
        await t
        # next job works on the same process
        small = samples[:16000]
        r2 = await sup.run_job(ep, "j-after", {"language": "fa"}, [{"type": "audio", "samples": small, "rate": 16000, "channels": 1}])
        await sup.shutdown("tinyasr")
        return ep, res, r2

    ep, res, r2 = asyncio.run(go())
    assert res["status"] == "cancelled", (res["status"], res["error_code"], res["error_message"])
    assert r2["status"] == "done"
    assert ep.proc.returncode == 0


def test_tinyasr_engine_invalid_input_text(tmp_path, tinyasr_binary):
    desc = _make_engine_dir(tmp_path, "tinyasr", tinyasr_binary)
    sup = Supervisor(log_dir=tmp_path / "logs", load_timeout=30)

    async def go():
        ep = await sup.load(desc, "en-fa", str(TINYASR_MODELS), {"threads": 4})
        res = await sup.run_job(ep, "j", {"language": "fa"}, [{"type": "text", "text": "سلام"}])
        await sup.shutdown("tinyasr")
        return res

    res = asyncio.run(go())
    assert res["status"] == "error"
    assert res["error_code"] == "invalid_input"


# ---------------------------------------------------------------- pokka (TTS)
@pytest.fixture(scope="module")
def pokka_binary() -> Path:
    if not (POKKA_BUNDLE / "model.safetensors").is_file():
        pytest.skip("pokka-mini-q8 bundle not present under ~/avakit-data/models/pokka-mini-q8")
    return _build_release("engine-pokka", "engine-pokka")


def test_pokka_engine_synthesizes_persian(tmp_path, pokka_binary):
    desc = _make_engine_dir(tmp_path, "pokka", pokka_binary)
    sup = Supervisor(log_dir=tmp_path / "logs", load_timeout=60)

    async def go():
        ep = await sup.load(desc, "pokka-mini-q8", str(POKKA_BUNDLE), {"threads": 4})
        chunks = []
        res = await sup.run_job(
            ep,
            "job-tts-1",
            {"language": "fa", "voice": "fa"},
            [{"type": "text", "text": "سلام، این یک آزمایش ساده است."}],
            on_audio_out=lambda s, rate: chunks.append((len(s), rate)),
        )
        await sup.shutdown("pokka")
        return ep, res, chunks

    ep, res, chunks = asyncio.run(go())
    assert res["status"] == "done", res["error_message"]
    assert res["result"]["meta"]["sample_rate"] == 24000
    assert res["result"]["meta"]["threads"] == 4
    total = sum(n for n, _ in chunks)
    assert total > 0
    assert all(rate == 24000 for _, rate in chunks)
    assert res["result"]["meta"]["samples"] == total
    assert ep.proc.returncode == 0


def test_pokka_engine_threads_param_controls_pokka_pool(tmp_path, pokka_binary):
    desc = _make_engine_dir(tmp_path, "pokka", pokka_binary)
    sup = Supervisor(log_dir=tmp_path / "logs", load_timeout=60)

    async def go():
        ep = await sup.load(desc, "pokka-mini-q8", str(POKKA_BUNDLE), {"threads": 2})
        res = await sup.run_job(
            ep, "j", {"language": "fa", "voice": "fa"}, [{"type": "text", "text": "سلام."}],
        )
        names = _thread_names(ep.proc.pid)
        await sup.shutdown("pokka")
        return res, names

    res, names = asyncio.run(go())
    assert res["status"] == "done"
    pokka_workers = [n for n in names if n.startswith("pokka-cpu-")]
    assert len(pokka_workers) == 1, names  # threads=2 -> 1 worker + caller
    assert res["result"]["meta"]["threads"] == 2


def test_pokka_engine_persian_normalization_applied(tmp_path, pokka_binary):
    desc = _make_engine_dir(tmp_path, "pokka", pokka_binary)
    sup = Supervisor(log_dir=tmp_path / "logs", load_timeout=60)

    async def go():
        ep = await sup.load(desc, "pokka-mini-q8", str(POKKA_BUNDLE), {"threads": 4})
        res = await sup.run_job(
            ep, "j", {"language": "fa", "voice": "fa"},
            [{"type": "text", "text": "این کتاب در سال 1393 منتشر شد و 30% تخفیف داشت."}],
        )
        await sup.shutdown("pokka")
        return res

    res = asyncio.run(go())
    assert res["status"] == "done"
    assert "۱۳۹۳" not in res["result"]["text"]
    assert "هزار و سیصد و نود و سه" in res["result"]["text"]
    assert "سی درصد" in res["result"]["text"]


def test_pokka_engine_missing_bundle(tmp_path, pokka_binary):
    desc = _make_engine_dir(tmp_path, "pokka", pokka_binary)
    sup = Supervisor(log_dir=tmp_path / "logs", load_timeout=10)

    async def go():
        try:
            await sup.load(desc, "pokka-mini-q8", str(tmp_path / "missing"), {})
        except DomainError as e:
            return e
        finally:
            await sup.shutdown("pokka")

    err = asyncio.run(go())
    assert err.code == ErrorCode.MODEL_NOT_FOUND


def test_pokka_engine_empty_text_rejected(tmp_path, pokka_binary):
    desc = _make_engine_dir(tmp_path, "pokka", pokka_binary)
    sup = Supervisor(log_dir=tmp_path / "logs", load_timeout=60)

    async def go():
        ep = await sup.load(desc, "pokka-mini-q8", str(POKKA_BUNDLE), {"threads": 4})
        res = await sup.run_job(ep, "j", {"language": "fa"}, [])
        await sup.shutdown("pokka")
        return res

    res = asyncio.run(go())
    assert res["status"] == "error"
    assert res["error_code"] == "invalid_input"


def test_pokka_engine_cancel_during_synthesis(tmp_path, pokka_binary):
    desc = _make_engine_dir(tmp_path, "pokka", pokka_binary)
    sup = Supervisor(log_dir=tmp_path / "logs", load_timeout=60, cancel_timeout=5)
    long_text = " ".join(["این یک جمله آزمایشی طولانی برای تست لغو تولید گفتار است."] * 12)

    async def go():
        ep = await sup.load(desc, "pokka-mini-q8", str(POKKA_BUNDLE), {"threads": 4})
        cancel = asyncio.Event()

        async def trigger():
            await asyncio.sleep(0.15)
            cancel.set()

        t = asyncio.create_task(trigger())
        res = await sup.run_job(
            ep, "j-cancel", {"language": "fa", "voice": "fa"}, [{"type": "text", "text": long_text}],
            cancel_event=cancel,
        )
        await t
        r2 = await sup.run_job(ep, "j-after", {"language": "fa", "voice": "fa"}, [{"type": "text", "text": "سلام."}])
        await sup.shutdown("pokka")
        return ep, res, r2

    ep, res, r2 = asyncio.run(go())
    assert res["status"] == "cancelled", (res["status"], res["error_code"], res["error_message"])
    assert r2["status"] == "done"
    assert ep.proc.returncode == 0


def test_pokka_voice_cloning_from_wav_reference(tmp_path, pokka_binary):
    """Voice cloning (PLAN card 13): a 24 kHz mono reference clip is encoded by MimiEncoder
    inside the engine into voice latents and used instead of the preset voice."""
    desc = _make_engine_dir(tmp_path, "pokka", pokka_binary)
    sup = Supervisor(log_dir=tmp_path / "logs", load_timeout=60)
    ref = _short_audio_raw_at(tmp_path, 24000, 3.0)

    async def go():
        ep = await sup.load(desc, "pokka-mini-q8", str(POKKA_BUNDLE), {"threads": 4})
        chunks = []
        res = await sup.run_job(
            ep,
            "job-clone-1",
            {"language": "fa", "voice_clone": True, "voice_consent": True},
            [
                {"type": "audio", "samples": ref, "rate": 24000, "channels": 1},
                {"type": "text", "text": "سلام، این یک آزمایش صدای کپی‌شده است."},
            ],
            on_audio_out=lambda s, rate: chunks.append((len(s), rate)),
        )
        await sup.shutdown("pokka")
        return ep, res, chunks

    ep, res, chunks = asyncio.run(go())
    assert res["status"] == "done", (res["error_code"], res["error_message"])
    meta = res["result"]["meta"]
    assert meta["voice_clone"] is True
    assert meta["voice"] == "clone"
    assert meta["reference_samples"] == len(ref)
    assert 1 <= meta["voice_frames"] <= 38  # 3 s / 80 ms = 37.5 -> 38 frames at most
    assert res["result"]["meta"]["samples"] == sum(n for n, _ in chunks) > 0
    assert all(rate == 24000 for _, rate in chunks)
    assert ep.proc.returncode == 0


def test_pokka_voice_cloning_requires_consent(tmp_path, pokka_binary):
    desc = _make_engine_dir(tmp_path, "pokka", pokka_binary)
    sup = Supervisor(log_dir=tmp_path / "logs", load_timeout=60)
    ref = _short_audio_raw_at(tmp_path, 24000, 1.0)

    async def go():
        ep = await sup.load(desc, "pokka-mini-q8", str(POKKA_BUNDLE), {"threads": 4})
        res = await sup.run_job(
            ep,
            "job-clone-2",
            {"language": "fa", "voice_clone": True},
            [
                {"type": "audio", "samples": ref, "rate": 24000, "channels": 1},
                {"type": "text", "text": "سلام."},
            ],
        )
        await sup.shutdown("pokka")
        return ep, res

    ep, res = asyncio.run(go())
    assert res["status"] == "error"
    assert res["error_code"] == "invalid_input"
    assert "voice_consent" in res["error_message"]
    assert ep.proc.returncode == 0
