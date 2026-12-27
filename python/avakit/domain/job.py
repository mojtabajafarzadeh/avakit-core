"""Job domain model (docs/architecture.md §۶)."""
from __future__ import annotations

import time
import uuid
from array import array
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    CANCELLED = "cancelled"
    ERROR = "error"


def new_job_id() -> str:
    return str(uuid.uuid4())


@dataclass
class Job:
    id: str
    engine_id: str
    model_id: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    status: JobStatus = JobStatus.QUEUED
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    partial_committed: str = ""
    partial_provisional: str = ""
    # f32 samples from `audio_out`; `array("f")` keeps 30 minutes of 16 kHz audio at ~115 MB
    # instead of hundreds of MB of Python float objects.
    audio_out: array = field(default_factory=lambda: array("f"))
    audio_rate: int | None = None
    result: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    # source artifact for derived jobs (Artifact.parent_id) and produced artifact ids
    parent_id: str | None = None
    artifact_id: str | None = None
    artifact_ids: list[str] = field(default_factory=list)
    artifact_error: str | None = None
    engine_kind: str | None = None

    @property
    def text(self) -> str:
        return self.partial_committed + self.partial_provisional

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "engine_id": self.engine_id,
            "model_id": self.model_id,
            "params": self.params,
            "status": self.status.value,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "text": self.result.get("text") if self.result else self.text,
            "partial": {"committed": self.partial_committed, "provisional": self.partial_provisional},
            "result": self.result,
            "audio_rate": self.audio_rate,
            "audio_samples": len(self.audio_out),
            "error_code": self.error_code,
            "error_message": self.error_message,
            "parent_id": self.parent_id,
            "artifact_id": self.artifact_id,
            "artifact_ids": list(self.artifact_ids),
            "artifact_error": self.artifact_error,
            "engine_kind": self.engine_kind,
        }
