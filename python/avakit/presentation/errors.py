"""Map DomainError to HTTP responses `{code, message}`."""
from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse

from ..domain.errors import DomainError, ErrorCode

_HTTP_STATUS = {
    ErrorCode.ENGINE_NOT_FOUND.value: 404,
    ErrorCode.ARTIFACT_NOT_FOUND.value: 404,
    ErrorCode.JOB_NOT_FOUND.value: 404,
    ErrorCode.NOT_FOUND.value: 404,
    ErrorCode.MODEL_NOT_FOUND.value: 404,
    ErrorCode.INVALID_REQUEST.value: 400,
    ErrorCode.INVALID_INPUT.value: 400,
    ErrorCode.INVALID_MODEL.value: 400,
    ErrorCode.FORBIDDEN.value: 403,
    ErrorCode.TIMEOUT.value: 504,
    ErrorCode.BUSY.value: 409,
    ErrorCode.INVALID_STATE.value: 409,
    ErrorCode.RESOURCE_EXHAUSTED.value: 429,
}


async def domain_error_handler(_request: Request, exc: DomainError) -> JSONResponse:
    status = _HTTP_STATUS.get(exc.code, 500)
    return JSONResponse(status_code=status, content={"code": exc.code, "message": exc.message})
