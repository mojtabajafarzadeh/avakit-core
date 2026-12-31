"""Engine lifecycle tests: `load` params come from manifest `"load": true` flags, and model
status checks run off the event loop for both single jobs and pipeline graph runs."""
import asyncio
import json
import os
import threading

from avakit.application.job_runner import AppState, start_job
from avakit.application.pipeline_runner import start_pipeline_run
from avakit.config import Settings
from avakit.domain.job import JobStatus

_COUNTER_ENGINE = """#!/usr/bin/env python3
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


def log(event):
    with open("engine-events.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(event, sort_keys=True) + "\\n")


send({"type": "hello", "protocol": 1, "id": "counter", "version": "0.1.0"})
while True:
    msg = read()
    if msg is None:
        break
    t = msg.get("type")
    if t == "load":
        log({"event": "load", "params": msg.get("params", {})})
        send({"type": "ready"})
    elif t == "start":
        log({"event": "start", "params": msg.get("params", {})})
    elif t == "end":
        jid = msg["job_id"]
        payload = json.dumps({"text": "ok", "segments": [], "lines": [], "meta": {}}).encode()
        send({"type": "result", "job_id": jid, "chunk": 0, "final": True}, payload)
        send({"type": "done", "job_id": jid})
    elif t == "shutdown":
        break
"""


def _make_state(tmp_path, manifest):
    data_dir = tmp_path / "data"
    engine_dir = data_dir / "engines" / manifest["id"]
    engine_dir.mkdir(parents=True)
    (engine_dir / "engine.json").write_text(json.dumps(manifest), encoding="utf-8")
    exe = engine_dir / manifest["exec"]
    exe.write_text(
        _COUNTER_ENGINE.replace('"id": "counter"', f'"id": "{manifest["id"]}"'), encoding="utf-8"
    )
    os.chmod(exe, 0o755)
    state = AppState(Settings(data_dir=data_dir), token=None)
    state.engines.scan()
    return state, engine_dir


def _manifest(engine_id="counter", models=None):
    return {
        "protocol": 1,
        "id": engine_id,
        "version": "0.1.0",
        "kind": "stt",
        "exec": f"engine-{engine_id}",
        "accepts": [{"type": "text"}],
        "produces": ["text"],
        "models": models or [],
        "params": {
            "language": {"type": "enum", "default": "fa", "options": ["fa", "en"]},
            "threads": {"type": "integer", "default": 4, "min": 1, "max": 16, "load": True},
        },
    }


def _events(engine_dir):
    path = engine_dir / "engine-events.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]


def test_only_manifest_load_params_trigger_engine_load(tmp_path):
    async def go():
        state, engine_dir = _make_state(tmp_path, _manifest())
        try:
            async def run(params):
                job = start_job(
                    state,
                    "counter",
                    None,
                    "/tmp",
                    params,
                    [{"type": "text", "text": "سلام"}],
                )
                await state.job_tasks[job.id]
                assert job.status == JobStatus.DONE, job.error_message
                return job

            await run({"language": "fa", "threads": 4})
            await run({"language": "en", "threads": 4})  # non-load param: no new `load`
            events = _events(engine_dir)
            loads = [e for e in events if e["event"] == "load"]
            starts = [e for e in events if e["event"] == "start"]
            assert len(loads) == 1
            assert loads[0]["params"] == {"threads": 4}
            # Job-time params still reach `start` in full.
            assert [s["params"]["language"] for s in starts] == ["fa", "en"]

            await run({"language": "en", "threads": 8})  # load param: reloads the engine
            loads = [e for e in _events(engine_dir) if e["event"] == "load"]
            assert len(loads) == 2
            assert loads[1]["params"] == {"threads": 8}
        finally:
            await state.supervisor.shutdown_all()
            state.close()

    asyncio.run(go())


def test_model_status_runs_off_event_loop_for_job_and_graph(tmp_path):
    models = [{"id": "m1", "default": True, "files": [{"name": "model.bin"}]}]

    async def go():
        state, _engine_dir = _make_state(tmp_path, _manifest("offload", models=models))
        model_dir = state.models.model_dir("offload", "m1")
        model_dir.mkdir(parents=True, exist_ok=True)
        (model_dir / "model.bin").write_bytes(b"model")
        main_thread = threading.current_thread().name
        seen: list[str] = []
        original = state.models.model_status

        def recording_status(descriptor, model):
            seen.append(threading.current_thread().name)
            return original(descriptor, model)

        state.models.model_status = recording_status
        try:
            job = start_job(
                state,
                "offload",
                None,
                None,
                {"language": "fa", "threads": 4},
                [{"type": "text", "text": "سلام"}],
            )
            await state.job_tasks[job.id]
            assert job.status == JobStatus.DONE, job.error_message
            assert seen and all(name != main_thread for name in seen), seen

            seen.clear()
            pipeline = {
                "id": "a" * 32,
                "name": "graph offload",
                "nodes": [
                    {
                        "id": "n1",
                        "kind": "stt",
                        "engine_id": None,
                        "model_id": None,
                        "params": {},
                        "position": {"x": 0, "y": 0},
                    }
                ],
                "edges": [],
            }
            rec = start_pipeline_run(
                state, pipeline, [{"type": "text", "text": "سلام"}], model_dir=None
            )
            await state.pipeline_runs[rec["run_id"]]["_task"]
            assert state.pipeline_runs[rec["run_id"]]["status"] == "done"
            assert seen and all(name != main_thread for name in seen), seen
        finally:
            await state.supervisor.shutdown_all()
            state.close()

    asyncio.run(go())
