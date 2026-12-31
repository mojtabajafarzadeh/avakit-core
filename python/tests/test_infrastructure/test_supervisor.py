"""Integration tests: Python Supervisor talking Engine Protocol v1 to the real engines/echo binary."""
import asyncio
import json
import os
import shutil
import time

import pytest

from avakit.domain.engine import EngineDescriptor, EngineManifest
from avakit.domain.errors import DomainError, ErrorCode, EngineCrashedError, EngineStartFailedError
from avakit.infrastructure.registry import EngineRegistry
from avakit.infrastructure.supervisor import (
    MAX_TEXT_PAYLOAD_BYTES,
    Supervisor,
    text_payload_chunks,
)


@pytest.fixture()
def sup(tmp_path):
    return Supervisor(log_dir=tmp_path / "logs", hello_timeout=5, load_timeout=10, cancel_timeout=3, shutdown_timeout=2)


def test_registry_discovers_and_validates(tmp_path, echo_engine_dir):
    reg = EngineRegistry(tmp_path / "engines")
    engines = reg.scan()
    assert "echo" in engines
    d = reg.get("echo")
    assert d.manifest.kind == "stt"
    assert d.manifest.version == "0.1.0"
    assert d.to_dict()["default_model"] is None


def test_registry_skips_invalid_manifest(tmp_path, echo_engine_dir):
    bad = tmp_path / "engines" / "broken"
    bad.mkdir(parents=True)
    (bad / "engine.json").write_text("{not json", encoding="utf-8")
    bad2 = tmp_path / "engines" / "badproto"
    bad2.mkdir(parents=True)
    (bad2 / "engine.json").write_text(
        '{"protocol": 2, "id": "badproto", "version": "1", "kind": "stt", "exec": "x"}',
        encoding="utf-8",
    )
    reg = EngineRegistry(tmp_path / "engines")
    engines = reg.scan()
    assert set(engines) == {"echo"}
    assert "broken" in reg.errors()
    assert "badproto" in reg.errors()
    with pytest.raises(DomainError) as ei:
        reg.get("broken")
    assert ei.value.code == ErrorCode.ENGINE_NOT_FOUND


def test_hello_and_shutdown(sup, echo_descriptor):
    async def go():
        ep = await sup.start_engine(echo_descriptor)
        assert ep.proc.returncode is None
        await sup.shutdown("echo")
        assert ep.proc.returncode == 0

    asyncio.run(go())


def test_load_ready(sup, echo_descriptor):
    async def go():
        ep = await sup.load(echo_descriptor, "echo", "/tmp")
        assert ep.model_id == "echo"
        await sup.shutdown("echo")

    asyncio.run(go())


def test_job_text_echo(sup, echo_descriptor):
    async def go():
        ep = await sup.load(echo_descriptor, "echo", "/tmp")
        res = await sup.run_job(
            ep,
            "job-1",
            {},
            [{"type": "text", "text": "سلام دنیا", "lang": "fa"}],
        )
        assert res["status"] == "done"
        assert res["result"]["text"] == "سلام دنیا"
        assert res["partial"] == "سلام دنیا"
        await sup.shutdown("echo")

    asyncio.run(go())


def test_job_audio_summary(sup, echo_descriptor):
    async def go():
        ep = await sup.load(echo_descriptor, "echo", "/tmp")
        res = await sup.run_job(
            ep,
            "job-a",
            {},
            [
                {"type": "audio", "samples": [0.0] * 1600, "rate": 16000, "channels": 1},
                {"type": "audio", "samples": [0.0] * 1600, "rate": 16000, "channels": 1},
            ],
        )
        assert res["status"] == "done"
        assert res["result"]["meta"]["audio_frames"] == 2
        assert res["result"]["meta"]["audio_samples"] == 3200
        await sup.shutdown("echo")

    asyncio.run(go())


def test_two_consecutive_jobs(sup, echo_descriptor):
    async def go():
        ep = await sup.load(echo_descriptor, "echo", "/tmp")
        r1 = await sup.run_job(ep, "j1", {}, [{"type": "text", "text": "یک"}])
        r2 = await sup.run_job(ep, "j2", {}, [{"type": "text", "text": "دو"}])
        assert r1["result"]["text"] == "یک"
        assert r2["result"]["text"] == "دو"
        await sup.shutdown("echo")

    asyncio.run(go())


