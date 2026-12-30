"""PipelineRunner: run a saved pipeline graph in topological order.

Each node runs as a normal avakit job on the engine matching the node's `kind` (either the
pinned `engine_id` or the first installed engine of that kind). Inputs arrive through edges
(an output artifact can fan out to several consumers) or through targeted run inputs for
unconnected required ports. A failure stops the run, keeps artifacts produced by earlier
nodes and marks remaining nodes as skipped; cancellation cancels the current job and marks
remaining nodes as cancelled.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any

from ..domain.errors import DomainError, ErrorCode
from ..domain.job import JobStatus
from ..domain.pipeline import normalize_graph, steps_to_graph, topological_order

log = logging.getLogger("avakit.pipelines")

_ARTIFACT_KINDS = ("audio", "text", "image", "pdf")
_AUDIO_EXTS = (".wav", ".mp3", ".ogg", ".opus", ".flac", ".m4a", ".aac", ".webm")
_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".tiff", ".tif")


def new_run_id() -> str:
    return uuid.uuid4().hex


def _first_installed_engine(state: Any, kind: str) -> Any:
    """Pick the first engine of `kind` (sorted by id) whose default model is installed.

    Falls back to the first engine of that kind that declares models (so the job reports
    `model_not_found` clearly), then to any engine of that kind when none declares models.
    """
    candidates = [d for d in state.engines.list() if d.manifest.kind == kind]
    if not candidates:
        raise DomainError(
            ErrorCode.ENGINE_NOT_FOUND, f"no engine of kind `{kind}` is installed"
        )
    for d in candidates:
        if d.manifest.models:
            mid = d.manifest.default_model_id()
            if state.models.model_dir_if_installed(d, mid) is not None:
                return d
    with_models = [d for d in candidates if d.manifest.models]
    if with_models:
        return with_models[0]
    return candidates[0]


def resolve_step_engine(state: Any, step: dict[str, Any]) -> Any:
    if step.get("engine_id"):
        d = state.engines.get(step["engine_id"])
        if d.manifest.kind != step["kind"]:
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                f"engine `{d.id}` has kind `{d.manifest.kind}`, but the node needs `{step['kind']}`",
            )
        return d
    return _first_installed_engine(state, step["kind"])


def input_ports(descriptor: Any) -> list[dict[str, Any]]:
    """Input ports of an explicit engine node, in manifest `accepts` order.

    Port ids use the accepts `type` (or an explicit accepts `id`) when unique; duplicate types
    get a numeric suffix so manifests with repeated types keep stable distinct ports.
    """
    raw_accepts = [
        raw
        for raw in descriptor.manifest.accepts
        if isinstance(raw, dict)
        and isinstance(raw.get("type"), str)
        and bool(raw.get("type"))
    ]
    counts: dict[str, int] = {}
    for raw in raw_accepts:
        ptype = str(raw["type"])
        counts[ptype] = counts.get(ptype, 0) + 1
    ports: list[dict[str, Any]] = []
    used: set[str] = set()
    for idx, raw in enumerate(raw_accepts):
        ptype = str(raw["type"])
        custom_id = raw.get("id")
        if isinstance(custom_id, str) and custom_id:
            pid = custom_id
        elif counts[ptype] == 1:
            pid = ptype
        else:
            pid = f"{ptype}:{idx}"
        if pid in used:
            pid = f"{pid}:{idx}"
        used.add(pid)
        ports.append(
            {
                "id": pid,
                "type": ptype,
                "optional": raw.get("optional") is True,
                "rate": raw.get("rate"),
                "channels": raw.get("channels"),
            }
        )
    return ports


def _resolve_target_port_alias(port_id: str, ports: list[dict[str, Any]]) -> str | None:
    """Resolve exact port ids, type names and the legacy `in:<index>` alias."""
    if any(p["id"] == port_id for p in ports):
        return port_id
    if port_id.startswith("in:"):
        try:
            idx = int(port_id.split(":", 1)[1])
        except ValueError:
            return None
        if 0 <= idx < len(ports):
            return ports[idx]["id"]
    return None


def output_kind(descriptor: Any) -> str:
    for entry in descriptor.manifest.produces:
        base = str(entry).split("+", 1)[0].strip().lower()
        if base in _ARTIFACT_KINDS:
            return base
    return "text"


def port_accepts(port_type: str, artifact_kind: str) -> bool:
    """True when an artifact kind can flow into a port type (host converts PDF -> images)."""
    return artifact_kind == port_type or (
        artifact_kind == "pdf" and port_type == "image"
    )


def _clean_input(item: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in item.items()
        if key not in ("node_id", "port") and value is not None
    }


def prepare_pipeline_inputs(
    pipeline: dict[str, Any], inputs: list[dict[str, Any]]
) -> dict[str, Any]:
    """Split run inputs into targeted ports, node-loose inputs and unassigned root inputs."""
    node_ids = {n["id"] for n in pipeline.get("nodes") or []}
    by_port: dict[tuple[str, str], dict[str, Any]] = {}
    by_node: dict[str, list[dict[str, Any]]] = {}
    untargeted: list[dict[str, Any]] = []
    for raw in inputs:
        if not isinstance(raw, dict):
            raise DomainError(ErrorCode.INVALID_REQUEST, "pipeline input must be an object")
        clean = _clean_input(raw)
        node_id = raw.get("node_id")
        port = raw.get("port")
        if node_id is not None and node_id != "":
            if not isinstance(node_id, str) or node_id not in node_ids:
                raise DomainError(
                    ErrorCode.INVALID_REQUEST, f"pipeline has no node `{node_id}`"
                )
            if port is not None and port != "":
                if not isinstance(port, str):
                    raise DomainError(ErrorCode.INVALID_REQUEST, "input port must be a string")
                key = (node_id, port)
                if key in by_port:
                    raise DomainError(
                        ErrorCode.INVALID_REQUEST,
                        f"duplicate input for node `{node_id}` port `{port}`",
                    )
                by_port[key] = clean
            else:
                by_node.setdefault(node_id, []).append(clean)
        else:
            if port:
                raise DomainError(
                    ErrorCode.INVALID_REQUEST, "input `port` requires `node_id`"
                )
            untargeted.append(clean)
    return {"by_port": by_port, "by_node": by_node, "untargeted": untargeted}


def validate_targeted_inputs(
    state: Any, pipeline: dict[str, Any], prepared: dict[str, Any]
) -> None:
    nodes = {n["id"]: n for n in pipeline.get("nodes") or []}
    for node_id, port in prepared["by_port"]:
        node = nodes.get(node_id)
        if node is None:
            raise DomainError(ErrorCode.INVALID_REQUEST, f"pipeline has no node `{node_id}`")
        if node.get("engine_id") is None:
            if port != "in":
                raise DomainError(
                    ErrorCode.INVALID_REQUEST,
                    f"automatic node `{node_id}` has no input port `{port}`",
                )
            continue
        try:
            descriptor = state.engines.get(node["engine_id"])
        except DomainError:
            continue
        if port != "in":
            resolved = _resolve_target_port_alias(port, input_ports(descriptor))
            if resolved is None:
                raise DomainError(
                    ErrorCode.INVALID_REQUEST,
                    f"node `{node_id}` has no input port `{port}`",
                )


def _input_kind_hint(state: Any, item: dict[str, Any]) -> str | None:
    if item.get("artifact_id"):
        try:
            return state.artifacts.get(str(item["artifact_id"])).kind.value
        except DomainError:
            return None
    if item.get("upload_id"):
        try:
            up = state.uploads.get(str(item["upload_id"]))
            name = str(getattr(up, "name", "") or "")
        except DomainError:
            name = ""
        lowered = name.lower()
        if lowered.endswith(".pdf"):
            return "pdf"
        if lowered.endswith(_IMAGE_EXTS):
            return "image"
        if lowered.endswith(_AUDIO_EXTS):
            return "audio"
        return None
    t = item.get("type")
    if t in ("text", "audio"):
        return str(t)
    if t == "file":
        mime = str(item.get("mime") or "").lower()
        path = str(item.get("path") or "").lower()
        if "pdf" in mime or path.endswith(".pdf"):
            return "pdf"
        if mime.startswith("image/") or path.endswith(_IMAGE_EXTS):
            return "image"
        if mime.startswith("audio/") or path.endswith(_AUDIO_EXTS):
            return "audio"
    return None


def _engine_accepts_hint(descriptor: Any, hint: str) -> bool:
    for accept in descriptor.manifest.accepts:
        if isinstance(accept, dict):
            ptype = accept.get("type")
            if isinstance(ptype, str) and port_accepts(ptype, hint):
                return True
    return False


def _take_compatible(
    state: Any, items: list[dict[str, Any]], port_type: str | None
) -> dict[str, Any] | None:
    for idx, item in enumerate(items):
        hint = _input_kind_hint(state, item)
        if port_type is None or hint is None or port_accepts(port_type, hint):
            return items.pop(idx)
    return None


def _artifact_kind(state: Any, artifact_id: str) -> str:
    return state.artifacts.get(artifact_id).kind.value


def _build_node_job_inputs(
    state: Any,
    node: dict[str, Any],
    descriptor: Any,
    *,
    incoming: list[dict[str, Any]],
    produced_artifact: dict[str, str],
    produced_kinds: dict[str, str],
    is_root: bool,
    by_port: dict[tuple[str, str], dict[str, Any]],
    by_node: dict[str, list[dict[str, Any]]],
    unassigned: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    node_id = node["id"]
    for edge in incoming:
        if edge.get("source_port") not in (None, "out"):
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                f"node `{edge['source']}` has no output port `{edge['source_port']}`",
            )
    if node.get("engine_id") is None:
        # Automatic nodes keep one generic `in`/`out` port; compatibility with the resolved
        # engine manifest is checked at run time.
        if incoming:
            edge = incoming[0]
            if edge["target_port"] != "in":
                raise DomainError(
                    ErrorCode.INVALID_INPUT,
                    f"node `{node_id}` has no input port `{edge['target_port']}`",
                )
            if len(incoming) > 1:
                raise DomainError(
                    ErrorCode.INVALID_INPUT, f"automatic node `{node_id}` has one input port"
                )
            art_id = produced_artifact.get(edge["source"])
            if not art_id:
                raise DomainError(
                    ErrorCode.INVALID_INPUT,
                    f"source node `{edge['source']}` produced no output artifact",
                )
            item = {"artifact_id": art_id}
            by_port.pop((node_id, "in"), None)
        else:
            item = by_port.pop((node_id, "in"), None)
            if item is None and by_node.get(node_id):
                item = by_node[node_id].pop(0)
            if item is None and is_root and unassigned:
                item = unassigned.pop(0)
            if item is None:
                raise DomainError(
                    ErrorCode.INVALID_INPUT,
                    f"node `{node_id}` input port `in` is required and has no input",
                )
        if any(nid == node_id for nid, _port in by_port):
            raise DomainError(
                ErrorCode.INVALID_INPUT, f"node `{node_id}` has no such input port"
            )
        hint = _input_kind_hint(state, item)
        if hint is not None and not _engine_accepts_hint(descriptor, hint):
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                f"node `{node_id}` engine `{descriptor.id}` does not accept `{hint}` input",
            )
        return [item]

    ports = input_ports(descriptor)
    ports_by_id = {p["id"]: p for p in ports}
    port_index = {p["id"]: i for i, p in enumerate(ports)}
    if (node_id, "in") in by_port:
        by_node.setdefault(node_id, []).append(by_port.pop((node_id, "in")))
    # Normalize aliases (for example `in:0` or a type name) in targeted inputs.
    for (nid, pid) in list(by_port):
        if nid != node_id:
            continue
        resolved = _resolve_target_port_alias(pid, ports)
        if resolved is None:
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                f"node `{node_id}` has no input port `{pid}`",
            )
        if resolved != pid:
            item = by_port.pop((nid, pid))
            if (node_id, resolved) in by_port:
                raise DomainError(
                    ErrorCode.INVALID_INPUT,
                    f"duplicate input for node `{node_id}` port `{resolved}`",
                )
            by_port[(node_id, resolved)] = item
    port_edge: dict[str, dict[str, Any]] = {}
    wildcard_edges: list[dict[str, Any]] = []
    for edge in incoming:
        tp = edge["target_port"]
        resolved = _resolve_target_port_alias(tp, ports)
        if resolved is not None:
            port_edge[resolved] = edge
        elif tp == "in":
            wildcard_edges.append(edge)
        else:
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                f"node `{node_id}` has no input port `{tp}`",
            )
    for edge in wildcard_edges:
        source_id = edge["source"]
        art_id = produced_artifact.get(source_id)
        if not art_id:
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                f"source node `{source_id}` produced no output artifact",
            )
        kind = produced_kinds.get(source_id) or _artifact_kind(state, art_id)
        target_pid = next(
            (
                p["id"]
                for p in ports
                if p["id"] not in port_edge and port_accepts(p["type"], kind)
            ),
            None,
        )
        if target_pid is None:
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                f"no compatible input port on node `{node_id}` for `{kind}` from node `{source_id}`",
            )
        port_edge[target_pid] = edge

    ordered: dict[int, dict[str, Any]] = {}
    for pid, edge in port_edge.items():
        source_id = edge["source"]
        art_id = produced_artifact.get(source_id)
        if not art_id:
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                f"source node `{source_id}` produced no output artifact",
            )
        kind = produced_kinds.get(source_id) or _artifact_kind(state, art_id)
        port = ports_by_id[pid]
        if not port_accepts(port["type"], kind):
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                f"incompatible input for node `{node_id}` port `{pid}`: "
                f"`{kind}` is not accepted by `{port['type']}`",
            )
        ordered[port_index[pid]] = {"artifact_id": art_id}
        by_port.pop((node_id, pid), None)

    # Targeted inputs for exact ports (whether required or optional).
    for port in ports:
        pid = port["id"]
        if port_index[pid] in ordered:
            continue
        item = by_port.pop((node_id, pid), None)
        if item is None:
            continue
        hint = _input_kind_hint(state, item)
        if hint is not None and not port_accepts(port["type"], hint):
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                f"input for node `{node_id}` port `{pid}` is not compatible: "
                f"got `{hint}`, expected `{port['type']}`",
            )
        ordered[port_index[pid]] = item

    # Required ports without a wire are filled from targeted node inputs, then untargeted
    # root inputs (in manifest accepts order). Manifest `accepts` entries with several
    # non-optional types describe alternative accepted inputs (for example echo accepts audio
    # and text); requiring one non-optional port keeps legacy linear requests working while a
    # node with no non-optional input still fails clearly.
    missing_required: list[dict[str, Any]] = []
    for port in ports:
        if port["optional"] or port_index[port["id"]] in ordered:
            continue
        item = None
        if by_node.get(node_id):
            item = _take_compatible(state, by_node[node_id], port["type"])
        if item is None and is_root and unassigned:
            item = _take_compatible(state, unassigned, port["type"])
        if item is None:
            missing_required.append(port)
            continue
        ordered[port_index[port["id"]]] = item
    non_optional_filled = any(
        not port["optional"] and port_index[port["id"]] in ordered
        for port in ports
    )
    if missing_required and not non_optional_filled:
        port = missing_required[0]
        raise DomainError(
            ErrorCode.INVALID_INPUT,
            f"node `{node_id}` input port `{port['id']}` (`{port['type']}`) "
            "is required and has no input",
        )

    # Optional ports without a wire are ignored unless the user supplied an input for them.
    for port in ports:
        if not port["optional"] or port_index[port["id"]] in ordered:
            continue
        item = None
        if by_node.get(node_id):
            item = _take_compatible(state, by_node[node_id], port["type"])
        if item is None and is_root and unassigned:
            item = _take_compatible(state, unassigned, port["type"])
        if item is not None:
            ordered[port_index[port["id"]]] = item

    return [ordered[i] for i in sorted(ordered)]


async def run_pipeline(
    state: Any,
    pipeline: dict[str, Any],
    prepared: dict[str, Any],
    model_dir: str | None = None,
) -> None:
    """Execute a pipeline graph; updates the run record in `state.pipeline_runs`."""
    run_id = pipeline["_run_id"]
    rec = state.pipeline_runs[run_id]
    publish = state.events.publish
    nodes = pipeline.get("nodes") or []
    edges = pipeline.get("edges") or []
    nodes_by_id = {n["id"]: n for n in nodes}
    order = topological_order(nodes, edges)
    step_by_node = {s["node_id"]: s for s in rec["steps"]}
    index_by_node = {s["node_id"]: s["index"] for s in rec["steps"]}
    incoming_by_node: dict[str, list[dict[str, Any]]] = {}
    for edge in edges:
        incoming_by_node.setdefault(edge["target"], []).append(edge)
    produced_artifact: dict[str, str] = {}
    produced_kinds: dict[str, str] = {}
    by_port = dict(prepared["by_port"])
    by_node = {nid: list(items) for nid, items in prepared["by_node"].items()}
    unassigned = list(prepared["untargeted"])
    rec["status"] = "running"
    rec["started_at"] = time.time()

    def emit_step(step_rec: dict[str, Any]) -> None:
        publish(
            {
                "event": "pipeline://step",
                "run_id": run_id,
                "pipeline_id": rec.get("pipeline_id"),
                "node_id": step_rec.get("node_id"),
                "step": step_rec,
            }
        )

    def mark_remaining(start_index: int, status: str) -> None:
        for step in rec["steps"][start_index:]:
            if step["status"] == "pending":
                step["status"] = status
                emit_step(step)

    def fail_node(
        idx: int, node: dict[str, Any], step_rec: dict[str, Any], code: str, message: str
    ) -> None:
        step_rec["status"] = "error"
        step_rec["error_code"] = code
        step_rec["error_message"] = message
        emit_step(step_rec)
        mark_remaining(idx + 1, "skipped")
        rec["status"] = "error"
        rec["error_step"] = idx
        rec["error_node_id"] = node["id"]
        rec["error_code"] = code
        rec["error_message"] = message

    try:
        if rec.get("cancel"):
            mark_remaining(0, "cancelled")
            rec["status"] = "cancelled"
            return
        for idx, node_id in enumerate(order):
            node = nodes_by_id[node_id]
            step_rec = step_by_node[node_id]
            if rec.get("cancel"):
                for step in rec["steps"][idx:]:
                    if step["status"] == "pending":
                        step["status"] = "cancelled"
                        emit_step(step)
                rec["status"] = "cancelled"
                break
            try:
                descriptor = resolve_step_engine(state, node)
            except DomainError as e:
                fail_node(idx, node, step_rec, e.code, e.message)
                break
            step_rec["engine_id"] = descriptor.id
            incoming = incoming_by_node.get(node_id, [])
            try:
                job_inputs = _build_node_job_inputs(
                    state,
                    node,
                    descriptor,
                    incoming=incoming,
                    produced_artifact=produced_artifact,
                    produced_kinds=produced_kinds,
                    is_root=len(incoming) == 0,
                    by_port=by_port,
                    by_node=by_node,
                    unassigned=unassigned,
                )
            except DomainError as e:
                fail_node(idx, node, step_rec, e.code, e.message)
                break
            if rec.get("cancel"):
                for step in rec["steps"][idx:]:
                    if step["status"] == "pending":
                        step["status"] = "cancelled"
                        emit_step(step)
                rec["status"] = "cancelled"
                break
            params = dict(node.get("params") or {})
            artifact_inputs = [
                str(i["artifact_id"]) for i in job_inputs if i.get("artifact_id")
            ]
            parent_id = artifact_inputs[0] if artifact_inputs else None
            from .job_runner import start_job

            try:
                job = start_job(
                    state,
                    descriptor.id,
                    node.get("model_id"),
                    model_dir,
                    params,
                    job_inputs,
                    parent_id=parent_id,
                )
            except DomainError as e:
                fail_node(idx, node, step_rec, e.code, e.message)
                break
            step_rec["job_id"] = job.id
            step_rec["status"] = "running"
            step_rec["model_id"] = job.model_id
            rec["current_job_id"] = job.id
            emit_step(step_rec)
            task = state.job_tasks.get(job.id)
            if task is not None:
                try:
                    await task
                except asyncio.CancelledError:
                    raise
            rec["job_ids"].append(job.id)
            step_rec["status"] = job.status.value
            step_rec["artifact_id"] = job.artifact_id
            step_rec["error_code"] = job.error_code
            step_rec["error_message"] = job.error_message
            step_rec["text"] = job.result.get("text") if job.result else None
            if job.status == JobStatus.DONE:
                if not job.artifact_id:
                    code = job.error_code or ErrorCode.INTERNAL.value
                    msg = job.error_message or "node produced no artifact"
                    step_rec["status"] = "error"
                    step_rec["error_code"] = code
                    step_rec["error_message"] = msg
                    emit_step(step_rec)
                    mark_remaining(idx + 1, "skipped")
                    rec["status"] = "error"
                    rec["error_step"] = idx
                    rec["error_node_id"] = node_id
                    rec["error_code"] = code
                    rec["error_message"] = msg
                    break
                produced_artifact[node_id] = job.artifact_id
                try:
                    kind = _artifact_kind(state, job.artifact_id)
                except DomainError:
                    kind = output_kind(descriptor)
                produced_kinds[node_id] = kind
                rec["artifacts"].append(job.artifact_id)
                emit_step(step_rec)
                continue
            if job.status == JobStatus.CANCELLED:
                emit_step(step_rec)
                mark_remaining(idx + 1, "cancelled")
                rec["status"] = "cancelled"
                break
            code = job.error_code or ErrorCode.INTERNAL.value
            msg = job.error_message or "node failed"
            step_rec["status"] = "error"
            step_rec["error_code"] = code
            step_rec["error_message"] = msg
            emit_step(step_rec)
            mark_remaining(idx + 1, "skipped")
            rec["status"] = "error"
            rec["error_step"] = idx
            rec["error_node_id"] = node_id
            rec["error_code"] = code
            rec["error_message"] = msg
            break
        else:
            rec["status"] = "done"
    except DomainError as e:
        rec["status"] = "error"
        rec["error_code"] = e.code
        rec["error_message"] = e.message
    except Exception as e:  # noqa: BLE001
        log.exception("pipeline run %s crashed: %s", run_id, e)
        rec["status"] = "error"
        rec["error_code"] = ErrorCode.INTERNAL.value
        rec["error_message"] = "internal error"
    finally:
        rec["finished_at"] = time.time()
        rec["current_job_id"] = None
        publish({"event": "pipeline://terminal", "run": pipeline_run_to_dict(rec)})


def pipeline_run_to_dict(rec: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in rec.items() if not k.startswith("_")}


def start_pipeline_run(
    state: Any,
    pipeline: dict[str, Any],
    inputs: list[dict[str, Any]],
    model_dir: str | None = None,
) -> dict[str, Any]:
    """Create a run record and start it as a background task."""
    nodes = pipeline.get("nodes")
    edges = pipeline.get("edges")
    if not nodes:
        nodes, edges = steps_to_graph(pipeline.get("steps") or [])
    nodes, edges = normalize_graph(nodes, edges)
    pipeline = {**pipeline, "nodes": nodes, "edges": edges}
    order = topological_order(nodes, edges)
    nodes_by_id = {n["id"]: n for n in nodes}
    prepared = prepare_pipeline_inputs(pipeline, inputs)
    validate_targeted_inputs(state, pipeline, prepared)
    run_id = new_run_id()
    steps_out: list[dict[str, Any]] = []
    for idx, node_id in enumerate(order):
        node = nodes_by_id[node_id]
        steps_out.append(
            {
                "index": idx,
                "node_id": node_id,
                "kind": node["kind"],
                "engine_id": node.get("engine_id"),
                "model_id": node.get("model_id"),
                "job_id": None,
                "status": "pending",
                "artifact_id": None,
                "error_code": None,
                "error_message": None,
            }
        )
    rec: dict[str, Any] = {
        "run_id": run_id,
        "pipeline_id": pipeline["id"],
        "pipeline_name": pipeline["name"],
        "status": "queued",
        "steps": steps_out,
        "job_ids": [],
        "artifacts": [],
        "started_at": None,
        "finished_at": None,
        "cancel": False,
        "current_job_id": None,
        "error_step": None,
        "error_node_id": None,
        "error_code": None,
        "error_message": None,
    }
    state.pipeline_runs[run_id] = rec
    _prune_old_runs(state)
    state.events.publish(
        {"event": "pipeline://started", "run_id": run_id, "pipeline_id": pipeline["id"]}
    )
    pipeline_with_id = {**pipeline, "_run_id": run_id}
    task = asyncio.create_task(run_pipeline(state, pipeline_with_id, prepared, model_dir))
    state.pipeline_runs[run_id]["_task"] = task
    return rec


MAX_RETAINED_PIPELINE_RUNS = 50


def _prune_old_runs(state: Any) -> None:
    """Keep the in-memory pipeline run history bounded (oldest finished runs are dropped)."""
    excess = len(state.pipeline_runs) - MAX_RETAINED_PIPELINE_RUNS
    if excess <= 0:
        return
    finished = [
        r
        for r in state.pipeline_runs.values()
        if r.get("status") in ("done", "error", "cancelled")
    ]
    finished.sort(key=lambda r: r.get("finished_at") or r.get("started_at") or 0)
    for r in finished[:excess]:
        state.pipeline_runs.pop(r["run_id"], None)


def cancel_pipeline_run(state: Any, run_id: str) -> dict[str, Any]:
    rec = state.pipeline_runs.get(run_id)
    if rec is None:
        raise DomainError(ErrorCode.INVALID_REQUEST, f"pipeline run `{run_id}` not found")
    rec["cancel"] = True
    jid = rec.get("current_job_id")
    if jid and jid in state.jobs:
        ev = state.job_cancel.get(jid)
        if ev is not None:
            ev.set()
    return rec
