"""Model management endpoints (Card 8): status, resumable download, local import."""
from __future__ import annotations

import asyncio
import logging
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, Query, Request, UploadFile

from ...domain.engine import EngineDescriptor, ModelSpec
from ...domain.errors import DomainError, ErrorCode, InvalidModelError
from ..schemas import (
    HfPreviewRequest,
    ImportModelPackRequest,
    ImportModelRequest,
    InstallApiModelRequest,
    InstallLocalModelRequest,
    InstallZipModelRequest,
    StartDownloadRequest,
    StartHfInstallRequest,
    UpdateModelRequest,
)
from ..state import AppState

log = logging.getLogger("avakit.models_api")
router = APIRouter(prefix="/api", tags=["models"])

UPLOAD_CHUNK = 256 * 1024
# Model file/pack uploads are bounded by ModelManager's pack limits (8 GiB per file, 16 GiB
# uncompressed pack), not by max_upload_bytes (which caps generic job-input uploads).
MODEL_FILE_UPLOAD_MAX_BYTES = 8 * 1024 * 1024 * 1024
MODEL_PACK_UPLOAD_MAX_BYTES = 16 * 1024 * 1024 * 1024


def _find_model(
    state: AppState, engine_id: str, model_id: str
) -> tuple[EngineDescriptor, ModelSpec]:
    desc = state.engines.get(engine_id)
    spec, _ = state.models.find_model(desc, model_id)
    if spec is None:
        raise InvalidModelError(f"engine `{engine_id}` has no model `{model_id}`")
    return desc, spec


def _status_dict(state: AppState, desc: EngineDescriptor, st: Any) -> dict[str, Any]:
    d = st.to_dict()
    d["kind"] = desc.manifest.kind
    d["state"] = state.models.state_for(desc, st)
    d["active"] = state.models.is_active(desc.id, st.model_id)
    return d


def _model_dict(state: AppState, desc: EngineDescriptor, spec: ModelSpec) -> dict[str, Any]:
    return _status_dict(state, desc, state.models.model_status(desc, spec))


def _list_models(state: AppState) -> dict[str, Any]:
    engines_out: list[dict[str, Any]] = []
    models_out: list[dict[str, Any]] = []
    for desc in state.engines.list():
        engines_out.append(
            {
                "id": desc.id,
                "kind": desc.manifest.kind,
                "version": desc.manifest.version,
                "languages": list(desc.manifest.languages),
            }
        )
        for spec in state.models.models_for(desc):
            models_out.append(_model_dict(state, desc, spec))
    return {"engines": engines_out, "models": models_out}


@router.get("/models")
async def list_models(request: Request):
    state: AppState = request.app.state.avakit
    # The first status check after a restart hashes model files (disk/CPU); keep it off the
    # event loop so other API calls and WebSocket events are not delayed (subsequent calls hit
    # ModelManager's verification cache).
    return await asyncio.to_thread(_list_models, state)


@router.get("/models/{engine_id}/{model_id}")
async def get_model(engine_id: str, model_id: str, request: Request):
    state: AppState = request.app.state.avakit
    desc, spec = _find_model(state, engine_id, model_id)
    return await asyncio.to_thread(_model_dict, state, desc, spec)


async def _run_download(
    state: AppState, engine_id: str, model_id: str, file_name: str | None
) -> None:
    desc, spec = _find_model(state, engine_id, model_id)
    try:
        await state.models.download_model(desc, spec.id, file_name=file_name)
    except DomainError as e:
        log.warning("download %s/%s failed: %s: %s", engine_id, model_id, e.code, e.message)
    except Exception as e:  # noqa: BLE001
        log.exception("download %s/%s crashed: %s", engine_id, model_id, e)