def test_cancel_running_job(sup, echo_descriptor):
    async def go():
        ep = await sup.load(echo_descriptor, "echo", "/tmp")
        cancel = asyncio.Event()

        async def set_cancel_later():
            await asyncio.sleep(0.2)
            cancel.set()

        asyncio.create_task(set_cancel_later())
        inputs = [
            {"type": "audio", "samples": [0.0] * 1600, "rate": 16000, "channels": 1}
            for _ in range(50)
        ]
        res = await sup.run_job(ep, "job-c", {"delay_ms": 100}, inputs, cancel_event=cancel)
        assert res["status"] == "cancelled"
        # engine still usable for next job
        r2 = await sup.run_job(ep, "job-after", {}, [{"type": "text", "text": "بعد"}])
        assert r2["status"] == "done"
        assert r2["result"]["text"] == "بعد"
        await sup.shutdown("echo")

    asyncio.run(go())


def test_job_error_invalid_mode(sup, echo_descriptor):
    async def go():
        ep = await sup.load(echo_descriptor, "echo", "/tmp")
        res = await sup.run_job(ep, "j-bad", {"mode": "nope"}, [])
        assert res["status"] == "error"
        assert res["error_code"] == "invalid_input"
        await sup.shutdown("echo")

    asyncio.run(go())


def test_result_over_64kb(sup, echo_descriptor):
    async def go():
        ep = await sup.load(echo_descriptor, "echo", "/tmp")
        res = await sup.run_job(ep, "j-64k", {"mode": "big64k"}, [])
        assert res["status"] == "done"
        assert len(res["result"]["text"].encode("utf-8")) > 65536
        await sup.shutdown("echo")

    asyncio.run(go())


def test_result_over_8mb_chunked(sup, echo_descriptor):
    async def go():
        ep = await sup.load(echo_descriptor, "echo", "/tmp")
        res = await sup.run_job(ep, "j-8m", {"mode": "big8m"}, [])
        assert res["status"] == "done"
        assert len(res["chunks"]) >= 2
        assert all(len(c) <= 8_388_608 for c in res["chunks"])
        assert len(res["result"]["text"]) == 4_500_000
        await sup.shutdown("echo")

    asyncio.run(go())


def test_audio_out_callback(sup, echo_descriptor):
    async def go():
        # echo never emits audio_out, so we only check the callback is wired (no calls).
        ep = await sup.load(echo_descriptor, "echo", "/tmp")
        got = []
        res = await sup.run_job(
            ep,
            "j",
            {},
            [{"type": "audio", "samples": [1.0] * 4, "rate": 16000, "channels": 1}],
            on_audio_out=lambda samples, rate: got.append((samples, rate)),
        )
        assert res["status"] == "done"
        assert got == []
        await sup.shutdown("echo")

    asyncio.run(go())


def test_crash_is_detected(sup, echo_descriptor):
    async def go():
        ep = await sup.load(echo_descriptor, "echo", "/tmp")
        old_pid = ep.proc.pid
        os.kill(old_pid, 9)
        await ep.proc.wait()
        with pytest.raises(EngineCrashedError):
            await sup.run_job(ep, "j", {}, [{"type": "text", "text": "x"}])
        # one automatic restart: a fresh, live process with a new pid
        cur = sup._processes.get("echo")
        assert cur is not None and cur is not ep
        assert cur.proc.pid != old_pid
        assert cur.proc.returncode is None
        # the restarted engine is not loaded yet; the next load reuses the restarted process
        ep2 = await sup.load(echo_descriptor, "echo", "/tmp")
        assert ep2 is cur
        res = await sup.run_job(ep2, "j2", {}, [{"type": "text", "text": "y"}])
        assert res["status"] == "done"
        await sup.shutdown_all()

    asyncio.run(go())

