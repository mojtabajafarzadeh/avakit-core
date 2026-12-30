"""Pydantic DTOs for the REST API."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class TextInput(BaseModel):
    type: Literal["text"] = "text"
    text: str
    lang: str | None = None


class AudioInput(BaseModel):
    type: Literal["audio"] = "audio"
    path: str
    rate: int = 16000
    channels: int = 1


class FileInput(BaseModel):
    type: Literal["file"] = "file"
    path: str
    mime: str | None = None


class JobInput(BaseModel):
    type: Literal["text", "audio", "file", "live"] | None = None
    text: str | None = None
    path: str | None = None
    artifact_id: str | None = None
    upload_id: str | None = None
    lang: str | None = None
    rate: int | None = None
    channels: int | None = None
    mime: str | None = None


class StartJobRequest(BaseModel):
    engine_id: str = Field(min_length=1)
    model_id: str | None = None
    model_dir: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    inputs: list[JobInput] = Field(default_factory=list)
    parent_id: str | None = None


class SendArtifactRequest(BaseModel):
    engine_id: str = Field(min_length=1)
    model_id: str | None = None
    model_dir: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)


class StartDownloadRequest(BaseModel):
    file: str | None = None


class ImportModelRequest(BaseModel):
    file: str = Field(min_length=1)
    source_path: str = Field(min_length=1)


class ImportModelPackRequest(BaseModel):
    source_path: str = Field(min_length=1)


class HfPreviewRequest(BaseModel):
    url: str = Field(min_length=1)


class StartHfInstallRequest(BaseModel):
    url: str = Field(min_length=1)
    engine_id: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    name: str | None = None


class InstallZipModelRequest(BaseModel):
    engine_id: str = Field(min_length=1)
    model_id: str | None = None
    source_path: str = Field(min_length=1)
    name: str | None = None


class InstallLocalModelRequest(BaseModel):
    engine_id: str = Field(min_length=1)
    model_id: str | None = None
    source_path: str = Field(min_length=1)
    name: str | None = None


class InstallApiModelRequest(BaseModel):
    engine_id: str = Field(min_length=1)
    model_id: str | None = None
    name: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class UpdateModelRequest(BaseModel):
    """Editable usage metadata of a custom installed model (only provided fields change)."""

    commercial_use: bool | None = None
    license: str | None = None


class EngineDefaultsUpdate(BaseModel):
    """Default parameter values saved for one engine (keys must exist in its manifest)."""

    values: dict[str, Any] = Field(default_factory=dict)


class PipelineStep(BaseModel):
    kind: Literal["stt", "tts", "denoise", "ocr", "summarize", "translate"]
    engine_id: str | None = None
    model_id: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)


class PipelinePort(BaseModel):
    id: str | None = None
    label: str | None = None
    type: Literal["audio", "text", "image", "pdf"]


class PipelineNode(BaseModel):
    id: str
    kind: Literal["stt", "tts", "denoise", "ocr", "summarize", "translate", "input", "output"]
    engine_id: str | None = None
    model_id: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    position: dict[str, float] | None = None
    label: str | None = None
    ports: list[PipelinePort] = Field(default_factory=list)


class PipelineEdge(BaseModel):
    id: str | None = None
    source: str
    target: str
    source_port: str = "out"
    target_port: str = "in"


class PipelineUpsertRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    steps: list[PipelineStep] | None = None
    nodes: list[PipelineNode] | None = None
    edges: list[PipelineEdge] | None = None
    preset: bool = False


class PipelineInput(BaseModel):
    type: Literal["text", "audio", "file", "live"] | None = None
    text: str | None = None
    path: str | None = None
    artifact_id: str | None = None
    upload_id: str | None = None
    lang: str | None = None
    mime: str | None = None
    node_id: str | None = None
    port: str | None = None


class PipelineRunRequest(BaseModel):
    inputs: list[PipelineInput] = Field(default_factory=list)
    model_dir: str | None = None
