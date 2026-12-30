"""SQLite database for the host (stdlib `sqlite3`): schema and migration.

Schema follows PLAN §3.3 and docs/architecture.md §۸. Extra columns beyond the PLAN table
(`job_id`, `size_bytes`, `mime`, `valid`) are additive and keep the same semantics.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SCHEMA_VERSION = 8  # latest entry in _MIGRATIONS

_MIGRATIONS: dict[int, list[str]] = {
    1: [
        """
        CREATE TABLE IF NOT EXISTS artifacts(
          id TEXT PRIMARY KEY,
          kind TEXT NOT NULL CHECK(kind IN('audio','text','image','pdf')),
          path TEXT,
          text TEXT,
          meta_json TEXT NOT NULL,
          parent_id TEXT REFERENCES artifacts(id),
          engine_id TEXT,
          created_at INTEGER NOT NULL,
          job_id TEXT,
          size_bytes INTEGER,
          mime TEXT,
          valid INTEGER NOT NULL DEFAULT 1
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_artifacts_created_at ON artifacts(created_at)",
        "CREATE INDEX IF NOT EXISTS idx_artifacts_parent_id ON artifacts(parent_id)",
    ],
    2: [
        """
        CREATE TABLE IF NOT EXISTS model_state(
          engine_id TEXT NOT NULL,
          model_id TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'idle',
          total_bytes INTEGER,
          downloaded_bytes INTEGER,
          error TEXT,
          updated_at INTEGER,
          PRIMARY KEY (engine_id, model_id)
        )
        """,
    ],
    3: [
        """
        CREATE TABLE IF NOT EXISTS settings(
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL,
          updated_at INTEGER NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS pipelines(
          id TEXT PRIMARY KEY,
          name TEXT NOT NULL,
          preset INTEGER NOT NULL DEFAULT 0,
          steps_json TEXT NOT NULL,
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL
        )
        """,
    ],
    4: [
        """
        CREATE TABLE IF NOT EXISTS installed_models(
          engine_id TEXT NOT NULL,
          model_id TEXT NOT NULL,
          name TEXT,
          source TEXT NOT NULL,
          source_url TEXT,
          revision TEXT,
          license TEXT,
          commercial_use INTEGER,
          files_json TEXT NOT NULL,
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL,
          PRIMARY KEY (engine_id, model_id)
        )
        """,
    ],
    5: [
        """
        CREATE TABLE IF NOT EXISTS engine_defaults(
          engine_id TEXT PRIMARY KEY,
          params_json TEXT NOT NULL,
          updated_at INTEGER NOT NULL
        )
        """,
    ],
    6: [
        # API-defined model configuration (manifest `api_model.params` values, e.g. base_url /
        # model_name / api_key) stored on the custom model row.
        "ALTER TABLE installed_models ADD COLUMN config_json TEXT",
    ],
    7: [
        # Download state for manifest model add-ons (for example language packs stored in the
        # base model directory).
        """
        CREATE TABLE IF NOT EXISTS model_addon_state(
          engine_id TEXT NOT NULL,
          model_id TEXT NOT NULL,
          addon_id TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'idle',
          total_bytes INTEGER,
          downloaded_bytes INTEGER,
          error TEXT,
          updated_at INTEGER,
          PRIMARY KEY (engine_id, model_id, addon_id)
        )
        """,
    ],
    8: [
        # Pipeline graph model (nodes/edges) while steps_json remains as the linear API view.
        "ALTER TABLE pipelines ADD COLUMN graph_json TEXT",
    ],
}


class Database:
    """Thread-safe wrapper around one SQLite connection (check_same_thread=False + lock)."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self.migrate()

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    def migrate(self) -> int:
        cur = self._conn.execute("PRAGMA user_version")
        version = int(cur.fetchone()[0])
        for target in sorted(_MIGRATIONS):
            if target <= version:
                continue
            with self._conn:
                for stmt in _MIGRATIONS[target]:
                    self._conn.execute(stmt)
                self._conn.execute(f"PRAGMA user_version = {target}")
            version = target
        return version

    def schema_version(self) -> int:
        return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass
