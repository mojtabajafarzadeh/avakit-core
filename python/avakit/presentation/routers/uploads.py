"""Browser file upload endpoint.

Browsers (possibly on Windows while the host runs in WSL) cannot pass a server-side path, so
files are uploaded with multipart/form-data, stored under `<data_dir>/uploads/<upload_id>/`
and referenced in jobs as `{"upload_id": "<id>", "type": "file"|"audio"}`.
"""
from __future__ import annotations

import asyncio
import mimetypes

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse

from ...domain.errors import DomainError, ErrorCode
from ..state import AppState

router = APIRouter(prefix="/api", tags=["uploads"])


@router.post("/uploads")
async def create_upload(
    request: Request,
    file: UploadFile = File(...),
    mime: str | None = Form(default=None),
):
    state: AppState = request.app.state.avakit
    max_bytes = int(
        state.settings_store.get("max_upload_bytes") or state.settings.max_upload_bytes
    )

    class _Reader:
        def __init__(self, f: UploadFile):
            self.f = f

        def read(self, n: int = -1) -> bytes:
            # UploadFile.read is async; call the underlying spooled file synchronously.
            return self.f.file.read(n)

    try:
        # Copying the spooled file to <data_dir>/uploads is blocking disk I/O: run it in a
        # worker thread so other requests/WebSocket events keep flowing during big uploads.
        up = await asyncio.to_thread(
            state.uploads.save_stream,
            _Reader(file),
            file.filename,
            mime or file.content_type,
            max_bytes,
        )
    except DomainError:
        raise
    except OSError as e:
        raise DomainError(ErrorCode.ARTIFACT_WRITE_FAILED,
                          f"could not store upload: {e}") from e
    return up.to_dict()


@router.get("/uploads/{upload_id}/content")
async def get_upload_content(upload_id: str, request: Request):
    state: AppState = request.app.state.avakit
    up = state.uploads.get(upload_id)
    mime = mimetypes.guess_type(up.name)[0] or "application/octet-stream"
    return FileResponse(
        path=str(up.path),
        media_type=mime,
        headers={"Cache-Control": "no-store"},
    )


@router.delete("/uploads/{upload_id}")
async def delete_upload(upload_id: str, request: Request):
    state: AppState = request.app.state.avakit
    state.uploads.delete(upload_id)
    return {"deleted": True, "id": upload_id}