def test_missing_executable_fails_to_start(tmp_path, echo_descriptor):
    shutil.copy(os.devnull, echo_descriptor.engine_dir / "engine-echo-placeholder")
    # remove the real binary
    (echo_descriptor.engine_dir / "engine-echo").unlink()
    sup = Supervisor(log_dir=tmp_path / "logs")

    async def go():
        with pytest.raises(EngineStartFailedError):
            await sup.start_engine(echo_descriptor)

    asyncio.run(go())


def test_shutdown_all_kills_children(tmp_path, echo_descriptor):
    async def go():
        sup = Supervisor(log_dir=tmp_path / "logs")
        ep = await sup.load(echo_descriptor, "echo", "/tmp")
        pid = ep.proc.pid
        await sup.shutdown_all()
        assert ep.proc.returncode == 0
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)

    asyncio.run(go())


def test_kill_terminates_engine_process(tmp_path, echo_descriptor):
    """Regression: `_close` used to set `ep.closed = True` before calling `_kill_group`, which
    returned early on `ep.closed`, so `Supervisor.kill()` never killed the process."""

    async def go():
        sup = Supervisor(log_dir=tmp_path / "logs")
        ep = await sup.load(echo_descriptor, "echo", "/tmp")
        pid = ep.proc.pid
        assert ep.proc.returncode is None
        await sup.kill("echo")
        assert "echo" not in sup._processes
        deadline = time.monotonic() + 5
        while ep.proc.returncode is None and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        assert ep.proc.returncode is not None
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)

    asyncio.run(go())


