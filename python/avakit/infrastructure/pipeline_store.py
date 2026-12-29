"""PipelineStore: saved linear pipelines in SQLite (table `pipelines`).

A pipeline is a named ordered list of steps. Each step:
  {"engine_id": "dpdfnet", "model_id": null, "params": {}, "kind": "denoise"}
The three PLAN presets are seeded on first run (flag table `settings` key `_pipelines_seeded`):
- mic -> denoise -> stt   (kind "denoise" then "stt"; input is audio)
- ocr -> tts              (kind "ocr" then "tts"; input is image/pdf)
- stt -> tts              (kind "stt" then "tts"; input is audio)
Engine ids are resolved at run time: a step may pin an engine id, or leave it empty and the
runner picks the first installed engine of the required `kind`.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any

from ..domain.errors import DomainError, ErrorCode

VALID_KINDS = ("stt", "tts", "denoise", "ocr", "summarize", "translate")
PIPELINE_ID_RE = re.compile(r"^[a-f0-9]{32}$")
NAME_MAX = 120


def new_pipeline_id() -> str:
    return uuid.uuid4().hex


def normalize_steps(steps: Any) -> list[dict[str, Any]]:
    if not isinstance(steps, list) or not steps:
        raise DomainError(ErrorCode.INVALID_REQUEST, "pipeline needs at least one step")
    if len(steps) > 10:
        raise DomainError(ErrorCode.INVALID_REQUEST, "a pipeline can have at most 10 steps")
    out: list[dict[str, Any]] = []
    for i, st in enumerate(steps):
        if not isinstance(st, dict):
            raise DomainError(ErrorCode.INVALID_REQUEST, f"step {i + 1} must be an object")
        kind = st.get("kind")
        if kind not in VALID_KINDS:
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                f"step {i + 1}: kind must be one of {VALID_KINDS}, got {kind!r}",
            )
        engine_id = st.get("engine_id") or None
        if engine_id is not None and (not isinstance(engine_id, str) or not re.fullmatch(r"[a-z0-9-]+", engine_id)):
            raise DomainError(ErrorCode.INVALID_REQUEST, f"step {i + 1}: invalid engine_id")
        model_id = st.get("model_id") or None
        if model_id is not None and not isinstance(model_id, str):
            raise DomainError(ErrorCode.INVALID_REQUEST, f"step {i + 1}: invalid model_id")
        params = st.get("params") or {}
        if not isinstance(params, dict):
            raise DomainError(ErrorCode.INVALID_REQUEST, f"step {i + 1}: params must be an object")
        out.append({"kind": kind, "engine_id": engine_id, "model_id": model_id, "params": params})
    return out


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


class PipelineStore:
    def __init__(self, db: Any, settings: Any | None = None):
        self.db = db
        self.settings = settings
        self.ensure_presets()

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
                self._insert(d["name"], d["steps"], preset=d["preset"])
        if self.settings is not None:
            self.settings.set("pipelines_seeded", True)

    @staticmethod
    def _row(r: Any) -> dict[str, Any]:
        return {
            "id": r["id"],
            "name": r["name"],
            "preset": bool(r["preset"]),
            "steps": json.loads(r["steps_json"]),
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    def _insert(self, name: str, steps: list[dict[str, Any]], preset: int = 0) -> dict[str, Any]:
        pid = new_pipeline_id()
        now = int(time.time())
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "INSERT INTO pipelines(id, name, preset, steps_json, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?)",
                (pid, name, preset, json.dumps(steps, ensure_ascii=False), now, now),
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

    def create(self, name: str, steps: list[dict[str, Any]], preset: bool = False) -> dict[str, Any]:
        if not isinstance(name, str) or not name.strip() or len(name) > NAME_MAX:
            raise DomainError(ErrorCode.INVALID_REQUEST, f"pipeline name must be 1..{NAME_MAX} chars")
        return self._insert(name.strip(), normalize_steps(steps), preset=1 if preset else 0)

    def update(self, pipeline_id: str, name: str | None, steps: list[dict[str, Any]] | None) -> dict[str, Any]:
        cur = self.get(pipeline_id)
        new_name = cur["name"]
        if name is not None:
            if not isinstance(name, str) or not name.strip() or len(name) > NAME_MAX:
                raise DomainError(ErrorCode.INVALID_REQUEST, f"pipeline name must be 1..{NAME_MAX} chars")
            new_name = name.strip()
        new_steps = normalize_steps(steps) if steps is not None else cur["steps"]
        now = int(time.time())
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "UPDATE pipelines SET name=?, steps_json=?, updated_at=? WHERE id=?",
                (new_name, json.dumps(new_steps, ensure_ascii=False), now, pipeline_id),
            )
        return self.get(pipeline_id)

    def delete(self, pipeline_id: str) -> None:
        self.get(pipeline_id)
        with self.db.lock, self.db.conn:
            self.db.conn.execute("DELETE FROM pipelines WHERE id = ?", (pipeline_id,))
