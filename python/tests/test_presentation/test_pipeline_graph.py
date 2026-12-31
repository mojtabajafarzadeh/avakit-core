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



def _endpoint_node(nid, kind, label, ports):
    return {
        "id": nid,
        "kind": kind,
        "label": label,
        "ports": ports,
        "position": {"x": 0, "y": 0},
    }


def _ep_edge(eid, source, source_port, target, target_port):
    return {
        "id": eid,
        "source": source,
        "source_port": source_port,
        "target": target,
        "target_port": target_port,
    }


def _upload_audio(client, name="input.wav"):
    r = client.post(
        "/api/uploads",
        files={"file": (name, _wav_bytes(0.2), "audio/wav")},
        data={"mime": "audio/wav"},
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_input_output_nodes_save_reload_and_steps_view(client):
    r = client.post(
        "/api/pipelines",
        json={
            "name": "endpoint nodes",
            "nodes": [
                _endpoint_node(
                    "in1",
                    "input",
                    "ورودی اعلان",
                    [
                        {"id": "text_in", "label": "متن اعلان", "type": "text"},
                        {"id": "audio_ref", "label": "صدای مرجع", "type": "audio"},
                    ],
                ),
                _node("n1", engine_id="echo"),
                _endpoint_node(
                    "out1",
                    "output",
                    "نتیجه نهایی",
                    [{"id": "p1", "label": "خروجی متن", "type": "text"}],
                ),
            ],
            "edges": [
                _ep_edge("e1", "in1", "text_in", "n1", "text"),
                _ep_edge("e2", "n1", "out", "out1", "p1"),
            ],
        },
    )
    assert r.status_code == 200, r.text
    p = r.json()
    assert [s["kind"] for s in p["steps"]] == ["stt"]
    by_id = {n["id"]: n for n in p["nodes"]}
    assert by_id["in1"]["label"] == "ورودی اعلان"
    assert by_id["in1"]["ports"] == [
        {"id": "text_in", "label": "متن اعلان", "type": "text"},
        {"id": "audio_ref", "label": "صدای مرجع", "type": "audio"},
    ]
    assert by_id["out1"]["label"] == "نتیجه نهایی"
    assert by_id["out1"]["ports"] == [{"id": "p1", "label": "خروجی متن", "type": "text"}]
    assert p["edges"][0]["source_port"] == "text_in"
    assert p["edges"][1]["target_port"] == "p1"

    got = client.get(f"/api/pipelines/{p['id']}")
    assert got.status_code == 200
    g = got.json()
    assert [s["kind"] for s in g["steps"]] == ["stt"]
    g_by_id = {n["id"]: n for n in g["nodes"]}
    assert g_by_id["in1"]["ports"][1]["type"] == "audio"
    assert g_by_id["out1"]["label"] == "نتیجه نهایی"

    # duplicate port ids are rejected; missing ids are generated stably
    bad = client.post(
        "/api/pipelines",
        json={
            "name": "dup ports",
            "nodes": [
                _endpoint_node(
                    "in1",
                    "input",
                    "x",
                    [
                        {"id": "p", "label": "a", "type": "text"},
                        {"id": "p", "label": "b", "type": "text"},
                    ],
                )
            ],
            "edges": [],
        },
    )
    assert bad.status_code == 400 and bad.json()["code"] == "invalid_request"
    gen = client.post(
        "/api/pipelines",
        json={
            "name": "gen ports",
            "nodes": [
                {
                    "id": "in1",
                    "kind": "input",
                    "ports": [{"label": "a", "type": "text"}],
                }
            ],
            "edges": [],
        },
    )
    assert gen.status_code == 200, gen.text
    assert gen.json()["nodes"][0]["ports"][0]["id"] == "p1"


def test_input_node_two_same_type_ports_and_direct_outputs(client):
    r = client.post(
        "/api/pipelines",
        json={
            "name": "two text ports",
            "nodes": [
                _endpoint_node(
                    "in1",
                    "input",
                    "دو متن",
                    [
                        {"id": "first", "label": "متن اول", "type": "text"},
                        {"id": "second", "label": "متن دوم", "type": "text"},
                    ],
                ),
                _endpoint_node(
                    "out1",
                    "output",
                    "خروجی",
                    [
                        {"id": "o1", "label": "اول", "type": "text"},
                        {"id": "o2", "label": "دوم", "type": "text"},
                    ],
                ),
            ],
            "edges": [
                _ep_edge("e1", "in1", "first", "out1", "o1"),
                _ep_edge("e2", "in1", "second", "out1", "o2"),
            ],
        },
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    r = client.post(
        f"/api/pipelines/{pid}/run",
        json={
            "model_dir": "/tmp",
            "inputs": [
                {"type": "text", "text": "الف", "node_id": "in1", "port": "first"},
                {"type": "text", "text": "ب", "node_id": "in1", "port": "second"},
            ],
        },
    )
    assert r.status_code == 200, r.text
    rec = _wait_run(client, r.json()["run_id"])
    assert rec["status"] == "done", rec
    assert rec["job_ids"] == []
    assert [s["status"] for s in rec["steps"]] == ["done", "done"]
    outputs = {o["port"]: o for o in rec["outputs"]}
    assert set(outputs) == {"o1", "o2"}
    assert outputs["o1"]["node_id"] == "out1" and outputs["o1"]["type"] == "text"
    assert outputs["o1"]["artifact_id"] != outputs["o2"]["artifact_id"]
    a1 = client.get(f"/api/artifacts/{outputs['o1']['artifact_id']}").json()
    a2 = client.get(f"/api/artifacts/{outputs['o2']['artifact_id']}").json()
    assert a1["text"] == "الف" and a2["text"] == "ب"
    assert len(rec["artifacts"]) == 2


def test_input_node_text_and_audio_to_same_engine(client):
    _mutate_echo_accepts(
        client,
        [
            {"type": "text"},
            {"type": "audio", "rate": 16000, "channels": 1, "optional": True},
        ],
    )
    r = client.post(
        "/api/pipelines",
        json={
            "name": "text and audio",
            "nodes": [
                _endpoint_node(
                    "in1",
                    "input",
                    "ورودی ترکیبی",
                    [
                        {"id": "text_in", "label": "متن", "type": "text"},
                        {"id": "audio_in", "label": "صدا", "type": "audio"},
                    ],
                ),
                _node("n1", engine_id="echo"),
            ],
            "edges": [
                _ep_edge("e1", "in1", "text_in", "n1", "text"),
                _ep_edge("e2", "in1", "audio_in", "n1", "audio"),
            ],
        },
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    audio_id = _upload_audio(client, "ref.wav")
    r = client.post(
        f"/api/pipelines/{pid}/run",
        json={
            "model_dir": "/tmp",
            "inputs": [
                {"type": "text", "text": "سلام", "node_id": "in1", "port": "text_in"},
                {"type": "audio", "upload_id": audio_id, "node_id": "in1", "port": "audio_in"},
            ],
        },
    )
    assert r.status_code == 200, r.text
    rec = _wait_run(client, r.json()["run_id"])
    assert rec["status"] == "done", rec
    assert len(rec["job_ids"]) == 1
    assert rec["steps"][1]["status"] == "done"
    art = client.get(f"/api/artifacts/{rec['artifacts'][0]}").json()
    assert art["text"] == "سلام"
    assert art["meta"]["text_in_calls"] == 1
    assert art["meta"]["audio_frames"] >= 1
    assert art["meta"]["audio_samples"] > 0


def test_input_fanout_to_two_outputs_creates_one_artifact(client):
    r = client.post(
        "/api/pipelines",
        json={
            "name": "fanout direct output",
            "nodes": [
                _endpoint_node(
                    "in1",
                    "input",
                    "ورودی",
                    [{"id": "text", "label": "متن", "type": "text"}],
                ),
                _endpoint_node(
                    "out1",
                    "output",
                    "خروجی اول",
                    [{"id": "p1", "label": "متن", "type": "text"}],
                ),
                _endpoint_node(
                    "out2",
                    "output",
                    "خروجی دوم",
                    [{"id": "p2", "label": "متن", "type": "text"}],
                ),
            ],
            "edges": [
                _ep_edge("e1", "in1", "text", "out1", "p1"),
                _ep_edge("e2", "in1", "text", "out2", "p2"),
            ],
        },
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    r = client.post(
        f"/api/pipelines/{pid}/run",
        json={
            "model_dir": "/tmp",
            "inputs": [{"type": "text", "text": "مشترک", "node_id": "in1", "port": "text"}],
        },
    )
    assert r.status_code == 200, r.text
    rec = _wait_run(client, r.json()["run_id"])
    assert rec["status"] == "done", rec
    assert len(rec["outputs"]) == 2
    ids = {o["artifact_id"] for o in rec["outputs"]}
    assert len(ids) == 1
    assert len(rec["artifacts"]) == 1
    art = client.get(f"/api/artifacts/{next(iter(ids))}").json()
    assert art["text"] == "مشترک"
    assert client.get("/api/artifacts").json()["total"] == 1


def test_output_node_pass_through_and_terminal(client):
    r = client.post(
        "/api/pipelines",
        json={
            "name": "pass through",
            "nodes": [
                _endpoint_node(
                    "in1",
                    "input",
                    "ورودی",
                    [{"id": "text", "label": "متن", "type": "text"}],
                ),
                _endpoint_node(
                    "out1",
                    "output",
                    "نمایش و عبور",
                    [{"id": "p1", "label": "میانی", "type": "text"}],
                ),
                _node("n1", engine_id="echo"),
                _endpoint_node(
                    "out2",
                    "output",
                    "پایان",
                    [{"id": "p2", "label": "نهایی", "type": "text"}],
                ),
            ],
            "edges": [
                _ep_edge("e1", "in1", "text", "out1", "p1"),
                _ep_edge("e2", "out1", "p1", "n1", "text"),
                _ep_edge("e3", "n1", "out", "out2", "p2"),
            ],
        },
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    r = client.post(
        f"/api/pipelines/{pid}/run",
        json={
            "model_dir": "/tmp",
            "inputs": [{"type": "text", "text": "سلام", "node_id": "in1", "port": "text"}],
        },
    )
    assert r.status_code == 200, r.text
    rec = _wait_run(client, r.json()["run_id"])
    assert rec["status"] == "done", rec
    assert len(rec["job_ids"]) == 1
    outputs = {o["node_id"]: o for o in rec["outputs"]}
    assert set(outputs) == {"out1", "out2"}
    a_mid = client.get(f"/api/artifacts/{outputs['out1']['artifact_id']}").json()
    a_end = client.get(f"/api/artifacts/{outputs['out2']['artifact_id']}").json()
    assert a_mid["text"] == "سلام" and a_end["text"] == "سلام"
    assert a_mid["id"] != a_end["id"]
    assert a_end["parent_id"] == a_mid["id"]
    assert len(rec["artifacts"]) == 2
    assert rec["steps"][0]["node_id"] == "in1"
    assert rec["steps"][1]["node_id"] == "out1"
    assert rec["steps"][2]["node_id"] == "n1"
    assert rec["steps"][3]["node_id"] == "out2"
    assert all(s["status"] == "done" for s in rec["steps"])


def test_endpoint_edge_validation_rejects_bad_connections(client):
    base_in = _endpoint_node(
        "in1", "input", "ورودی", [{"id": "text", "label": "متن", "type": "text"}]
    )
    base_out = _endpoint_node(
        "out1", "output", "خروجی", [{"id": "text", "label": "متن", "type": "text"}]
    )
    echo = _node("n1", engine_id="echo")
    bad_bodies = [
        # direction: input nodes have no incoming ports
        {
            "name": "into input",
            "nodes": [base_in, base_out],
            "edges": [_ep_edge("e1", "out1", "text", "in1", "text")],
        },
        # unknown source port on input node
        {
            "name": "bad source port",
            "nodes": [base_in, base_out],
            "edges": [_ep_edge("e1", "in1", "nope", "out1", "text")],
        },
        # unknown target port on output node
        {
            "name": "bad target port",
            "nodes": [base_in, base_out],
            "edges": [_ep_edge("e1", "in1", "text", "out1", "nope")],
        },
        # incompatible endpoint types (no PDF->image conversion for output nodes)
        {
            "name": "type mismatch",
            "nodes": [
                _endpoint_node(
                    "in1", "input", "ورودی", [{"id": "img", "label": "تصویر", "type": "image"}]
                ),
                _endpoint_node(
                    "out1", "output", "خروجی", [{"id": "pdf", "label": "PDF", "type": "pdf"}]
                ),
            ],
            "edges": [_ep_edge("e1", "in1", "img", "out1", "pdf")],
        },
        # single source per output port
        {
            "name": "duplicate target",
            "nodes": [
                base_in,
                _endpoint_node(
                    "in2", "input", "ورودی دو", [{"id": "text", "label": "متن", "type": "text"}]
                ),
                base_out,
            ],
            "edges": [
                _ep_edge("e1", "in1", "text", "out1", "text"),
                _ep_edge("e2", "in2", "text", "out1", "text"),
            ],
        },
        # engine source port must be out
        {
            "name": "engine source port",
            "nodes": [echo, base_out],
            "edges": [_ep_edge("e1", "n1", "weird", "out1", "text")],
        },
        # cycle through a pass-through output node
        {
            "name": "pass-through cycle",
            "nodes": [echo, base_out],
            "edges": [
                _ep_edge("e1", "n1", "out", "out1", "text"),
                _ep_edge("e2", "out1", "text", "n1", "text"),
            ],
        },
    ]
    for body in bad_bodies:
        r = client.post("/api/pipelines", json=body)
        assert r.status_code == 400 and r.json()["code"] == "invalid_request", (
            body["name"],
            r.text,
        )


def test_endpoint_preflight_errors_mention_node_and_port(client):
    # input node with no connection
    r = client.post(
        "/api/pipelines",
        json={
            "name": "unconnected input",
            "nodes": [
                _endpoint_node(
                    "in1", "input", "ورودی تنها", [{"id": "p1", "label": "متن من", "type": "text"}]
                )
            ],
            "edges": [],
        },
    )
    pid = r.json()["id"]
    r = client.post(f"/api/pipelines/{pid}/run", json={"model_dir": "/tmp", "inputs": []})
    assert r.status_code == 400, r.text
    msg = r.json()["message"]
    assert "ورودی تنها" in msg and "متن من" in msg

    # output node with no incoming connection
    r = client.post(
        "/api/pipelines",
        json={
            "name": "unconnected output",
            "nodes": [
                _endpoint_node(
                    "out1", "output", "خروجی تنها", [{"id": "p1", "label": "صوت نه", "type": "text"}]
                )
            ],
            "edges": [],
        },
    )
    pid = r.json()["id"]
    r = client.post(f"/api/pipelines/{pid}/run", json={"model_dir": "/tmp", "inputs": []})
    assert r.status_code == 400, r.text
    msg = r.json()["message"]
    assert "خروجی تنها" in msg and "صوت نه" in msg

    # pass-through output port without an incoming source
    r = client.post(
        "/api/pipelines",
        json={
            "name": "pass-through without source",
            "nodes": [
                _endpoint_node(
                    "out1", "output", "خروجی عبوری", [{"id": "p1", "label": "پورت بی‌منبع", "type": "text"}]
                ),
                _node("n1", engine_id="echo"),
            ],
            "edges": [_ep_edge("e1", "out1", "p1", "n1", "text")],
        },
    )
    pid = r.json()["id"]
    r = client.post(f"/api/pipelines/{pid}/run", json={"model_dir": "/tmp", "inputs": []})
    assert r.status_code == 400, r.text
    msg = r.json()["message"]
    assert "خروجی عبوری" in msg and "پورت بی‌منبع" in msg


def test_input_node_missing_and_incompatible_input(client):
    r = client.post(
        "/api/pipelines",
        json={
            "name": "missing input",
            "nodes": [
                _endpoint_node(
                    "in1", "input", "ورودی لازم", [{"id": "p1", "label": "متن لازم", "type": "text"}]
                ),
                _endpoint_node(
                    "out1", "output", "خروجی", [{"id": "p2", "label": "نتیجه", "type": "text"}]
                ),
            ],
            "edges": [_ep_edge("e1", "in1", "p1", "out1", "p2")],
        },
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    r = client.post(f"/api/pipelines/{pid}/run", json={"model_dir": "/tmp", "inputs": []})
    assert r.status_code == 200, r.text
    rec = _wait_run(client, r.json()["run_id"])
    assert rec["status"] == "error", rec
    assert rec["error_node_id"] == "in1" and rec["error_code"] == "invalid_input"
    assert "ورودی لازم" in rec["error_message"] and "متن لازم" in rec["error_message"]
    assert [s["status"] for s in rec["steps"]] == ["error", "skipped"]

    audio_id = _upload_audio(client, "wrong.wav")
    r = client.post(
        f"/api/pipelines/{pid}/run",
        json={
            "model_dir": "/tmp",
            "inputs": [
                {"type": "audio", "upload_id": audio_id, "node_id": "in1", "port": "p1"}
            ],
        },
    )
    rec2 = _wait_run(client, r.json()["run_id"])
    assert rec2["status"] == "error"
    assert rec2["error_node_id"] == "in1"
    assert "متن لازم" in rec2["error_message"]


def test_output_node_type_error_keeps_intermediate_artifact(client):
    r = client.post(
        "/api/pipelines",
        json={
            "name": "output wrong type",
            "nodes": [
                _node("n1", engine_id="echo"),
                _endpoint_node(
                    "out1", "output", "خروجی صوتی", [{"id": "p1", "label": "صدا", "type": "audio"}]
                ),
            ],
            "edges": [_ep_edge("e1", "n1", "out", "out1", "p1")],
        },
    )
    assert r.status_code == 200, r.text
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
    assert rec["status"] == "error", rec
    assert rec["error_node_id"] == "out1" and rec["error_code"] == "invalid_input"
    assert [s["status"] for s in rec["steps"]] == ["done", "error"]
    assert len(rec["artifacts"]) == 1
    assert rec["outputs"] == []
    assert client.get(f"/api/artifacts/{rec['artifacts'][0]}").json()["text"] == "سلام"


def test_unexpected_node_exception_finalizes_all_steps(client, monkeypatch):
    r = client.post(
        "/api/pipelines",
        json={
            "name": "runtime error in input node",
            "nodes": [
                _endpoint_node(
                    "in1", "input", "ورودی", [{"id": "p1", "label": "متن", "type": "text"}]
                ),
                _endpoint_node(
                    "out1", "output", "خروجی", [{"id": "p2", "label": "نتیجه", "type": "text"}]
                ),
            ],
            "edges": [_ep_edge("e1", "in1", "p1", "out1", "p2")],
        },
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]

    import avakit.application.pipeline_runner as runner

    def boom(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(runner, "_execute_input_node", boom)
    r = client.post(
        f"/api/pipelines/{pid}/run",
        json={"model_dir": "/tmp", "inputs": [{"type": "text", "text": "سلام"}]},
    )
    assert r.status_code == 200, r.text
    rec = _wait_run(client, r.json()["run_id"])
    assert rec["status"] == "error" and rec["error_code"] == "internal"
    assert rec["error_node_id"] == "in1"
    assert [s["status"] for s in rec["steps"]] == ["error", "skipped"]


def test_cancel_with_input_and_output_nodes(client):
    r = client.post(
        "/api/pipelines",
        json={
            "name": "slow endpoints",
            "nodes": [
                _endpoint_node(
                    "in1", "input", "ورودی", [{"id": "p1", "label": "صدا", "type": "audio"}]
                ),
                _node("n1", engine_id="echo", params={"delay_ms": 800}),
                _endpoint_node(
                    "out1", "output", "خروجی", [{"id": "p2", "label": "متن", "type": "text"}]
                ),
            ],
            "edges": [
                _ep_edge("e1", "in1", "p1", "n1", "audio"),
                _ep_edge("e2", "n1", "out", "out1", "p2"),
            ],
        },
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    audio_id = _upload_audio(client, "slow.wav")
    r = client.post(
        f"/api/pipelines/{pid}/run",
        json={
            "model_dir": "/tmp",
            "inputs": [
                {"type": "audio", "upload_id": audio_id, "node_id": "in1", "port": "p1"}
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
    statuses = {s["node_id"]: s["status"] for s in rec["steps"]}
    assert statuses["in1"] == "done"
    assert statuses["n1"] == "cancelled"
    assert statuses["out1"] == "cancelled"
