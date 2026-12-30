"""Pure pipeline graph model: structure validation, cycle detection and topological order.

The graph is stored as:
  nodes: engine nodes [{id, kind, engine_id, model_id, params, position: {x, y}}]
         or endpoint nodes (kind `input`/`output`) with `label` and `ports`
  edges: [{id, source, target, source_port, target_port}]
This module has no dependency on engine manifests or infrastructure; port/type compatibility
with installed engines is checked by the pipeline runner at execution time.
"""
from __future__ import annotations

import math
import re
from typing import Any

from .engine import ENGINE_ID_RE, VALID_KINDS
from .errors import DomainError, ErrorCode

NODE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
EDGE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PORT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
NAME_MAX = 120
MAX_NODES = 10
DEFAULT_X = 80.0
DEFAULT_Y = 140.0
NODE_STEP_X = 320.0
ENDPOINT_KINDS = ("input", "output")
GRAPH_NODE_KINDS = (*VALID_KINDS, *ENDPOINT_KINDS)
ARTIFACT_TYPES = ("audio", "text", "image", "pdf")


def default_position(index: int, offset: int = 0) -> dict[str, float]:
    return {
        "x": DEFAULT_X + index * NODE_STEP_X,
        "y": DEFAULT_Y + offset * 150.0,
    }


def _normalize_step_common(
    raw: Any, label: str, position: dict[str, float] | None = None
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label} must be an object")
    kind = raw.get("kind")
    if kind not in VALID_KINDS:
        raise DomainError(
            ErrorCode.INVALID_REQUEST,
            f"{label}: kind must be one of {VALID_KINDS}, got {kind!r}",
        )
    engine_id = raw.get("engine_id") or None
    if engine_id is not None and (
        not isinstance(engine_id, str) or not ENGINE_ID_RE.fullmatch(engine_id)
    ):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label}: invalid engine_id")
    model_id = raw.get("model_id") or None
    if model_id is not None and not isinstance(model_id, str):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label}: invalid model_id")
    params = raw.get("params") or {}
    if not isinstance(params, dict):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label}: params must be an object")
    out: dict[str, Any] = {
        "kind": kind,
        "engine_id": engine_id,
        "model_id": model_id,
        "params": params,
    }
    if position is not None:
        out["position"] = position
    return out


def normalize_step(raw: Any, index: int) -> dict[str, Any]:
    return _normalize_step_common(raw, f"step {index + 1}")


def normalize_steps(steps: Any) -> list[dict[str, Any]]:
    if not isinstance(steps, list) or not steps:
        raise DomainError(ErrorCode.INVALID_REQUEST, "pipeline needs at least one step")
    if len(steps) > MAX_NODES:
        raise DomainError(
            ErrorCode.INVALID_REQUEST, f"a pipeline can have at most {MAX_NODES} steps"
        )
    return [normalize_step(st, i) for i, st in enumerate(steps)]


def _normalize_position(raw: Any, index: int, label: str) -> dict[str, float]:
    if raw is None:
        return default_position(index)
    if not isinstance(raw, dict):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label}: position must be an object")
    x, y = raw.get("x"), raw.get("y")
    if (
        isinstance(x, bool)
        or isinstance(y, bool)
        or not isinstance(x, (int, float))
        or not isinstance(y, (int, float))
        or not math.isfinite(float(x))
        or not math.isfinite(float(y))
    ):
        raise DomainError(
            ErrorCode.INVALID_REQUEST, f"{label}: position x/y must be finite numbers"
        )
    return {"x": float(x), "y": float(y)}


def _normalize_label(raw: Any, default: str, label: str) -> str:
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label}: label must be a string")
    text = raw.strip()
    if not text:
        return default
    if len(text) > NAME_MAX:
        raise DomainError(
            ErrorCode.INVALID_REQUEST, f"{label}: label must be at most {NAME_MAX} chars"
        )
    return text


def _normalize_port(raw: Any, node_label: str, index: int, used_ids: set[str]) -> dict[str, Any]:
    label = f"{node_label} port {index + 1}"
    if not isinstance(raw, dict):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label} must be an object")
    pid = raw.get("id")
    if pid is None or pid == "":
        pid = f"p{index + 1}"
        n = 2
        while pid in used_ids:
            pid = f"p{index + 1}-{n}"
            n += 1
    elif not isinstance(pid, str) or not PORT_ID_RE.fullmatch(pid):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label}: invalid port id {pid!r}")
    if pid in used_ids:
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label}: duplicate port id `{pid}`")
    used_ids.add(pid)
    ptype = raw.get("type")
    if ptype not in ARTIFACT_TYPES:
        raise DomainError(
            ErrorCode.INVALID_REQUEST,
            f"{label}: type must be one of {ARTIFACT_TYPES}, got {ptype!r}",
        )
    port_label = raw.get("label")
    if port_label is None:
        port_label = pid
    elif not isinstance(port_label, str):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label}: port label must be a string")
    else:
        port_label = port_label.strip() or pid
        if len(port_label) > NAME_MAX:
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                f"{label}: port label must be at most {NAME_MAX} chars",
            )
    return {"id": pid, "label": port_label, "type": ptype}


