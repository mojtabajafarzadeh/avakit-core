"""Pure pipeline graph model: structure validation, cycle detection and topological order.

The graph is stored as:
  nodes: [{id, kind, engine_id, model_id, params, position: {x, y}}]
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


def normalize_node(raw: Any, index: int) -> dict[str, Any]:
    label = f"node {index + 1}"
    if not isinstance(raw, dict):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label} must be an object")
    nid = raw.get("id")
    if not isinstance(nid, str) or not NODE_ID_RE.fullmatch(nid):
        raise DomainError(ErrorCode.INVALID_REQUEST, f"{label}: invalid node id {nid!r}")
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
    """Linear/topological compatibility view of a graph for the `steps` API field."""
    order = topological_order(nodes, edges)
    by_id = {n["id"]: n for n in nodes}
    out: list[dict[str, Any]] = []
    for nid in order:
        node = by_id[nid]
        out.append(
            {
                "kind": node["kind"],
                "engine_id": node["engine_id"],
                "model_id": node["model_id"],
                "params": node["params"],
            }
        )
    return out
