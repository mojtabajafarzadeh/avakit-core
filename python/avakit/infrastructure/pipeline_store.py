"""PipelineStore: saved pipeline graphs in SQLite (table `pipelines`).

New pipelines are stored as a DAG in `graph_json` (`nodes` + `edges`). Legacy rows that only
have `steps_json` are upgraded to a linear graph on startup, and the API keeps a topological
`steps` view for backward compatibility. The three PLAN presets are seeded on first run (flag
table `settings` key `_pipelines_seeded`):
- denoise -> stt   (audio input)
- ocr -> tts       (image/pdf input)
- stt -> tts       (audio input)
Engine ids are resolved at run time: a node may pin an engine id, or leave it empty and the
runner picks the first installed engine of the required `kind`.
"""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from typing import Any

from ..domain.errors import DomainError, ErrorCode
from ..domain.pipeline import (
    NAME_MAX,
    VALID_KINDS,
    normalize_graph,
    steps_to_graph,
    steps_view,
)

log = logging.getLogger("avakit.pipelines")

PIPELINE_ID_RE = re.compile(r"^[a-f0-9]{32}$")


def new_pipeline_id() -> str:
    return uuid.uuid4().hex


def preset_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "میکروفون → حذف نویز → گفتار به متن",
            "preset": 1,
            "steps": [{"kind": "denoise"}, {"kind": "stt"}],
        },
        {
            "name": "تصویر/PDF → تشخیص متن → گفتار",
            "preset": 1,
            "steps": [{"kind": "ocr"}, {"kind": "tts"}],
        },
        {
            "name": "گفتار به متن → تبدیل متن به گفتار",
            "preset": 1,
            "steps": [{"kind": "stt"}, {"kind": "tts"}],
        },
    ]


def _check_name(name: Any) -> str:
    if not isinstance(name, str) or not name.strip() or len(name) > NAME_MAX:
        raise DomainError(ErrorCode.INVALID_REQUEST, f"pipeline name must be 1..{NAME_MAX} chars")
    return name.strip()


class PipelineStore:
    def __init__(self, db: Any, settings: Any | None = None):
        self.db = db
        self.settings = settings
        self.ensure_presets()
        self._upgrade_legacy_rows()

    def ensure_presets(self) -> None:
        with self.db.lock:
            seeded = self.db.conn.execute(
                "SELECT value FROM settings WHERE key = ?", ("pipelines_seeded",)
            ).fetchone()
        if seeded is not None:
            return
        with self.db.lock:
            n = self.db.conn.execute("SELECT COUNT(*) FROM pipelines").fetchone()[0]
        if n == 0:
            for d in preset_definitions():
                self._insert(d["name"], *steps_to_graph(d["steps"]), preset=d["preset"])
        if self.settings is not None:
            self.settings.set("pipelines_seeded", True)

    def _upgrade_legacy_rows(self) -> None:
        with self.db.lock:
            rows = self.db.conn.execute(
                "SELECT id, steps_json FROM pipelines WHERE graph_json IS NULL"
            ).fetchall()
        for row in rows:
            try:
                steps = json.loads(row["steps_json"] or "[]")
                nodes, edges = steps_to_graph(steps)
            except (ValueError, DomainError) as e:
                log.warning("could not upgrade legacy pipeline %s: %s", row["id"], e)
                continue
            with self.db.lock, self.db.conn:
                self.db.conn.execute(
                    "UPDATE pipelines SET graph_json=?, steps_json=? WHERE id=?",
                    (
                        json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False),
                        json.dumps(steps_view(nodes, edges), ensure_ascii=False),
                        row["id"],
                    ),
                )

    @staticmethod
    def _row(r: Any) -> dict[str, Any]:
        raw_graph = r["graph_json"]
        if raw_graph:
            try:
                data = json.loads(raw_graph)
                nodes, edges = normalize_graph(data.get("nodes"), data.get("edges"))
            except (ValueError, AttributeError, DomainError):
                # A malformed graph falls back to the linear steps for this read.
                nodes, edges = steps_to_graph(json.loads(r["steps_json"] or "[]"))
        else:
            nodes, edges = steps_to_graph(json.loads(r["steps_json"] or "[]"))
        return {
            "id": r["id"],
            "name": r["name"],
            "preset": bool(r["preset"]),
            "steps": steps_view(nodes, edges),
            "nodes": nodes,
            "edges": edges,
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    def _insert(
        self,
        name: str,
        nodes: list[dict[str, Any]],
        edges: list[dict[str, Any]],
        preset: int = 0,
    ) -> dict[str, Any]:
        pid = new_pipeline_id()
        now = int(time.time())
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "INSERT INTO pipelines(id, name, preset, steps_json, graph_json, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (
                    pid,
                    name,
                    preset,
                    json.dumps(steps_view(nodes, edges), ensure_ascii=False),
                    json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        return self.get(pid)

    def list(self) -> list[dict[str, Any]]:
        with self.db.lock:
            rows = self.db.conn.execute(
                "SELECT * FROM pipelines ORDER BY preset DESC, created_at ASC, rowid ASC"
            ).fetchall()
        return [self._row(r) for r in rows]

    def get(self, pipeline_id: str) -> dict[str, Any]:
        if not isinstance(pipeline_id, str) or not PIPELINE_ID_RE.match(pipeline_id):
            raise DomainError(ErrorCode.INVALID_REQUEST, f"pipeline `{pipeline_id}` not found")
        with self.db.lock:
            row = self.db.conn.execute(
                "SELECT * FROM pipelines WHERE id = ?", (pipeline_id,)
            ).fetchone()
        if row is None:
            raise DomainError(ErrorCode.INVALID_REQUEST, f"pipeline `{pipeline_id}` not found")
        return self._row(row)

    def create(
        self,
        name: str,
        steps: Any | None = None,
        *,
        nodes: Any | None = None,
        edges: Any | None = None,
        preset: bool = False,
    ) -> dict[str, Any]:
        clean_name = _check_name(name)
        if nodes is not None:
            graph = normalize_graph(nodes, edges)
        elif steps is not None:
            graph = steps_to_graph(steps)
        else:
            raise DomainError(ErrorCode.INVALID_REQUEST, "pipeline needs nodes or steps")
        return self._insert(clean_name, graph[0], graph[1], preset=1 if preset else 0)

    def update(
        self,
        pipeline_id: str,
        name: str | None = None,
        steps: Any | None = None,
        *,
        nodes: Any | None = None,
        edges: Any | None = None,
    ) -> dict[str, Any]:
        cur = self.get(pipeline_id)
        new_name = cur["name"] if name is None else _check_name(name)
        if nodes is not None:
            new_nodes, new_edges = normalize_graph(nodes, edges)
        elif steps is not None:
            new_nodes, new_edges = steps_to_graph(steps)
        else:
            new_nodes, new_edges = normalize_graph(cur["nodes"], cur["edges"])
        now = int(time.time())
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "UPDATE pipelines SET name=?, steps_json=?, graph_json=?, updated_at=? WHERE id=?",
                (
                    new_name,
                    json.dumps(steps_view(new_nodes, new_edges), ensure_ascii=False),
                    json.dumps({"nodes": new_nodes, "edges": new_edges}, ensure_ascii=False),
                    now,
                    pipeline_id,
                ),
            )
        return self.get(pipeline_id)

    def delete(self, pipeline_id: str) -> None:
        self.get(pipeline_id)
        with self.db.lock, self.db.conn:
            self.db.conn.execute("DELETE FROM pipelines WHERE id = ?", (pipeline_id,))
