"""Settings endpoints (PLAN card 17): read/update runtime settings stored in SQLite."""
from __future__ import annotations

import os
import re
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from ...domain.errors import DomainError, ErrorCode
from ..state import AppState

router = APIRouter(prefix="/api", tags=["settings"])


class SettingsUpdate(BaseModel):
    values: dict[str, Any]


def _snapshot(state: AppState) -> dict[str, Any]:
    vals = state.settings_store.public_values()
    return {
        "values": vals,
        "schema": state.settings_store.public_schema(),
        "data_dir": str(state.settings.data_dir),
        "engines_dir": str(state.engines.engines_dir),
        "models_dir": str(state.models.models_dir),
        "artifacts_dir": str(state.artifacts.artifacts_dir),
        "logs_dir": str(state.supervisor.log_dir),
        "uploads_dir": str(state.uploads_dir),
        "tmp_dir": str(state.tmp_dir),
        "db_path": str(state.db.path),
        "host": state.settings.host,
        "port": state.settings.port,
        "running_engines": state.supervisor.running_engines(),
    }


@router.get("/settings")
async def get_settings(request: Request):
    state: AppState = request.app.state.avakit
    return _snapshot(state)


@router.put("/settings")
async def update_settings(req: SettingsUpdate, request: Request):
    state: AppState = request.app.state.avakit
    if not req.values:
        return _snapshot(state)
    updated = state.settings_store.set_many(req.values)
    if "max_concurrent_jobs" in updated:
        state.limiter.set_limit(int(updated["max_concurrent_jobs"]))
    return {**_snapshot(state), "updated": sorted(updated)}


@router.post("/settings/reset")
async def reset_settings(request: Request):
    state: AppState = request.app.state.avakit
    vals = state.settings_store.reset()
    if "max_concurrent_jobs" in vals:
        state.limiter.set_limit(int(vals["max_concurrent_jobs"]))
    return _snapshot(state)


@router.get("/system/status")
async def system_status(request: Request):
    state: AppState = request.app.state.avakit
    return {
        "running_engines": state.supervisor.running_engines(),
        "jobs_active": state.limiter.active,
        "jobs_limit": state.limiter.limit,
        "jobs_total": len(state.jobs),
        "artifacts_total": state.artifacts.count(),
        "pipelines_total": len(state.pipelines.list()),
        "data_dir": str(state.settings.data_dir),
        "pid": os.getpid(),
    }


LOG_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")


@router.get("/logs")
async def list_logs(request: Request):
    state: AppState = request.app.state.avakit
    log_dir = state.supervisor.log_dir
    files = []
    if log_dir.is_dir():
        for p in sorted(log_dir.iterdir()):
            if p.is_file():
                st = p.stat()
                files.append({"name": p.name, "size": st.st_size, "modified_at": int(st.st_mtime)})
    return {"dir": str(log_dir), "files": files}


@router.get("/logs/{name}")
async def read_log(name: str, request: Request, tail: int = 200):
    state: AppState = request.app.state.avakit
    if not LOG_NAME_RE.match(name) or name.startswith("."):
        
        raise DomainError(ErrorCode.INVALID_REQUEST, "invalid log name")
    path = (state.supervisor.log_dir / name).resolve()
    if state.supervisor.log_dir.resolve() not in path.parents or not path.is_file():
        
        raise DomainError(ErrorCode.NOT_FOUND, f"log `{name}` not found")
    tail = max(1, min(int(tail), 5000))
    # Only read the tail of the file so a large engine log cannot exhaust memory.
    max_bytes = 4 * 1024 * 1024
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        start = max(0, size - max_bytes)
        f.seek(start)
        data = f.read()
    lines = data.decode("utf-8", errors="replace").splitlines()
    if start > 0 and lines:
        lines = lines[1:]  # the first line is likely cut mid-line
    return {"name": name, "tail": tail, "lines": lines[-tail:], "total_lines": len(lines)}
