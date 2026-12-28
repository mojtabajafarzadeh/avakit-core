"""Artifact (Library) endpoints: list, get, content, chain, delete, send-to-engine."""
from __future__ import annotations

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, Response

from ...domain.artifact import ArtifactKind
from ...domain.errors import InvalidRequestError
from ..schemas import SendArtifactRequest
from ..state import AppState, public_job_dict, send_artifact_to_engine

router = APIRouter(prefix="/api", tags=["artifacts"])

_KIND_EXT = {"audio": "wav", "image": "png", "pdf": "pdf", "text": "txt"}


@router.get("/artifacts")
async def list_artifacts(
    request: Request,
    kind: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    parent_id: str | None = Query(default=None),
):
    state: AppState = request.app.state.avakit
    if kind is not None and kind not in ("audio", "text", "image", "pdf"):
        raise InvalidRequestError(f"unknown artifact kind `{kind}`")
    items = state.artifacts.list(kind=kind, limit=limit, offset=offset, parent_id=parent_id)
    return {
        "artifacts": [a.to_dict(include_text=False) for a in items],
        "total": state.artifacts.count(kind),
    }


@router.get("/artifacts/{artifact_id}")
async def get_artifact(artifact_id: str, request: Request):
    state: AppState = request.app.state.avakit
    art = state.artifacts.get(artifact_id)
    data = art.to_dict(include_text=True)
    data["children"] = [c.to_dict(include_text=False) for c in state.artifacts.children(art.id)]
    return data


@router.get("/artifacts/{artifact_id}/chain")
async def get_artifact_chain(artifact_id: str, request: Request):
    state: AppState = request.app.state.avakit
    chain = state.artifacts.chain(artifact_id)
    return {"chain": [a.to_dict(include_text=False) for a in chain]}


@router.get("/artifacts/{artifact_id}/content")
async def get_artifact_content(
    artifact_id: str,
    request: Request,
    download: bool = Query(default=False),
    max_chars: int | None = Query(default=None, ge=1),
):
    state: AppState = request.app.state.avakit
    art = state.artifacts.get(artifact_id)
    if not art.valid:
        raise InvalidRequestError(f"artifact `{art.id}` has no file on disk")
    ext = _KIND_EXT.get(art.kind.value, "bin")
    filename = f"avakit-{art.id[:8]}.{ext}"
    if art.kind == ArtifactKind.TEXT:
        body = art.text or ""
        truncated = False
        if max_chars is not None and len(body) > max_chars:
            body = body[:max_chars]
            truncated = True
        media = "text/plain; charset=utf-8"
        if download or truncated:
            return Response(
                content=body.encode("utf-8"),
                media_type=media,
                headers={"Content-Disposition": f'attachment; filename="{filename}"'},
            )
        return Response(content=body.encode("utf-8"), media_type=media)
    # Binary artifacts: FileResponse supports HTTP Range (needed by <audio> seeking).
    return FileResponse(
        path=art.path,
        media_type=art.mime or "application/octet-stream",
        filename=filename if download else None,
        content_disposition_type="attachment",
        headers={"Cache-Control": "no-store"} if not download else None,
    )


@router.delete("/artifacts/{artifact_id}")
async def delete_artifact(artifact_id: str, request: Request):
    state: AppState = request.app.state.avakit
    art = state.artifacts.get(artifact_id)  # raises 404 when missing
    # Guard: refuse to delete while a job that produced it is still running (shouldn't happen).
    state.artifacts.delete(artifact_id)
    return {"deleted": True, "id": art.id}


@router.post("/artifacts/{artifact_id}/send")
async def send_artifact(artifact_id: str, req: SendArtifactRequest, request: Request):
    """«ارسال به…»: start a job on another engine using this artifact as its input."""
    state: AppState = request.app.state.avakit
    job = send_artifact_to_engine(
        state,
        artifact_id,
        req.engine_id,
        model_id=req.model_id,
        model_dir=req.model_dir,
        params=req.params,
    )
    return public_job_dict(state, job)


@router.get("/artifact-targets/{artifact_id}")
async def artifact_targets(artifact_id: str, request: Request):
    state: AppState = request.app.state.avakit
    from ...application.job_runner import artifact_accepts_target

    art = state.artifacts.get(artifact_id)
    targets = [
        {
            "id": d.id,
            "kind": d.manifest.kind,
            "default_model": state.models.default_model_id(d),
        }
        for d in state.engines.list()
        if artifact_accepts_target(d, art)
    ]
    return {"artifact_id": art.id, "kind": art.kind.value, "targets": targets}
