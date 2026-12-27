"""Job endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

from ...application.exports import EXPORT_FORMATS, export_result, wav_bytes_from_f32
from ...domain.errors import DomainError, InvalidRequestError
from ..schemas import JobInput, StartJobRequest
from ..state import AppState, cancel_job, public_job_dict, start_job

router = APIRouter(prefix="/api", tags=["jobs"])


def _resolve_inputs(inputs: list[JobInput]) -> list[dict]:
    out: list[dict] = []
    for item in inputs:
        if item.upload_id and not item.artifact_id:
            if item.type not in (None, "audio", "file"):
                raise InvalidRequestError(f"unknown input type `{item.type}` for upload")
            out.append(
                {
                    "type": item.type or "file",
                    "upload_id": item.upload_id,
                    "lang": item.lang,
                    "rate": item.rate,
                    "channels": item.channels,
                    "mime": item.mime,
                }
            )
            continue
        if item.artifact_id:
            if item.type is not None and item.type not in ("text", "audio", "file"):
                raise InvalidRequestError(f"unknown input type `{item.type}`")
            out.append(
                {
                    "type": item.type,
                    "artifact_id": item.artifact_id,
                    "lang": item.lang,
                    "rate": item.rate,
                    "channels": item.channels,
                }
            )
            continue
        if item.type is None:
            raise InvalidRequestError("input requires `type` (or `artifact_id`)")
        if item.type == "text":
            if item.text is None:
                raise InvalidRequestError("text input requires `text`")
            out.append({"type": "text", "text": item.text, "lang": item.lang})
        elif item.type == "audio":
            if not item.path:
                raise InvalidRequestError("audio input requires `path`")
            out.append(
                {
                    "type": "audio",
                    "path": item.path,
                    "rate": item.rate or 16000,
                    "channels": item.channels or 1,
                }
            )
        elif item.type == "file":
            if not item.path:
                raise InvalidRequestError("file input requires `path`")
            out.append({"type": "file", "path": item.path, "mime": item.mime})
        else:
            raise InvalidRequestError(f"unknown input type `{item.type}`")
    return out


@router.post("/jobs")
async def create_job(req: StartJobRequest, request: Request):
    state: AppState = request.app.state.avakit
    inputs = _resolve_inputs(req.inputs)
    job = start_job(
        state, req.engine_id, req.model_id, req.model_dir, req.params, inputs, parent_id=req.parent_id
    )
    return public_job_dict(state, job)


@router.get("/jobs/{job_id}")
async def get_job(job_id: str, request: Request):
    state: AppState = request.app.state.avakit
    job = state.jobs.get(job_id)
    if job is None:
        raise DomainError("job_not_found", f"job `{job_id}` not found")
    return public_job_dict(state, job)


@router.get("/jobs/{job_id}/export")
async def export_job(job_id: str, request: Request, format: str = Query(default="txt")):
    """Export a job result as txt, json or srt (PLAN card 11)."""
    state: AppState = request.app.state.avakit
    job = state.jobs.get(job_id)
    if job is None:
        raise DomainError("job_not_found", f"job `{job_id}` not found")
    if format.lower() not in EXPORT_FORMATS:
        raise InvalidRequestError(
            f"unknown export format `{format}` (use one of {list(EXPORT_FORMATS)})"
        )
    media, body = export_result(job.result, format)
    ext = format.lower()
    return Response(
        content=body.encode("utf-8"),
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="avakit-job-{job.id[:8]}.{ext}"'
        },
    )


@router.get("/jobs/{job_id}/audio.wav")
async def job_audio_wav(job_id: str, request: Request):
    """The job's audio output as WAV, even before/without an Artifact (e.g. big outputs)."""
    state: AppState = request.app.state.avakit
    job = state.jobs.get(job_id)
    if job is None:
        raise DomainError("job_not_found", f"job `{job_id}` not found")
    if not job.audio_out:
        raise DomainError("invalid_input", "job has no audio output")
    wav = wav_bytes_from_f32(job.audio_out, job.audio_rate or 16000)
    return Response(
        content=wav,
        media_type="audio/wav",
        headers={"Content-Disposition": f'attachment; filename="avakit-job-{job.id[:8]}.wav"'},
    )


@router.post("/jobs/{job_id}/cancel")
async def cancel(job_id: str, request: Request):
    state: AppState = request.app.state.avakit
    job = cancel_job(state, job_id)
    return public_job_dict(state, job)


@router.get("/jobs")
async def list_jobs(request: Request):
    state: AppState = request.app.state.avakit
    return {"jobs": [public_job_dict(state, j) for j in state.jobs.values()]}
