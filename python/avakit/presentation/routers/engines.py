"""Engine listing and status endpoints."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from ..schemas import EngineDefaultsUpdate
from ..state import AppState

router = APIRouter(prefix="/api", tags=["engines"])


def _engine_dict(state: AppState, d: Any) -> dict[str, Any]:
    """Manifest-driven engine descriptor with the merged model list (manifest + installed)."""
    out = d.to_dict()
    out["default_model"] = state.models.default_model_id(d)
    out["models"] = [
        {
            "id": m.id,
            "default": m.default,
            "license": m.license,
            "commercial_use": m.commercial_use,
            "custom": m.custom,
            "source": m.source,
            "files": [
                {
                    "name": f.name,
                    "url": f.url,
                    "sha256": f.sha256,
                    "size": f.size,
                    "git_sha1": f.git_sha1,
                    "uncompressed_size": f.uncompressed_size,
                }
                for f in m.files
            ],
            "addons": [
                {
                    "id": a.id,
                    "name": a.name,
                    "files": [
                        {
                            "name": f.name,
                            "url": f.url,
                            "sha256": f.sha256,
                            "size": f.size,
                            "git_sha1": f.git_sha1,
                            "uncompressed_size": f.uncompressed_size,
                        }
                        for f in a.files
                    ],
                }
                for a in m.addons
            ],
        }
        for m in state.models.models_for(d)
    ]
    return out


@router.get("/engines")
async def list_engines(request: Request):
    state: AppState = request.app.state.avakit
    engines = state.engines.list()
    return {
        "engines": [_engine_dict(state, d) for d in engines],
        "errors": state.engines.errors(),
    }


@router.get("/engines/{engine_id}")
async def get_engine(engine_id: str, request: Request):
    state: AppState = request.app.state.avakit
    d = state.engines.get(engine_id)
    ep = state.supervisor._processes.get(engine_id)
    running = ep is not None and ep.proc.returncode is None and not ep.closed
    return {
        **_engine_dict(state, d),
        "running": running,
        "loaded_model": ep.model_id if running else None,
    }


@router.get("/engines/{engine_id}/defaults")
async def get_engine_defaults(engine_id: str, request: Request):
    """Saved default parameter values of one engine (manifest defaults are not included)."""
    state: AppState = request.app.state.avakit
    d = state.engines.get(engine_id)
    return {"engine_id": d.id, "values": state.engine_defaults.public_values(d)}


@router.put("/engines/{engine_id}/defaults")
async def put_engine_defaults(
    engine_id: str, req: EngineDefaultsUpdate, request: Request
):
    """Replace the saved default parameter values of one engine (validated against manifest)."""
    state: AppState = request.app.state.avakit
    d = state.engines.get(engine_id)
    values = state.engine_defaults.set(d, req.values)
    return {"engine_id": d.id, "values": values}


@router.post("/engines/scan")
async def scan_engines(request: Request):
    state: AppState = request.app.state.avakit
    engines = state.engines.scan()
    return {
        "engines": [
            _engine_dict(state, d) for d in sorted(engines.values(), key=lambda x: x.id)
        ],
        "errors": state.engines.errors(),
    }