@router.post("/models/{engine_id}/{model_id}/download")
async def start_download(
    engine_id: str,
    model_id: str,
    request: Request,
    req: StartDownloadRequest | None = None,
    wait: bool = Query(default=False),
):
    """Start downloading a model (all files, or one with `{"file": name}`).

    Downloads only start from this explicit call (user click). With `?wait=true` the request
    returns after the download finished (used by tests and CLI); otherwise it runs in the
    background and the UI polls `GET /api/models/{engine}/{model}`.
    """
    state: AppState = request.app.state.avakit
    desc, spec = _find_model(state, engine_id, model_id)
    if not spec.files:
        raise InvalidModelError(f"model `{spec.id}` declares no files")
    file_name = req.file if req is not None else None
    if file_name is not None and not any(f.name == file_name for f in spec.files):
        raise InvalidModelError(f"model `{spec.id}` has no file `{file_name}`")
    key = (desc.id, spec.id)
    existing = state.model_tasks.get(key)
    if existing is not None and not existing.done():
        raise DomainError(ErrorCode.BUSY, f"model `{spec.id}` is already being downloaded")
    coro = _run_download(state, desc.id, spec.id, file_name)
    if wait:
        await coro
        return _model_dict(state, desc, spec)
    task = asyncio.create_task(coro)
    state.model_tasks[key] = task

    def _cleanup(_t: asyncio.Task, k=key) -> None:
        if state.model_tasks.get(k) is _t:
            state.model_tasks.pop(k, None)

    task.add_done_callback(_cleanup)
    await asyncio.sleep(0)  # let the download task register itself as active
    return _model_dict(state, desc, spec)


@router.post("/models/hf/preview")
async def preview_hf(req: HfPreviewRequest, request: Request):
    """Inspect a Hugging Face model link: resolved commit, folder and file list (no download)."""
    state: AppState = request.app.state.avakit
    preview = await state.models.preview_hf(req.url)
    return preview.to_dict()


@router.post("/models/hf/install")
async def install_hf(
    req: StartHfInstallRequest, request: Request, wait: bool = Query(default=False)
):
    """Install a model from a Hugging Face link (download starts with this user request).

    Files are pinned to the resolved commit and verified (sha256 for LFS files, git blob sha1
    for the small ones). Downloads run in the background unless `?wait=true`; a failed download
    can be resumed/retried with `POST /api/models/{engine}/{model}/download`.
    """
    state: AppState = request.app.state.avakit
    desc = state.engines.get(req.engine_id)
    key = (desc.id, req.model_id)
    existing = state.model_tasks.get(key)
    if existing is not None and not existing.done():
        raise DomainError(ErrorCode.BUSY, f"model `{req.model_id}` is already being downloaded")
    spec = await state.models.install_hf(desc, req.model_id, req.url, name=req.name)
    coro = _run_download(state, desc.id, spec.id, None)
    if wait:
        await coro
        return await asyncio.to_thread(_model_dict, state, desc, spec)
    task = asyncio.create_task(coro)
    state.model_tasks[key] = task

    def _cleanup(_t: asyncio.Task, k=key) -> None:
        if state.model_tasks.get(k) is _t:
            state.model_tasks.pop(k, None)

    task.add_done_callback(_cleanup)
    await asyncio.sleep(0)  # let the download task register itself as active
    return await asyncio.to_thread(_model_dict, state, desc, spec)


@router.post("/models/{engine_id}/{model_id}/import")
async def import_model(
    engine_id: str, model_id: str, req: ImportModelRequest, request: Request
):
    """Import one model file from a path on this machine (server-side local file)."""
    state: AppState = request.app.state.avakit
    desc, spec = _find_model(state, engine_id, model_id)
    await asyncio.to_thread(state.models.import_file, desc, spec.id, req.file, req.source_path)
    return await asyncio.to_thread(_model_dict, state, desc, spec)


@router.post("/models/{engine_id}/{model_id}/import-upload")
async def import_model_upload(
    engine_id: str,
    model_id: str,
    request: Request,
    file_name: str = Form(alias="name"),
    upload: UploadFile = File(alias="file"),
):
    """Import one model file uploaded through the browser (for UIs on another OS like Windows)."""
    state: AppState = request.app.state.avakit
    desc, spec = _find_model(state, engine_id, model_id)
    tmp_path = await _save_upload(upload, state.tmp_dir, MODEL_FILE_UPLOAD_MAX_BYTES)
    try:
        await asyncio.to_thread(
            state.models.import_file, desc, spec.id, file_name, str(tmp_path)
        )
    finally:
        tmp_path.unlink(missing_ok=True)
    return await asyncio.to_thread(_model_dict, state, desc, spec)


