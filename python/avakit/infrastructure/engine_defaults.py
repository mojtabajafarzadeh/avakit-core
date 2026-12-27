"""EngineDefaultsStore: per-engine default parameter values persisted in SQLite.

Saved values override the manifest defaults and are overridden by a job's own params, so
pipeline steps without params (and section-page runs with untouched fields) use the saved
values — initial prompt, API key, model settings, etc.
"""
from __future__ import annotations

import json
import time
from typing import Any

from ..domain.engine import EngineDescriptor, validate_param_value
from ..domain.errors import InvalidRequestError


class EngineDefaultsStore:
    def __init__(self, db: Any):
        self.db = db

    def get(self, engine_id: str) -> dict[str, Any]:
        with self.db.lock:
            row = self.db.conn.execute(
                "SELECT params_json FROM engine_defaults WHERE engine_id=?", (engine_id,)
            ).fetchone()
        if row is None:
            return {}
        try:
            data = json.loads(row["params_json"] or "{}")
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def public_values(self, descriptor: EngineDescriptor) -> dict[str, Any]:
        """Saved values restricted to parameters still declared by the engine manifest."""
        saved = self.get(descriptor.id)
        return {k: v for k, v in saved.items() if k in descriptor.manifest.params}

    def set(self, descriptor: EngineDescriptor, values: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(values, dict):
            raise InvalidRequestError("defaults `values` must be an object")
        schemas = descriptor.manifest.params
        clean: dict[str, Any] = {}
        for key, value in values.items():
            schema = schemas.get(key)
            if not isinstance(schema, dict):
                raise InvalidRequestError(
                    f"engine `{descriptor.id}` has no parameter `{key}`"
                )
            clean[key] = validate_param_value(key, schema, value)
        now = int(time.time())
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "INSERT INTO engine_defaults(engine_id, params_json, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(engine_id) DO UPDATE SET "
                "params_json=excluded.params_json, updated_at=excluded.updated_at",
                (descriptor.id, json.dumps(clean, ensure_ascii=False), now),
            )
        return clean

    def delete(self, engine_id: str) -> None:
        with self.db.lock, self.db.conn:
            self.db.conn.execute("DELETE FROM engine_defaults WHERE engine_id=?", (engine_id,))
