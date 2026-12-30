"""Graph pipeline model, migration, runner fan-out/targeted inputs and status tests."""
import io
import json
import shutil
import struct
import time
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from avakit.config import Settings
from avakit.infrastructure.db import Database, SCHEMA_VERSION
from avakit.infrastructure.pipeline_store import PipelineStore
from avakit.main import create_app

TOKEN = "test-token-graph"
H = {"X-Avakit-Token": TOKEN}


@pytest.fixture()
def client(tmp_path, echo_engine_dir):
    data_dir = tmp_path / "data"
    (data_dir / "engines").mkdir(parents=True)
    shutil.copytree(echo_engine_dir, data_dir / "engines" / "echo")
    app = create_app(Settings(port=8765, data_dir=data_dir), token=TOKEN, token_provided=True)
    with TestClient(app, base_url="http://localhost:8765", headers=H) as c:
        yield c


def _node(nid, kind="stt", engine_id="echo", port_x=0, port_y=0, params=None):
    return {
        "id": nid,
        "kind": kind,
        "engine_id": engine_id,
        "model_id": None,
        "params": params or {},
        "position": {"x": port_x, "y": port_y},
    }


def _edge(eid, source, target, target_port="text"):
    return {
        "id": eid,
        "source": source,
        "target": target,
        "source_port": "out",
        "target_port": target_port,
    }


def _wait_run(c, run_id, timeout_s=30.0):
    deadline = time.time() + timeout_s
    rec = None
    while time.time() < deadline:
        rec = c.get(f"/api/pipeline-runs/{run_id}").json()
        if rec["status"] in ("done", "error", "cancelled"):
            return rec
        time.sleep(0.03)
    raise AssertionError(f"run {run_id} did not finish: {rec}")


def _mutate_echo_accepts(client, accepts):
    data_dir = Path(client.app.state.avakit.settings.data_dir)
    path = data_dir / "engines" / "echo" / "engine.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["accepts"] = accepts
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    assert client.post("/api/engines/scan").status_code == 200


def test_migration_8_and_legacy_steps_conversion(tmp_path):
    db = Database(tmp_path / "avakit.db")
    assert SCHEMA_VERSION >= 8 and db.schema_version() >= 8
    cols = [r["name"] for r in db.conn.execute("PRAGMA table_info(pipelines)").fetchall()]
    assert "graph_json" in cols
    now = int(time.time())
    pid = "a" * 32
    with db.conn:
        db.conn.execute(
            "INSERT INTO pipelines(id, name, preset, steps_json, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (pid, "old linear", 0, json.dumps([{"kind": "stt"}, {"kind": "tts"}]), now, now),
        )
    store = PipelineStore(db)
    p = store.get(pid)
    assert [s["kind"] for s in p["steps"]] == ["stt", "tts"]
    assert [n["id"] for n in p["nodes"]] == ["n1", "n2"]
    assert [n["engine_id"] for n in p["nodes"]] == [None, None]
    assert p["nodes"][0]["position"] != p["nodes"][1]["position"]
    assert p["edges"] == [
        {
            "id": "e1",
            "source": "n1",
            "target": "n2",
            "source_port": "out",
            "target_port": "in",
        }
    ]
    row = db.conn.execute("SELECT graph_json FROM pipelines WHERE id=?", (pid,)).fetchone()
    assert row["graph_json"] is not None
    db.close()


