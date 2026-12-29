"""Smoke-test a built avakit-core executable on the current platform.

Verifies --version, --check, resource extraction, server startup, all bundled engines, a real
echo job backed by the bundled ffmpeg WAV decoder, and a clean server shutdown.
"""
from __future__ import annotations

import argparse
import array
import json
import math
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

EXPECTED_ENGINES = {"echo", "tinyasr", "pokka", "dpdfnet", "bina", "llm-api", "llama", "tinytranslate"}
TOKEN = "release-smoke-token"


def http_json(
    url: str,
    method: str = "GET",
    payload: dict | None = None,
    token: str | None = None,
    timeout: float = 20.0,
):
    headers = {}
    if token:
        headers["X-Avakit-Token"] = token
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def make_wav(path: Path, seconds: float = 0.5, rate: int = 16000) -> None:
    frames = int(seconds * rate)
    pcm = array.array(
        "h",
        (
            int(round(0.25 * 32767 * math.sin(2.0 * math.pi * 440.0 * i / rate)))
            for i in range(frames)
        ),
    )
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())


def tail_file(path: Path, limit: int = 12000) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[-limit:]


def run_smoke(binary: Path, version: str, timeout: float = 240.0) -> None:
    if not binary.is_file():
        raise AssertionError(f"binary not found: {binary}")
    base = Path(tempfile.mkdtemp(prefix="avakit-smoke-"))
    data_dir = base / "avakit"
    log_path = base / "server.log"
    env = os.environ.copy()
    for key in (
        "AVAKIT_FFMPEG_BIN",
        "AVAKIT_DATA_DIR",
        "AVAKIT_HOST",
        "AVAKIT_PORT",
        "AVAKIT_TOKEN",
        "AVAKIT_HF_ENDPOINT",
    ):
        env.pop(key, None)
    proc: subprocess.Popen | None = None
    log_file = None
    try:
        version_proc = subprocess.run(
            [str(binary), "--version"],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )
        if version_proc.returncode != 0:
            raise AssertionError(
                f"--version failed ({version_proc.returncode}): {version_proc.stderr}"
            )
        expected_version = f"avakit-core {version}"
        if version_proc.stdout.strip() != expected_version:
            raise AssertionError(
                f"unexpected --version output: {version_proc.stdout!r} (expected {expected_version!r})"
            )
        print(version_proc.stdout.strip(), flush=True)

        check_proc = subprocess.run(
            [str(binary), "--check", "--data-dir", str(base)],
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
        )
        if check_proc.stdout:
            print(check_proc.stdout, flush=True)
        if check_proc.returncode != 0:
            raise AssertionError(
                f"--check failed ({check_proc.returncode})\nstdout:\n{check_proc.stdout}\nstderr:\n{check_proc.stderr}"
            )
        if "self-check: ok" not in check_proc.stdout:
            raise AssertionError("--check did not report self-check: ok")

        extracted_ffmpeg = data_dir / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
        if not extracted_ffmpeg.is_file():
            raise AssertionError(f"ffmpeg was not extracted to {extracted_ffmpeg}")
        for engine_id in sorted(EXPECTED_ENGINES):
            engine_dir = data_dir / "engines" / engine_id
            manifest_path = engine_dir / "engine.json"
            if not manifest_path.is_file():
                raise AssertionError(f"engine manifest not extracted: {manifest_path}")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            exec_name = str(manifest["exec"])
            candidates = [engine_dir / exec_name]
            if os.name == "nt" and not exec_name.lower().endswith(".exe"):
                candidates.insert(0, engine_dir / f"{exec_name}.exe")
            if not any(p.is_file() for p in candidates):
                raise AssertionError(f"engine executable not extracted: {candidates[0]}")

        port = free_port()
        log_file = open(log_path, "wb")
        popen_kwargs = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        proc = subprocess.Popen(
            [
                str(binary),
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--data-dir",
                str(base),
                "--token",
                TOKEN,
                "--log-level",
                "info",
            ],
            stdout=log_file,
            stderr=subprocess.STDOUT,
            env=env,
            **popen_kwargs,
        )
        base_url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + timeout
        health = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise AssertionError(
                    f"server exited early with code {proc.returncode}\n{tail_file(log_path)}"
                )
            try:
                status, data = http_json(f"{base_url}/api/health", timeout=2.0)
                if status == 200 and data.get("status") == "ok":
                    health = data
                    break
            except Exception:
                time.sleep(0.25)
        if health is None:
            raise AssertionError(f"server health check timed out\n{tail_file(log_path)}")
        if not EXPECTED_ENGINES.issubset(set(health.get("engines") or [])):
            raise AssertionError(f"/api/health engines mismatch: {health}")

        status, engines_data = http_json(f"{base_url}/api/engines", token=TOKEN)
        if status != 200:
            raise AssertionError(f"/api/engines returned {status}")
        engine_ids = {e["id"] for e in engines_data.get("engines", [])}
        if engine_ids != EXPECTED_ENGINES:
            raise AssertionError(
                f"/api/engines ids {sorted(engine_ids)} != {sorted(EXPECTED_ENGINES)}"
            )
        if engines_data.get("errors"):
            raise AssertionError(f"/api/engines reported errors: {engines_data['errors']}")

        wav_path = base / "smoke.wav"
        make_wav(wav_path)
        status, job = http_json(
            f"{base_url}/api/jobs",
            method="POST",
            payload={
                "engine_id": "echo",
                "model_dir": str(base),
                "params": {},
                "inputs": [
                    {"type": "audio", "path": str(wav_path), "rate": 16000, "channels": 1}
                ],
            },
            token=TOKEN,
        )
        if status != 200:
            raise AssertionError(f"POST /api/jobs returned {status}: {job}")
        job_id = job["id"]
        job_deadline = time.monotonic() + 90.0
        final_job = None
        while time.monotonic() < job_deadline:
            _status, final_job = http_json(f"{base_url}/api/jobs/{job_id}", token=TOKEN)
            if final_job.get("status") in ("done", "error", "cancelled"):
                break
            time.sleep(0.1)
        if not final_job or final_job.get("status") != "done":
            raise AssertionError(f"echo audio job failed: {final_job}\n{tail_file(log_path)}")
        meta = (final_job.get("result") or {}).get("meta") or {}
        if int(meta.get("audio_samples") or 0) != 8000:
            raise AssertionError(f"unexpected echo audio result meta: {meta}")
        print(f"smoke job {job_id} done ({meta.get('audio_samples')} decoded samples)", flush=True)

        ok = stop_server(proc, log_file, log_path)
        proc = None
        if not ok:
            raise AssertionError(f"server did not shut down cleanly\n{tail_file(log_path)}")
        print("clean shutdown: ok", flush=True)
    finally:
        if proc is not None and proc.poll() is None:
            try:
                stop_server(proc, None, log_path)
            except Exception:
                proc.kill()
        if log_file is not None:
            try:
                log_file.close()
            except OSError:
                pass
        shutil.rmtree(base, ignore_errors=True)


def _shutdown_was_graceful(log_path: Path, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        text = tail_file(log_path, limit=50000)
        if "Application shutdown complete" in text or "Finished server process" in text:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.2)


def stop_server(proc: subprocess.Popen, log_file, log_path: Path) -> bool:
    if proc.poll() is not None:
        return _shutdown_was_graceful(log_path)
    if os.name == "nt":
        try:
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        except (OSError, ValueError):
            proc.terminate()
    else:
        proc.terminate()
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
        print(tail_file(log_path), file=sys.stderr)
        return False
    if log_file is not None:
        try:
            log_file.flush()
        except OSError:
            pass
    if not _shutdown_was_graceful(log_path):
        print(tail_file(log_path), file=sys.stderr)
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, help="built executable to test")
    parser.add_argument("--version", required=True, help="expected release version")
    parser.add_argument("--timeout", type=float, default=240.0, help="startup/check timeout in seconds")
    args = parser.parse_args(argv)
    try:
        run_smoke(Path(args.binary).resolve(), args.version, args.timeout)
    except Exception as exc:  # noqa: BLE001
        print(f"SMOKE TEST FAILED: {exc}", file=sys.stderr)
        return 1
    print("smoke test: ok", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