def _normalize_endpoint_node(
    raw: dict[str, Any], nid: str, kind: str, index: int
) -> dict[str, Any]:
    label = f"node `{nid}`"
    default_label = "ورودی" if kind == "input" else "خروجی"
    node_label = _normalize_label(raw.get("label"), default_label, label)
    raw_ports = raw.get("ports")
    if raw_ports is None:
        raw_ports = []
    if not isinstance(raw_ports, list):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label}: ports must be a list")
    used_ids: set[str] = set()
    ports = [_normalize_port(p, label, i, used_ids) for i, p in enumerate(raw_ports)]
    return {
        "id": nid,
        "kind": kind,
        "engine_id": None,
        "model_id": None,
        "params": {},
        "label": node_label,
        "ports": ports,
        "position": _normalize_position(raw.get("position"), index, label),
    }


def normalize_node(raw: Any, index: int) -> dict[str, Any]:
    label = f"node {index + 1}"
    if not isinstance(raw, dict):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label} must be an object")
    nid = raw.get("id")
    if not isinstance(nid, str) or not NODE_ID_RE.fullmatch(nid):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label}: invalid node id {nid!r}")
    kind = raw.get("kind")
    if kind in ENDPOINT_KINDS:
        return _normalize_endpoint_node(raw, nid, kind, index)
    if kind not in VALID_KINDS:
        raise DomainError(
            ErrorCode.INVALID_REQUEST,
            f"node `{nid}`: kind must be one of {GRAPH_NODE_KINDS}, got {kind!r}",
        )
    data = _normalize_step_common(raw, f"node `{nid}`")
    return {
        "id": nid,
        **data,
        "position": _normalize_position(raw.get("position"), index, f"node `{nid}`"),
    }


def normalize_edge(
    raw: Any,
    index: int,
    node_ids: set[str],
    used_ids: set[str],
    used_targets: set[tuple[str, str]],
) -> dict[str, Any]:
    label = f"edge {index + 1}"
    if not isinstance(raw, dict):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label} must be an object")
    edge_id = raw.get("id")
    if edge_id is None or edge_id == "":
        base = f"e{index + 1}"
        edge_id = base
        n = 2
        while edge_id in used_ids:
            edge_id = f"{base}-{n}"
            n += 1
    elif not isinstance(edge_id, str) or not EDGE_ID_RE.fullmatch(edge_id):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label}: invalid edge id {edge_id!r}")
    if edge_id in used_ids:
        raise DomainError(ErrorCode.INVALID_REQUEST, f"duplicate edge id `{edge_id}`")
    source = raw.get("source")
    target = raw.get("target")
    if not isinstance(source, str) or source not in node_ids:
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label}: unknown source node {source!r}")
    if not isinstance(target, str) or target not in node_ids:
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label}: unknown target node {target!r}")
    if source == target:
        raise DomainError(
            ErrorCode.INVALID_REQUEST, f"{label}: source and target must be different"
        )
    source_port = raw.get("source_port") or "out"
    target_port = raw.get("target_port") or "in"
    if not isinstance(source_port, str) or not PORT_ID_RE.fullmatch(source_port):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label}: invalid source_port")
    if not isinstance(target_port, str) or not PORT_ID_RE.fullmatch(target_port):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label}: invalid target_port")
    target_key = (target, target_port)
    if target_key in used_targets:
        raise DomainError(
            ErrorCode.INVALID_REQUEST,
            f"input port `{target}:{target_port}` already has an incoming connection",
        )
    used_ids.add(edge_id)
    used_targets.add(target_key)
    return {
        "id": edge_id,
        "source": source,
        "target": target,
        "source_port": source_port,
        "target_port": target_port,
    }


def _endpoint_label(node: dict[str, Any]) -> str:
    return f"{node.get('label') or node['id']} ({node['id']})"


