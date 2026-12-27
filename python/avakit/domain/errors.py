"""Domain errors with stable machine codes (docs/protocol.md §۶ + mission §4.3).

Internal details stay on the exception; only `code` and `message` are shown to the UI.
"""
from __future__ import annotations

from enum import Enum


class ErrorCode(str, Enum):
    # Protocol / engine errors (docs/protocol.md §6)
    PROTOCOL_ERROR = "protocol_error"
    PROTOCOL_MISMATCH = "protocol_mismatch"
    UNKNOWN_TYPE = "unknown_type"
    INVALID_STATE = "invalid_state"
    MODEL_NOT_FOUND = "model_not_found"
    MODEL_LOAD_FAILED = "model_load_failed"
    INVALID_INPUT = "invalid_input"
    BUSY = "busy"
    AUDIO_OVERFLOW = "audio_overflow"
    ENGINE_CRASHED = "engine_crashed"
    TIMEOUT = "timeout"
    UNSUPPORTED = "unsupported"
    INTERNAL = "internal"

    # Host-level errors (mission §4.3)
    ENGINE_NOT_FOUND = "engine_not_found"
    ENGINE_START_FAILED = "engine_start_failed"
    INVALID_REQUEST = "invalid_request"
    INVALID_MODEL = "invalid_model"
    RUNTIME_ERROR = "runtime_error"
    RESOURCE_EXHAUSTED = "resource_exhausted"
    JOB_CANCELLED = "job_cancelled"
    ARTIFACT_NOT_FOUND = "artifact_not_found"
    ARTIFACT_WRITE_FAILED = "artifact_write_failed"
    FORBIDDEN = "forbidden"
    JOB_NOT_FOUND = "job_not_found"
    NOT_FOUND = "not_found"


class DomainError(Exception):
    """Base error: `code` for the UI, `message` for humans, optional `details` for logs."""

    def __init__(self, code: ErrorCode | str, message: str, details: str | None = None):
        super().__init__(message)
        self.code = code.value if isinstance(code, ErrorCode) else code
        self.message = message
        self.details = details


class EngineNotFoundError(DomainError):
    def __init__(self, engine_id: str):
        super().__init__(ErrorCode.ENGINE_NOT_FOUND, f"Engine `{engine_id}` not found")


class EngineStartFailedError(DomainError):
    def __init__(self, engine_id: str, reason: str):
        message = f"Engine `{engine_id}` failed to start"
        if reason:
            # The reason is part of the message so the UI shows why the engine did not start
            # (e.g. the engine's own CPU check message).
            message = f"{message}: {reason}"
        super().__init__(ErrorCode.ENGINE_START_FAILED, message, details=reason)


class EngineCrashedError(DomainError):
    def __init__(self, engine_id: str, detail: str = ""):
        super().__init__(ErrorCode.ENGINE_CRASHED, f"Engine `{engine_id}` crashed", details=detail)


class ProtocolError(DomainError):
    def __init__(self, message: str, details: str | None = None):
        super().__init__(ErrorCode.PROTOCOL_ERROR, message, details=details)


class InvalidRequestError(DomainError):
    def __init__(self, message: str):
        super().__init__(ErrorCode.INVALID_REQUEST, message)


class InvalidInputError(DomainError):
    def __init__(self, message: str):
        super().__init__(ErrorCode.INVALID_INPUT, message)


class InvalidModelError(DomainError):
    def __init__(self, message: str):
        super().__init__(ErrorCode.INVALID_MODEL, message)


class ResourceExhaustedError(DomainError):
    def __init__(self, message: str):
        super().__init__(ErrorCode.RESOURCE_EXHAUSTED, message)


class TimeoutError_(DomainError):
    def __init__(self, message: str):
        super().__init__(ErrorCode.TIMEOUT, message)


class JobCancelledError(DomainError):
    def __init__(self, job_id: str):
        super().__init__(ErrorCode.JOB_CANCELLED, f"Job `{job_id}` was cancelled")


class ArtifactNotFoundError(DomainError):
    def __init__(self, artifact_id: str):
        super().__init__(ErrorCode.ARTIFACT_NOT_FOUND, f"Artifact `{artifact_id}` not found")