def test_audio_longer_than_8mb_payload_is_chunked(sup, echo_descriptor):
    """A file longer than ~131 s (one f32 frame > MAX_PAYLOAD_BYTES) must still run to `done`."""
    n = 2_300_000  # 9.2 MB as a single f32 frame
    expected_frames = -(-n // 1600)  # 100 ms frames at 16 kHz

    async def go():
        ep = await sup.load(echo_descriptor, "echo", "/tmp")
        res = await sup.run_job(
            ep,
            "job-big-audio",
            {},
            [{"type": "audio", "samples": [0.0] * n, "rate": 16000, "channels": 1}],
        )
        assert res["status"] == "done", res
        assert res["result"]["meta"]["audio_samples"] == n
        assert res["result"]["meta"]["audio_frames"] == expected_frames
        await sup.shutdown("echo")

    asyncio.run(go())


def test_text_payload_chunks_split_large_text_on_char_boundaries():
    text = "ا" * 4_500_000  # 9 MB UTF-8: more than one frame
    chunks = text_payload_chunks(text)
    assert len(chunks) >= 2
    assert all(len(c) <= MAX_TEXT_PAYLOAD_BYTES for c in chunks)
    rebuilt = "".join(json.loads(c.decode("utf-8"))["text"] for c in chunks)
    assert rebuilt == text


_STUCK_ENGINE = """#!/usr/bin/env python3
import json, struct, sys, time


def send(header):
    h = json.dumps(header).encode()
    sys.stdout.buffer.write(struct.pack("<II", len(h), 0) + h)
    sys.stdout.buffer.flush()


def read():
    prefix = sys.stdin.buffer.read(8)
    if len(prefix) < 8:
        return None
    hl, pl = struct.unpack("<II", prefix)
    header = json.loads(sys.stdin.buffer.read(hl).decode())
    if pl:
        sys.stdin.buffer.read(pl)
    return header


send({"type": "hello", "protocol": 1, "id": "stuck", "version": "0.1.0"})
while True:
    msg = read()
    if msg is None:
        break
    if msg["type"] == "load":
        send({"type": "ready"})
    elif msg["type"] == "start":
        # Never answers: neither `end` nor `cancel` is processed.
        time.sleep(60)
    elif msg["type"] == "shutdown":
        break
"""


def test_cancel_timeout_when_engine_ignores_cancel(tmp_path):
    """The 5 s cancel deadline must apply to the first `recv` after `cancel` is sent."""
    engine_dir = tmp_path / "engines" / "stuck"
    engine_dir.mkdir(parents=True)
    manifest = {
        "protocol": 1,
        "id": "stuck",
        "version": "0.1.0",
        "kind": "stt",
        "exec": "engine-stuck",
        "accepts": [{"type": "text"}],
    }
    (engine_dir / "engine.json").write_text(json.dumps(manifest), encoding="utf-8")
    exe = engine_dir / "engine-stuck"
    exe.write_text(_STUCK_ENGINE, encoding="utf-8")
    os.chmod(exe, 0o755)
    desc = EngineDescriptor(manifest=EngineManifest.from_dict(manifest), engine_dir=engine_dir)

    async def go():
        sup = Supervisor(
            log_dir=tmp_path / "logs",
            hello_timeout=5,
            load_timeout=10,
            cancel_timeout=0.5,
            shutdown_timeout=0.5,
        )
        ep = await sup.load(desc, "m", "/tmp")
        cancel = asyncio.Event()

        async def set_cancel_later():
            await asyncio.sleep(0.1)
            cancel.set()

        asyncio.create_task(set_cancel_later())
        started = time.monotonic()
        with pytest.raises(DomainError) as ei:
            await sup.run_job(
                ep, "job-stuck", {}, [{"type": "text", "text": "سلام"}], cancel_event=cancel
            )
        assert ei.value.code == ErrorCode.TIMEOUT
        assert time.monotonic() - started < 5.0
        await sup.kill("stuck")

    asyncio.run(go())


def test_engine_env_passes_bina_sequential(monkeypatch):
    from avakit.infrastructure.supervisor import _engine_env

    monkeypatch.setenv("BINA_SEQUENTIAL", "1")
    assert _engine_env().get("BINA_SEQUENTIAL") == "1"


_SLOW_ENGINE = """#!/usr/bin/env python3
import json, struct, sys, time


def send(header):
    h = json.dumps(header).encode()
    sys.stdout.buffer.write(struct.pack("<II", len(h), 0) + h)
    sys.stdout.buffer.flush()


def read():
    prefix = sys.stdin.buffer.read(8)
    if len(prefix) < 8:
        return None
    hl, pl = struct.unpack("<II", prefix)
    header = json.loads(sys.stdin.buffer.read(hl).decode())
    if pl:
        sys.stdin.buffer.read(pl)
    return header


send({"type": "hello", "protocol": 1, "id": "slow", "version": "0.1.0"})
while True:
    msg = read()
    if msg is None:
        break
    if msg["type"] == "load":
        send({"type": "ready"})
    elif msg["type"] == "start":
        block = msg.get("params", {}).get("block_ms", 0)
        if block:
            # Do not read stdin while blocked: the host pipe fills and live sends time out.
            time.sleep(block / 1000.0)
    elif msg["type"] == "end":
        jid = msg["job_id"]
        payload = json.dumps({"text": "ok", "segments": [], "lines": [], "meta": {}}).encode()
        h = json.dumps({"type": "result", "job_id": jid, "chunk": 0, "final": True}).encode()
        sys.stdout.buffer.write(struct.pack("<II", len(h), len(payload)) + h + payload)
        sys.stdout.buffer.flush()
        send({"type": "done", "job_id": jid})
    elif msg["type"] == "shutdown":
        break
"""


def test_live_overflow_closes_unresponsive_engine_and_next_job_works(tmp_path):
    """When live sends overflow and the engine ignores cancel, the engine is closed (no pending
    read left on a reused process) and the next job starts a fresh engine that works."""
    engine_dir = tmp_path / "engines" / "slow"
    engine_dir.mkdir(parents=True)
    manifest = {
        "protocol": 1,
        "id": "slow",
        "version": "0.1.0",
        "kind": "stt",
        "exec": "engine-slow",
        "accepts": [{"type": "audio", "rate": 16000, "channels": 1}],
    }
    (engine_dir / "engine.json").write_text(json.dumps(manifest), encoding="utf-8")
    exe = engine_dir / "engine-slow"
    exe.write_text(_SLOW_ENGINE, encoding="utf-8")
    os.chmod(exe, 0o755)
    desc = EngineDescriptor(manifest=EngineManifest.from_dict(manifest), engine_dir=engine_dir)

    async def go():
        sup = Supervisor(
            log_dir=tmp_path / "logs",
            hello_timeout=5,
            load_timeout=10,
            cancel_timeout=0.3,
            shutdown_timeout=0.5,
            send_timeout=0.3,
        )
        ep = await sup.load(desc, "m", "/tmp")
        pid = ep.proc.pid
        q: asyncio.Queue = asyncio.Queue()
        chunk = b"\x00\x00\x80\x3f" * 16000  # 1 s of f32 mono @ 16 kHz (64 KB)
        for _ in range(100):
            q.put_nowait(chunk)
        q.put_nowait(None)
        res = await sup.run_job(
            ep,
            "job-overflow",
            {"block_ms": 1500},
            [{"type": "live", "queue": q, "rate": 16000}],
        )
        assert res["status"] == "error"
        assert res["error_code"] == "audio_overflow"
        assert res["fatal"] is True
        assert sup._processes.get("slow") is None
        deadline = time.monotonic() + 5
        while ep.proc.returncode is None and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        assert ep.proc.returncode is not None
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
        # The next job starts a fresh engine and completes normally.
        res2 = await sup.load_and_run_job(
            desc, "m", "/tmp", {}, "job-next", [{"type": "text", "text": "سلام"}]
        )
        assert res2["status"] == "done"
        assert res2["result"]["text"] == "ok"
        await sup.shutdown_all()

    asyncio.run(go())


_BAD_CHUNK_ENGINE = """#!/usr/bin/env python3
import json, struct, sys


def send(header, payload=b""):
    h = json.dumps(header).encode()
    sys.stdout.buffer.write(struct.pack("<II", len(h), len(payload)) + h + payload)
    sys.stdout.buffer.flush()


def read():
    prefix = sys.stdin.buffer.read(8)
    if len(prefix) < 8:
        return None
    hl, pl = struct.unpack("<II", prefix)
    header = json.loads(sys.stdin.buffer.read(hl).decode())
    if pl:
        sys.stdin.buffer.read(pl)
    return header


send({"type": "hello", "protocol": 1, "id": "badchunk", "version": "0.1.0"})
while True:
    msg = read()
    if msg is None:
        break
    t = msg.get("type")
    if t == "load":
        send({"type": "ready"})
    elif t == "end":
        jid = msg["job_id"]
        # A bad job starts at chunk 1 instead of 0: the host raises `protocol_error`.
        chunk = 1 if jid.startswith("bad") else 0
        payload = json.dumps({"text": jid, "segments": [], "lines": [], "meta": {}}).encode()
        send({"type": "result", "job_id": jid, "chunk": chunk, "final": True}, payload)
        send({"type": "done", "job_id": jid})
    elif t == "shutdown":
        break
"""


def test_protocol_error_discards_engine(tmp_path):
    """A host-side protocol error must close the process (no stale frames for the next job)."""
    engine_dir = tmp_path / "engines" / "badchunk"
    engine_dir.mkdir(parents=True)
    manifest = {
        "protocol": 1,
        "id": "badchunk",
        "version": "0.1.0",
        "kind": "stt",
        "exec": "engine-badchunk",
        "accepts": [{"type": "text"}],
    }
    (engine_dir / "engine.json").write_text(json.dumps(manifest), encoding="utf-8")
    exe = engine_dir / "engine-badchunk"
    exe.write_text(_BAD_CHUNK_ENGINE, encoding="utf-8")
    os.chmod(exe, 0o755)
    desc = EngineDescriptor(manifest=EngineManifest.from_dict(manifest), engine_dir=engine_dir)

    async def go():
        sup = Supervisor(log_dir=tmp_path / "logs", hello_timeout=5, load_timeout=10)
        ep = await sup.load(desc, "m", "/tmp")
        with pytest.raises(DomainError) as ei:
            await sup.run_job(ep, "bad-job", {}, [{"type": "text", "text": "یک"}])
        assert ei.value.code == ErrorCode.PROTOCOL_ERROR
        assert ep.closed
        assert sup._processes.get("badchunk") is None
        # The next job gets a fresh process and returns its own result, not the failed job's.
        res = await sup.load_and_run_job(
            desc, "m", "/tmp", {}, "good-job", [{"type": "text", "text": "دو"}]
        )
        assert res["status"] == "done"
        assert res["result"]["text"] == "good-job"
        await sup.shutdown_all()

    asyncio.run(go())
