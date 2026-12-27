"""Artifact domain model (docs/architecture.md §۸، تصمیم 004/011)."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

VALID_ARTIFACT_KINDS = ("audio", "text", "image", "pdf")
TEXT_PREVIEW_LIMIT = 2000


class ArtifactKind(str, Enum):
    AUDIO = "audio"
    TEXT = "text"
    IMAGE = "image"
    PDF = "pdf"


@dataclass
class Artifact:
    id: str
    kind: ArtifactKind
    meta_json: dict[str, Any] = field(default_factory=dict)
    path: str | None = None
    text: str | None = None
    parent_id: str | None = None
    engine_id: str | None = None
    created_at: float = field(default_factory=time.time)
    job_id: str | None = None
    size_bytes: int | None = None
    mime: str | None = None
    valid: bool = True

    def to_dict(self, include_text: bool = True) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind.value,
            "path": self.path,
            "meta": self.meta_json,
            "parent_id": self.parent_id,
            "engine_id": self.engine_id,
            "created_at": self.created_at,
            "job_id": self.job_id,
            "size_bytes": self.size_bytes,
            "mime": self.mime,
            "valid": self.valid,
            "has_text": self.text is not None and self.text != "",
        }
        if include_text:
            d["text"] = self.text
        elif self.text:
            d["text_preview"] = self.text[:TEXT_PREVIEW_LIMIT]
        else:
            d["text_preview"] = None
        return d
