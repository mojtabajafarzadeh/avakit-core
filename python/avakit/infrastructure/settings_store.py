"""SettingsStore: small key/value settings persisted in SQLite (table `settings`).

Known keys (all optional, defaults come from `config.Settings`):
- `idle_unload_seconds` (int, 0 disables) — unload idle engines after this many seconds
  (PLAN card 17: default 300 s).
- `max_concurrent_jobs` (int, 1..8)
- `max_upload_bytes` (int)
- `max_audio_seconds` (int)
- `pdf_render_dpi` (int, 72..600)
- `max_pdf_pages` (int)
- `mic_*` keys are free-form browser microphone preferences stored for the UI
  (`mic_device_label`, `mic_language`). The capture sample rate is negotiated with the engine
  from its manifest, so there is no rate setting.

Only the allow-listed keys are accepted; values are JSON-encoded strings.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from ..domain.errors import DomainError, ErrorCode

KNOWN_KEYS: dict[str, dict[str, Any]] = {
    "idle_unload_seconds": {"type": "integer", "min": 0, "max": 86400},
    "max_concurrent_jobs": {"type": "integer", "min": 1, "max": 8},
    "max_upload_bytes": {"type": "integer", "min": 1024, "max": 4 * 1024 * 1024 * 1024},
    "max_audio_seconds": {"type": "integer", "min": 1, "max": 86400},
    "pdf_render_dpi": {"type": "integer", "min": 72, "max": 600},
    "max_pdf_pages": {"type": "integer", "min": 1, "max": 2000},
    "mic_device_label": {"type": "string"},
    "mic_language": {"type": "string"},
    "pipelines_seeded": {"type": "boolean"},
}


def defaults() -> dict[str, Any]:
    return {
        "idle_unload_seconds": 300,
        "max_concurrent_jobs": 2,
        "max_upload_bytes": 512 * 1024 * 1024,
        "max_audio_seconds": 1800,
        "pdf_render_dpi": 200,
        "max_pdf_pages": 200,
        "mic_device_label": "",
        "mic_language": "fa",
        "pipelines_seeded": False,
    }


def validate_setting(key: str, value: Any) -> Any:
    if key not in KNOWN_KEYS:
        raise DomainError(ErrorCode.INVALID_REQUEST, f"unknown setting `{key}`")
    spec = KNOWN_KEYS[key]
    t = spec["type"]
    if t == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            raise DomainError(ErrorCode.INVALID_REQUEST, f"setting `{key}` must be an integer")
        if "min" in spec and value < spec["min"]:
            raise DomainError(
                ErrorCode.INVALID_REQUEST, f"setting `{key}` must be >= {spec['min']}"
            )
        if "max" in spec and value > spec["max"]:
            raise DomainError(
                ErrorCode.INVALID_REQUEST, f"setting `{key}` must be <= {spec['max']}"
            )
        return value
    if t == "boolean":
        if not isinstance(value, bool):
            raise DomainError(ErrorCode.INVALID_REQUEST, f"setting `{key}` must be a boolean")
        return value
    if t == "string":
        if not isinstance(value, str) or len(value) > 500:
            raise DomainError(
                ErrorCode.INVALID_REQUEST, f"setting `{key}` must be a string (<= 500 chars)"
            )
        return value
    return value


class SettingsStore:
    def __init__(self, db: Any):
        self.db = db
        self._lock = threading.RLock()
        self._cache: dict[str, Any] = {}

    def load_all(self) -> dict[str, Any]:
        out = defaults()
        with self.db.lock:
            rows = self.db.conn.execute("SELECT key, value FROM settings").fetchall()
        for r in rows:
            if r["key"] in KNOWN_KEYS:
                try:
                    out[r["key"]] = json.loads(r["value"])
                except json.JSONDecodeError:
                    pass
        self._cache = out
        return dict(out)

    def get(self, key: str) -> Any:
        if key not in self._cache:
            self.load_all()
        return self._cache.get(key, defaults().get(key))

    def public_values(self) -> dict[str, Any]:
        """All settings values except internal flags (e.g. `pipelines_seeded`)."""
        vals = self.load_all()
        vals.pop("pipelines_seeded", None)
        return vals

    @staticmethod
    def public_schema() -> dict[str, dict[str, Any]]:
        """Schema of user-facing settings with defaults (used by GET /api/settings)."""
        d = defaults()
        out: dict[str, dict[str, Any]] = {}
        for key, spec in KNOWN_KEYS.items():
            if key == "pipelines_seeded":
                continue
            out[key] = {**spec, "default": d.get(key)}
        return out

    def set(self, key: str, value: Any) -> Any:
        value = validate_setting(key, value)
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "INSERT INTO settings(key, value, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, json.dumps(value, ensure_ascii=False), int(time.time())),
            )
        self._cache[key] = value
        return value

    def set_many(self, values: dict[str, Any]) -> dict[str, Any]:
        validated = {k: validate_setting(k, v) for k, v in values.items()}
        now = int(time.time())
        with self.db.lock, self.db.conn:
            for k, v in validated.items():
                self.db.conn.execute(
                    "INSERT INTO settings(key, value, updated_at) VALUES (?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (k, json.dumps(v, ensure_ascii=False), now),
                )
        self._cache.update(validated)
        return validated

    def reset(self) -> dict[str, Any]:
        with self.db.lock, self.db.conn:
            self.db.conn.execute("DELETE FROM settings")
        self._cache = defaults()
        return dict(self._cache)