async def _save_upload(upload: UploadFile, tmp_dir: Path, limit: int, prefix: str = "model-upload-") -> Path:
    """Stream an uploaded file to a temp file under tmp_dir, enforcing `limit` bytes."""
    tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=prefix, suffix=".part", dir=str(tmp_dir))
    tmp_path = Path(tmp_name)
    total = 0
    try:
        with open(fd, "wb") as out:
            while True:
                chunk = await upload.read(UPLOAD_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise DomainError(
                        ErrorCode.RESOURCE_EXHAUSTED,
                        f"upload is larger than the {limit} byte limit",
                    )
                out.write(chunk)
        if total == 0:
            raise DomainError(ErrorCode.INVALID_INPUT, "uploaded file is empty")
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path


@router.post("/models/{engine_id}/{model_id}/import-zip")
async def import_model_pack(
    engine_id: str,
    model_id: str,
    req: ImportModelPackRequest,
    request: Request,
):
    """Install a model from a zip model pack located at a path on this machine."""
    state: AppState = request.app.state.avakit
    desc, spec = _find_model(state, engine_id, model_id)
    await asyncio.to_thread(state.models.import_zip, desc, spec.id, req.source_path)
    return await asyncio.to_thread(_model_dict, state, desc, spec)


@router.post("/models/{engine_id}/{model_id}/import-zip-upload")
async def import_model_pack_upload(
    engine_id: str,
    model_id: str,
    request: Request,
    upload: UploadFile = File(alias="file"),
):
    """Install a model from a zip model pack uploaded through the browser."""
    state: AppState = request.app.state.avakit
    desc, spec = _find_model(state, engine_id, model_id)
    limit = MODEL_PACK_UPLOAD_MAX_BYTES
    tmp_path = await _save_upload(upload, state.tmp_dir, limit, prefix="model-pack-")
    try:
        await asyncio.to_thread(
            state.models.import_zip, desc, spec.id, str(tmp_path), max_bytes=limit
        )
    finally:
        tmp_path.unlink(missing_ok=True)
    return await asyncio.to_thread(_model_dict, state, desc, spec)


# ---------------------------------------------------------------- simple model install (custom)
@router.post("/models/install-zip")
async def install_zip_model(req: InstallZipModelRequest, request: Request):
    """Install a model from a zip of its folder (at the root or one top-level folder).

    Optional `model.json` at the model root: {"id", "name", "engine", "license",
    "commercial_use"}. No engine manifest entry is needed; the model is registered and ready.
    """
    state: AppState = request.app.state.avakit
    desc = state.engines.get(req.engine_id)
    status = await asyncio.to_thread(
        state.models.install_zip_model,
        desc,
        req.model_id,
        req.source_path,
        name=req.name,
    )
    return await asyncio.to_thread(_status_dict, state, desc, status)


@router.post("/models/install-zip-upload")
async def install_zip_model_upload(
    request: Request,
    upload: UploadFile = File(alias="file"),
    engine_id: str = Form(alias="engine_id"),
    model_id: str | None = Form(default=None),
    name: str | None = Form(default=None),
):
    """Install a model from a zip uploaded through the browser (simple structure, no manifest)."""
    state: AppState = request.app.state.avakit
    desc = state.engines.get(engine_id)
    limit = MODEL_PACK_UPLOAD_MAX_BYTES
    tmp_path = await _save_upload(upload, state.tmp_dir, limit, prefix="model-zip-")
    try:
        status = await asyncio.to_thread(
            state.models.install_zip_model,
            desc,
            model_id,
            str(tmp_path),
            name=name,
            max_bytes=limit,
        )
    finally:
        tmp_path.unlink(missing_ok=True)
    return await asyncio.to_thread(_status_dict, state, desc, status)


@router.post("/models/install-file")
async def install_local_model(req: InstallLocalModelRequest, request: Request):
    """Install one local model file (e.g. a GGUF model) as a custom model for an engine."""
    state: AppState = request.app.state.avakit
    desc = state.engines.get(req.engine_id)
    status = await asyncio.to_thread(
        state.models.install_local_file,
        desc,
        req.model_id,
        req.source_path,
        name=req.name,
    )
    return await asyncio.to_thread(_status_dict, state, desc, status)


@router.post("/models/install-file-upload")
async def install_local_model_upload(
    request: Request,
    upload: UploadFile = File(alias="file"),
    engine_id: str = Form(alias="engine_id"),
    model_id: str | None = Form(default=None),
    name: str | None = Form(default=None),
):
    """Install one model file uploaded from the browser (e.g. a GGUF file)."""
    state: AppState = request.app.state.avakit
    desc = state.engines.get(engine_id)
    tmp_path = await _save_upload(
        upload,
        state.tmp_dir,
        MODEL_FILE_UPLOAD_MAX_BYTES,
        prefix="model-file-",
    )
    try:
        status = await asyncio.to_thread(
            state.models.install_local_file,
            desc,
            model_id,
            str(tmp_path),
            file_name=upload.filename,
            name=name,
        )
    finally:
        tmp_path.unlink(missing_ok=True)
    return await asyncio.to_thread(_status_dict, state, desc, status)


@router.post("/models/install-api")
async def install_api_model(req: InstallApiModelRequest, request: Request):
    """Define a model available through an API for an engine that declares `api_model`."""
    state: AppState = request.app.state.avakit
    desc = state.engines.get(req.engine_id)
    status = await asyncio.to_thread(
        state.models.install_api_model,
        desc,
        req.model_id,
        req.config,
        name=req.name,
    )
    return await asyncio.to_thread(_status_dict, state, desc, status)


@router.delete("/models/{engine_id}/{model_id}")
async def delete_installed_model(engine_id: str, model_id: str, request: Request):
    """Remove a custom model (installed or API-defined): files, registry row and state."""
    state: AppState = request.app.state.avakit
    desc = state.engines.get(engine_id)
    await asyncio.to_thread(state.models.delete_installed_model, desc, model_id)
    return {"deleted": True, "engine_id": engine_id, "model_id": model_id}


async def _run_addon_download(
    state: AppState, engine_id: str, model_id: str, addon_id: str
) -> None:
    desc, spec = _find_model(state, engine_id, model_id)
    try:
        await state.models.download_addon(desc, spec.id, addon_id)
    except DomainError as e:
        log.warning(
            "addon download %s/%s/%s failed: %s: %s",
            engine_id,
            model_id,
            addon_id,
            e.code,
            e.message,
        )
    except Exception as e:  # noqa: BLE001
        log.exception("addon download %s/%s/%s crashed: %s", engine_id, model_id, addon_id, e)


@router.post("/models/{engine_id}/{model_id}/addons/{addon_id}/download")
async def start_addon_download(
    engine_id: str,
    model_id: str,
    addon_id: str,
    request: Request,
    wait: bool = Query(default=False),
):
    """Download one manifest model addon (resumable, verified like model files)."""
    state: AppState = request.app.state.avakit
    desc, spec = _find_model(state, engine_id, model_id)
    if not any(a.id == addon_id for a in spec.addons):
        raise InvalidModelError(f"model `{spec.id}` has no addon `{addon_id}`")
    key = ("addon", desc.id, spec.id, addon_id)
    existing = state.model_tasks.get(key)
    if existing is not None and not existing.done():
        raise DomainError(
            ErrorCode.BUSY, f"addon `{addon_id}` is already being downloaded"
        )
    coro = _run_addon_download(state, desc.id, spec.id, addon_id)
    if wait:
        await coro
        return await asyncio.to_thread(_model_dict, state, desc, spec)
    task = asyncio.create_task(coro)
    state.model_tasks[key] = task

    def _cleanup(_t: asyncio.Task, k=key) -> None:
        if state.model_tasks.get(k) is _t:
            state.model_tasks.pop(k, None)

    task.add_done_callback(_cleanup)
    await asyncio.sleep(0)
    return await asyncio.to_thread(_model_dict, state, desc, spec)


@router.delete("/models/{engine_id}/{model_id}/addons/{addon_id}")
async def delete_model_addon(
    engine_id: str, model_id: str, addon_id: str, request: Request
):
    """Remove an addon's files and download state from the model directory."""
    state: AppState = request.app.state.avakit
    desc, spec = _find_model(state, engine_id, model_id)
    await asyncio.to_thread(state.models.remove_addon, desc, spec.id, addon_id)
    return await asyncio.to_thread(_model_dict, state, desc, spec)


@router.patch("/models/{engine_id}/{model_id}")
async def update_installed_model(
    engine_id: str, model_id: str, req: UpdateModelRequest, request: Request
):
    """Set the usage type (commercial_use) / license of a custom installed model.

    Only custom models (installed from Hugging Face or a zip) are editable; manifest models
    take their license from `engine.json`.
    """
    state: AppState = request.app.state.avakit
    desc = state.engines.get(engine_id)
    changes = {k: getattr(req, k) for k in req.model_fields_set if k in ("commercial_use", "license")}
    status = await asyncio.to_thread(
        state.models.update_installed_metadata, desc, model_id, changes
    )
    return await asyncio.to_thread(_status_dict, state, desc, status)