def validate_edge_endpoints(
    nodes_by_id: dict[str, dict[str, Any]], edge: dict[str, Any]
) -> None:
    """Validate edge direction, endpoint port ids and known port-type compatibility.

    Engine port ids/types come from manifests and are checked by the runner; endpoint nodes
    (input/output) declare their ports in the graph itself, so those checks happen here.
    """
    label = f"edge `{edge['id']}`"
    source = nodes_by_id[edge["source"]]
    target = nodes_by_id[edge["target"]]
    source_type: str | None = None
    if source["kind"] in ENDPOINT_KINDS:
        port_map = {p["id"]: p for p in source.get("ports") or []}
        port = port_map.get(edge["source_port"])
        if port is None:
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                f"{label}: {source['kind']} node `{_endpoint_label(source)}` has no output port `{edge['source_port']}`",
            )
        source_type = port["type"]
    elif edge["source_port"] != "out":
        raise DomainError(
            ErrorCode.INVALID_REQUEST,
            f"{label}: node `{source['id']}` has no output port `{edge['source_port']}`",
        )

    target_type: str | None = None
    if target["kind"] == "input":
        raise DomainError(
            ErrorCode.INVALID_REQUEST,
            f"{label}: input node `{_endpoint_label(target)}` has no input port `{edge['target_port']}`",
        )
    if target["kind"] == "output":
        port_map = {p["id"]: p for p in target.get("ports") or []}
        port = port_map.get(edge["target_port"])
        if port is None:
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                f"{label}: output node `{_endpoint_label(target)}` has no input port `{edge['target_port']}`",
            )
        target_type = port["type"]

    if source_type is not None and target_type is not None and source_type != target_type:
        # Only an engine node converts PDF pages to images; endpoint nodes pass types as-is.
        raise DomainError(
            ErrorCode.INVALID_REQUEST,
            f"{label}: incompatible port types `{source_type}` -> `{target_type}`",
        )


def topological_order(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> list[str]:
    """Return node ids in a deterministic topological order; reject cycles."""
    node_order: list[str] = []
    seen_nodes: set[str] = set()
    for node in nodes:
        nid = node["id"]
        if nid in seen_nodes:
            raise DomainError(ErrorCode.INVALID_REQUEST, f"duplicate node id `{nid}`")
        seen_nodes.add(nid)
        node_order.append(nid)
    indegree = {nid: 0 for nid in node_order}
    outgoing: dict[str, list[str]] = {nid: [] for nid in node_order}
    for edge in edges:
        source = edge["source"]
        target = edge["target"]
        if source not in indegree or target not in indegree:
            raise DomainError(ErrorCode.INVALID_REQUEST, "edge refers to an unknown node")
        outgoing[source].append(target)
        indegree[target] += 1
    order: list[str] = []
    used: set[str] = set()
    while len(order) < len(node_order):
        chosen = next(
            (nid for nid in node_order if nid not in used and indegree[nid] == 0), None
        )
        if chosen is None:
            raise DomainError(ErrorCode.INVALID_REQUEST, "pipeline graph contains a cycle")
        used.add(chosen)
        order.append(chosen)
        for target in outgoing[chosen]:
            indegree[target] -= 1
    return order


def normalize_graph(
    nodes: Any, edges: Any = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not isinstance(nodes, list) or not nodes:
        raise DomainError(ErrorCode.INVALID_REQUEST, "pipeline needs at least one node")
    if len(nodes) > MAX_NODES:
        raise DomainError(
            ErrorCode.INVALID_REQUEST, f"a pipeline can have at most {MAX_NODES} nodes"
        )
    parsed_nodes = [normalize_node(n, i) for i, n in enumerate(nodes)]
    node_ids: set[str] = set()
    for node in parsed_nodes:
        if node["id"] in node_ids:
            raise DomainError(ErrorCode.INVALID_REQUEST, f"duplicate node id `{node['id']}`")
        node_ids.add(node["id"])
    raw_edges = [] if edges is None else edges
    if not isinstance(raw_edges, list):
        raise DomainError(ErrorCode.INVALID_REQUEST, "edges must be a list")
    parsed_edges: list[dict[str, Any]] = []
    used_edge_ids: set[str] = set()
    used_targets: set[tuple[str, str]] = set()
    for i, raw_edge in enumerate(raw_edges):
        parsed_edges.append(
            normalize_edge(raw_edge, i, node_ids, used_edge_ids, used_targets)
        )
    nodes_by_id = {node["id"]: node for node in parsed_nodes}
    for edge in parsed_edges:
        validate_edge_endpoints(nodes_by_id, edge)
    topological_order(parsed_nodes, parsed_edges)
    return parsed_nodes, parsed_edges


def steps_to_graph(steps: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    normalized = normalize_steps(steps)
    nodes: list[dict[str, Any]] = []
    for i, step in enumerate(normalized):
        nodes.append(
            {
                "id": f"n{i + 1}",
                "kind": step["kind"],
                "engine_id": step["engine_id"],
                "model_id": step["model_id"],
                "params": step["params"],
                "position": default_position(i),
            }
        )
    edges: list[dict[str, Any]] = []
    for i in range(1, len(nodes)):
        edges.append(
            {
                "id": f"e{i}",
                "source": nodes[i - 1]["id"],
                "target": nodes[i]["id"],
                "source_port": "out",
                "target_port": "in",
            }
        )
    return nodes, edges


def steps_view(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Linear/topological compatibility view of engine nodes for the `steps` API field."""
    order = topological_order(nodes, edges)
    by_id = {n["id"]: n for n in nodes}
    out: list[dict[str, Any]] = []
    for nid in order:
        node = by_id[nid]
        if node["kind"] not in VALID_KINDS:
            continue
        out.append(
            {
                "kind": node["kind"],
                "engine_id": node["engine_id"],
                "model_id": node["model_id"],
                "params": node["params"],
            }
        )
    return out