def test_graph_crud_positions_validation_and_presets(client):
    presets = client.get("/api/pipelines").json()["pipelines"]
    assert len(presets) == 3
    assert all(p["preset"] and p["nodes"] and p["edges"] for p in presets)
    assert [[s["kind"] for s in p["steps"]] for p in presets] == [
        ["denoise", "stt"],
        ["ocr", "tts"],
        ["stt", "tts"],
    ]
    assert presets[0]["nodes"][0]["id"] == "n1"
    assert presets[0]["edges"][0]["target_port"] == "in"

    r = client.post(
        "/api/pipelines",
        json={
            "name": "graph",
            "nodes": [_node("a", port_x=10, port_y=20), _node("b", port_x=400, port_y=80)],
            "edges": [_edge("e1", "a", "b")],
        },
    )
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["nodes"][0]["position"] == {"x": 10.0, "y": 20.0}
    assert p["nodes"][1]["position"] == {"x": 400.0, "y": 80.0}
    assert p["edges"][0]["target_port"] == "text"
    assert [s["kind"] for s in p["steps"]] == ["stt", "stt"]

    r = client.put(
        f"/api/pipelines/{p['id']}",
        json={"name": "graph moved", "nodes": [_node("a", port_x=50, port_y=60)], "edges": []},
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "graph moved"
    assert r.json()["nodes"][0]["position"] == {"x": 50.0, "y": 60.0}
    assert r.json()["edges"] == []

    # legacy steps input still accepted and converted to an auto-node linear graph
    r = client.post(
        "/api/pipelines",
        json={"name": "legacy", "steps": [{"kind": "stt"}, {"kind": "tts"}]},
    )
    assert r.status_code == 200, r.text
    lp = r.json()
    assert [n["engine_id"] for n in lp["nodes"]] == [None, None]
    assert lp["nodes"][0]["id"] == "n1"
    assert lp["edges"][0]["target_port"] == "in"

    # cycle rejection
    r = client.post(
        "/api/pipelines",
        json={
            "name": "cycle",
            "nodes": [_node("a"), _node("b")],
            "edges": [_edge("e1", "a", "b"), _edge("e2", "b", "a")],
        },
    )
    assert r.status_code == 400 and r.json()["code"] == "invalid_request"
    # duplicate edge id / duplicate target port / unknown node
    for body in (
        {
            "name": "dup edge id",
            "nodes": [_node("a"), _node("b"), _node("c")],
            "edges": [
                {"id": "x", "source": "a", "target": "b", "target_port": "text"},
                {"id": "x", "source": "a", "target": "c", "target_port": "text"},
            ],
        },
        {
            "name": "dup port",
            "nodes": [_node("a"), _node("b"), _node("c")],
            "edges": [
                {"id": "e1", "source": "a", "target": "c", "target_port": "text"},
                {"id": "e2", "source": "b", "target": "c", "target_port": "text"},
            ],
        },
        {
            "name": "unknown",
            "nodes": [_node("a")],
            "edges": [{"id": "e1", "source": "a", "target": "zz", "target_port": "text"}],
        },
    ):
        r = client.post("/api/pipelines", json=body)
        assert r.status_code == 400 and r.json()["code"] == "invalid_request", body["name"]


def test_graph_fanout_targeted_roots_and_optional_port(client):
    r = client.post(
        "/api/pipelines",
        json={
            "name": "fanout",
            "nodes": [_node("n1"), _node("n2"), _node("n3")],
            "edges": [_edge("e1", "n1", "n2"), _edge("e2", "n1", "n3")],
        },
    )
    pid = r.json()["id"]
    r = client.post(
        f"/api/pipelines/{pid}/run",
        json={
            "model_dir": "/tmp",
            "inputs": [{"type": "text", "text": "سلام", "node_id": "n1", "port": "text"}],
        },
    )
    assert r.status_code == 200, r.text
    rec = _wait_run(client, r.json()["run_id"])
    assert rec["status"] == "done", rec
    assert len(rec["job_ids"]) == 3 and len(rec["artifacts"]) == 3
    assert [s["status"] for s in rec["steps"]] == ["done", "done", "done"]
    assert [s["node_id"] for s in rec["steps"]] == ["n1", "n2", "n3"]
    assert rec["steps"][0]["text"] == "سلام"
    assert rec["steps"][1]["text"] == "سلام"
    assert rec["steps"][2]["text"] == "سلام"
    a1 = client.get(f"/api/artifacts/{rec['artifacts'][0]}").json()
    a2 = client.get(f"/api/artifacts/{rec['artifacts'][1]}").json()
    a3 = client.get(f"/api/artifacts/{rec['artifacts'][2]}").json()
    assert a2["parent_id"] == a1["id"] and a3["parent_id"] == a1["id"]

    # targeted inputs for two independent roots
    r = client.post(
        "/api/pipelines",
        json={"name": "two roots", "nodes": [_node("r1"), _node("r2")], "edges": []},
    )
    pid2 = r.json()["id"]
    r = client.post(
        f"/api/pipelines/{pid2}/run",
        json={
            "model_dir": "/tmp",
            "inputs": [
                {"type": "text", "text": "A", "node_id": "r1", "port": "text"},
                {"type": "text", "text": "B", "node_id": "r2", "port": "text"},
            ],
        },
    )
    rec2 = _wait_run(client, r.json()["run_id"])
    assert rec2["status"] == "done", rec2
    assert [s["text"] for s in rec2["steps"]] == ["A", "B"]

    # optional input port unwired is ignored; the required text port works
    _mutate_echo_accepts(
        client, [{"type": "text"}, {"type": "audio", "rate": 16000, "channels": 1, "optional": True}]
    )
    r = client.post(
        "/api/pipelines",
        json={"name": "optional", "nodes": [_node("only")], "edges": []},
    )
    pid3 = r.json()["id"]
    r = client.post(
        f"/api/pipelines/{pid3}/run",
        json={
            "model_dir": "/tmp",
            "inputs": [{"type": "text", "text": "اختیاری", "node_id": "only", "port": "text"}],
        },
    )
    rec3 = _wait_run(client, r.json()["run_id"])
    assert rec3["status"] == "done", rec3
    assert rec3["steps"][0]["text"] == "اختیاری"


def test_graph_type_mismatch_error_skips_rest_and_keeps_artifact(client):
    r = client.post(
        "/api/pipelines",
        json={
            "name": "bad type",
            "nodes": [_node("n1"), _node("n2"), _node("n3")],
            "edges": [_edge("e1", "n1", "n2", target_port="audio"), _edge("e2", "n2", "n3")],
        },
    )
    pid = r.json()["id"]
    r = client.post(
        f"/api/pipelines/{pid}/run",
        json={
            "model_dir": "/tmp",
            "inputs": [{"type": "text", "text": "سلام", "node_id": "n1", "port": "text"}],
        },
    )
    rec = _wait_run(client, r.json()["run_id"])
    assert rec["status"] == "error", rec
    assert rec["error_step"] == 1 and rec["error_node_id"] == "n2"
    assert rec["error_code"] == "invalid_input"
    assert [s["status"] for s in rec["steps"]] == ["done", "error", "skipped"]
    assert [s["node_id"] for s in rec["steps"]] == ["n1", "n2", "n3"]
    assert len(rec["artifacts"]) == 1 and len(rec["job_ids"]) == 1
    art = client.get(f"/api/artifacts/{rec['artifacts'][0]}").json()
    assert art["text"] == "سلام"
    assert client.get("/api/artifacts").json()["total"] == 1


def test_graph_missing_required_and_targeted_input_validation(client):
    r = client.post(
        "/api/pipelines",
        json={"name": "needs input", "nodes": [_node("n1")], "edges": []},
    )
    pid = r.json()["id"]
    r = client.post(f"/api/pipelines/{pid}/run", json={"model_dir": "/tmp", "inputs": []})
    assert r.status_code == 200, r.text
    rec = _wait_run(client, r.json()["run_id"])
    assert rec["status"] == "error"
    assert rec["steps"][0]["status"] == "error"
    assert rec["steps"][0]["error_code"] == "invalid_input"

    for inp, expected in (
        ({"type": "text", "text": "x", "node_id": "nope", "port": "text"}, 400),
        ({"type": "text", "text": "x", "node_id": "n1", "port": "nope"}, 400),
        ({"type": "text", "text": "x", "port": "text"}, 400),
    ):
        r = client.post(f"/api/pipelines/{pid}/run", json={"model_dir": "/tmp", "inputs": [inp]})
        assert r.status_code == expected, (inp, r.text)
    r = client.post(
        f"/api/pipelines/{pid}/run",
        json={
            "model_dir": "/tmp",
            "inputs": [
                {"type": "text", "text": "x", "node_id": "n1", "port": "text"},
                {"type": "text", "text": "y", "node_id": "n1", "port": "text"},
            ],
        },
    )
    assert r.status_code == 400


def _wav_bytes(seconds: float = 0.2, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    w = wave.open(buf, "wb")
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(rate)
    frames = int(seconds * rate)
    w.writeframes(struct.pack(f"<{frames}h", *([1000] * frames)))
    w.close()
    return buf.getvalue()


def test_graph_cancel_marks_remaining_cancelled(client):
    r = client.post(
        "/api/pipelines",
        json={
            "name": "slow graph",
            "nodes": [_node("n1", params={"delay_ms": 800}), _node("n2")],
            "edges": [_edge("e1", "n1", "n2")],
        },
    )
    pid = r.json()["id"]
    up = client.post(
        "/api/uploads",
        files={"file": ("slow.wav", _wav_bytes(), "audio/wav")},
        data={"mime": "audio/wav"},
    )
    assert up.status_code == 200, up.text
    r = client.post(
        f"/api/pipelines/{pid}/run",
        json={
            "model_dir": "/tmp",
            "inputs": [
                {
                    "type": "audio",
                    "upload_id": up.json()["id"],
                    "node_id": "n1",
                    "port": "audio",
                }
            ],
        },
    )
    run_id = r.json()["run_id"]
    deadline = time.time() + 10
    while time.time() < deadline:
        cur = client.get(f"/api/pipeline-runs/{run_id}").json()
        if any(s["status"] == "running" for s in cur["steps"]):
            break
        if cur["status"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.02)
    r = client.post(f"/api/pipeline-runs/{run_id}/cancel")
    assert r.status_code == 200
    rec = _wait_run(client, run_id)
    assert rec["status"] == "cancelled", rec
    assert rec["steps"][-1]["status"] == "cancelled"


def test_graph_step_events_include_node_id_and_skipped(client):
    r = client.post(
        "/api/pipelines",
        json={
            "name": "event graph",
            "nodes": [
                _node("a"),
                _node("b", params={"mode": "bogus"}),
                _node("c"),
            ],
            "edges": [_edge("e1", "a", "b"), _edge("e2", "b", "c")],
        },
    )
    pid = r.json()["id"]
    with client.websocket_connect(f"/ws?token={TOKEN}") as ws:
        assert ws.receive_json()["event"] == "hello"
        r = client.post(
            f"/api/pipelines/{pid}/run",
            json={
                "model_dir": "/tmp",
                "inputs": [{"type": "text", "text": "سلام", "node_id": "a", "port": "text"}],
            },
        )
        run_id = r.json()["run_id"]
        events = []
        for _ in range(80):
            ev = ws.receive_json()
            events.append(ev)
            if ev.get("event") == "pipeline://terminal":
                break
    step_events = [e for e in events if e.get("event") == "pipeline://step"]
    assert step_events and all(e.get("node_id") for e in step_events)
    by_node = {}
    for e in step_events:
        by_node[e["node_id"]] = e["step"]["status"]
    assert by_node.get("a") == "done"
    assert by_node.get("b") == "error"
    assert by_node.get("c") == "skipped"
    terminal = [e for e in events if e.get("event") == "pipeline://terminal"]
    assert terminal and terminal[0]["run"]["run_id"] == run_id
