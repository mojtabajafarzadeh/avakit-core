"""Application layer: job execution use cases, event hub and state.

The presentation layer (`avakit.presentation.state`) re-exports these so routers stay thin.
Input preparation follows docs/architecture.md §6.3:
- audio inputs are decoded/resampled by ffmpeg to the rate declared in the engine manifest;
- PDF inputs are rendered by pypdfium2 at 200 DPI when the engine only accepts `image`
  (one engine job per page, results aggregated in the host);
- image inputs are passed to the engine as `file_in`.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import Settings
from ..domain.artifact import Artifact, ArtifactKind
from ..domain.engine import EngineDescriptor, redact_secret_params
from ..domain.errors import (
    DomainError,
    ErrorCode,
)
from ..domain.job import Job, JobStatus, new_job_id
from ..infrastructure.artifact_store import ArtifactStore
from ..infrastructure.bundled import ensure_bundled_resources
from ..infrastructure.audio_io import (
    SUPPORTED_AUDIO_EXT,
    SUPPORTED_IMAGE_EXT,
    decode_audio_to_f32,
    encode_f32_to_wav,
    render_pdf_pages,
    wav_pcm16_chunks,
)
from ..infrastructure.db import Database
from ..infrastructure.engine_defaults import EngineDefaultsStore
from ..infrastructure.model_manager import ModelManager
from ..infrastructure.pipeline_store import PipelineStore
from ..infrastructure.registry import EngineRegistry
from ..infrastructure.settings_store import SettingsStore
from ..infrastructure.supervisor import Supervisor
from ..infrastructure.uploads import UploadStore

log = logging.getLogger("avakit.jobs")


@dataclass
class EventHub:
    """Fan-out of JSON events to connected WebSocket clients (never blocks the caller)."""

    subscribers: set[asyncio.Queue] = field(default_factory=set)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=256)
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)

    def publish(self, event: dict[str, Any]) -> None:
        for q in list(self.subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                log.warning("dropping UI event, websocket client too slow")


class ConcurrencyLimiter:
    """Async semaphore whose limit can be changed at runtime (settings.max_concurrent_jobs)."""

    def __init__(self, limit: int):
        self.limit = max(1, int(limit))
        self.active = 0
        self._waiters: list[asyncio.Future] = []

    async def acquire(self) -> None:
        while self.active >= self.limit:
            fut = asyncio.get_running_loop().create_future()
            self._waiters.append(fut)
            try:
                await fut
            finally:
                if fut in self._waiters:
                    self._waiters.remove(fut)
        self.active += 1

    def release(self) -> None:
        self.active = max(0, self.active - 1)
        self._wake()

    async def __aenter__(self) -> "ConcurrencyLimiter":
        await self.acquire()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        self.release()

    def set_limit(self, n: int) -> None:
        self.limit = max(1, int(n))
        self._wake()

    def _wake(self) -> None:
        for fut in self._waiters:
            if not fut.done():
                fut.set_result(None)
        self._waiters.clear()


class AppState:
    def __init__(self, settings: Settings, token: str | None):
        self.settings = settings
        self.token = token
        bundled_result = ensure_bundled_resources(settings.data_dir)
        if bundled_result.get("synced"):
            log.info(
                "bundled resources synced to %s (%s files copied)",
                settings.data_dir,
                bundled_result.get("copied", 0),
            )
        self.engines = EngineRegistry(settings.data_dir / "engines")
        self.supervisor = Supervisor(
            log_dir=settings.data_dir / "logs",
            hello_timeout=settings.hello_timeout,
            load_timeout=settings.load_timeout,
            cancel_timeout=settings.cancel_timeout,
            shutdown_timeout=settings.shutdown_timeout,
        )
        self.events = EventHub()
        self.jobs: dict[str, Job] = {}
        self.job_tasks: dict[str, asyncio.Task] = {}
        self.job_cancel: dict[str, asyncio.Event] = {}
        self.db = Database(settings.data_dir / "avakit.db")
        self.settings_store = SettingsStore(self.db)
        self.settings_store.load_all()
        self.engine_defaults = EngineDefaultsStore(self.db)
        self.limiter = ConcurrencyLimiter(
            int(self.settings_store.get("max_concurrent_jobs") or settings.max_concurrent_jobs)
        )
        # backwards-compatible alias
        self.semaphore = self.limiter
        self.tmp_dir = settings.data_dir / "tmp"
        self.artifacts = ArtifactStore(self.db, settings.data_dir / "artifacts")
        self.artifacts.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self.models = ModelManager(
            self.db, settings.data_dir / "models", hf_endpoint=settings.hf_endpoint
        )
        self.model_tasks: dict[tuple[str, ...], asyncio.Task] = {}
        self.pipelines = PipelineStore(self.db, self.settings_store)
        self.pipeline_runs: dict[str, dict[str, Any]] = {}
        self.uploads_dir = settings.data_dir / "uploads"
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.uploads = UploadStore(self.uploads_dir)
        self._idle_task: asyncio.Task | None = None
        self._closed = False

    def start_background(self) -> None:
        if self._idle_task is None:
            self._idle_task = asyncio.create_task(_idle_unload_loop(self))

    async def stop_background(self) -> None:
        t = self._idle_task
        self._idle_task = None
        if t is not None:
            t.cancel()
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass

    async def shutdown(self) -> None:
        """Stop running work and engine processes so server shutdown cannot hang.

        Every job is asked to cancel; tasks that do not finish in a short grace period are
        cancelled. The supervisor gets a chance to shut engines down cleanly, then all
        remaining engine processes are killed without waiting on engine locks.
        """
        for ev in list(self.job_cancel.values()):
            ev.set()
        job_tasks = [t for t in list(self.job_tasks.values()) if not t.done()]
        if job_tasks:
            _done, pending = await asyncio.wait(job_tasks, timeout=3.0)
            for t in pending:
                t.cancel()
            if pending:
                await asyncio.wait(pending, timeout=2.0)
        model_tasks = [t for t in list(self.model_tasks.values()) if not t.done()]
        for t in model_tasks:
            t.cancel()
        if model_tasks:
            await asyncio.wait(model_tasks, timeout=2.0)
        try:
            await asyncio.wait_for(self.supervisor.shutdown_all(), timeout=3.0)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001
            pass
        await self.supervisor.force_shutdown_all()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self.db.close()


UPLOAD_TTL_SECONDS = 24 * 3600
_UPLOAD_CLEANUP_INTERVAL_S = 600.0


async def _idle_unload_loop(state: AppState) -> None:
    """PLAN card 17: unload idle engines after `idle_unload_seconds` (default 300, 0 disables).

    Ticks every 250 ms so a settings change takes effect immediately. Every 10 minutes it also
    removes browser uploads older than UPLOAD_TTL_SECONDS from `<data_dir>/uploads`.
    """
    last_cleanup = time.monotonic()
    while True:
        await asyncio.sleep(0.25)
        if time.monotonic() - last_cleanup >= _UPLOAD_CLEANUP_INTERVAL_S:
            last_cleanup = time.monotonic()
            try:
                removed = await asyncio.to_thread(
                    state.uploads.cleanup_older_than, UPLOAD_TTL_SECONDS
                )
                if removed:
                    log.info("removed %d expired uploads", removed)
            except Exception as e:  # noqa: BLE001
                log.warning("upload cleanup error: %s", e)
        try:
            idle = float(state.settings_store.get("idle_unload_seconds") or 0)
        except (TypeError, ValueError):
            idle = 0.0
        if idle <= 0:
            continue
        try:
            unloaded = await state.supervisor.unload_idle(idle)
            for eid in unloaded:
                state.events.publish(
                    {
                        "event": "engine://status",
                        "engine_id": eid,
                        "running": False,
                        "reason": "idle_unloaded",
                    }
                )
        except Exception as e:  # noqa: BLE001
            log.warning("idle unload loop error: %s", e)


def audio_target_rate(descriptor: EngineDescriptor) -> int:
    for a in descriptor.manifest.accepts:
        if a.get("type") == "audio" and isinstance(a.get("rate"), int):
            return int(a["rate"])
    return 16000


def accepts_types(descriptor: EngineDescriptor) -> set[str]:
    return set(descriptor.manifest.accept_types())

def accepts_audio_reference(descriptor: EngineDescriptor) -> tuple[bool, int]:
    """True when the manifest declares an OPTIONAL audio input (e.g. a voice reference for TTS).

    Optional inputs are `accepts` entries with `"optional": true`. They never make an engine a
    target for audio artifacts and never turn an engine without text input into an audio engine;
    they only allow a job to carry an audio input when the request sets the engine's own params
    (e.g. pokka `voice_clone`). Returns (is_optional, rate).
    """
    for a in descriptor.manifest.accepts:
        if isinstance(a, dict) and a.get("type") == "audio" and a.get("optional") is True:
            return True, int(a.get("rate") or 16000)
    return False, 16000

def required_accept_types(descriptor: EngineDescriptor) -> set[str]:
    """Accepted input types excluding optional inputs."""
    types: set[str] = set()
    for a in descriptor.manifest.accepts:
        if isinstance(a, dict) and a.get("type") and not a.get("optional"):
            types.add(str(a["type"]))
    return types


def validate_file_input(
    path: Path, accepted: set[str], allow_optional_audio: bool = False
) -> None:
    if not path.is_file():
        raise DomainError(ErrorCode.INVALID_INPUT, f"file not found: {path}")
    if path.stat().st_size == 0:
        raise DomainError(ErrorCode.INVALID_INPUT, f"file is empty: {path}")
    ext = path.suffix.lower().lstrip(".")
    if ext in SUPPORTED_AUDIO_EXT:
        if "audio" not in accepted and not allow_optional_audio:
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                f"engine does not accept audio (file {path.name})",
            )
        return
    if ext in SUPPORTED_IMAGE_EXT:
        if "image" not in accepted:
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                f"engine does not accept image (file {path.name})",
            )
        return
    if ext == "pdf":
        if "pdf" not in accepted and "image" not in accepted:
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                f"engine accepts neither pdf nor image (file {path.name})",
            )
        return
    raise DomainError(
        ErrorCode.INVALID_INPUT,
        f"unsupported file extension `.{ext}` (supported: {sorted(SUPPORTED_AUDIO_EXT | SUPPORTED_IMAGE_EXT | {'pdf'})})",
    )


async def _resolve_artifact_input(state: AppState, item: dict[str, Any]) -> dict[str, Any]:
    """Replace an `{"artifact_id": ...}` or `{"upload_id": ...}` input with a concrete input."""
    if item.get("upload_id") and not item.get("artifact_id"):
        up = state.uploads.get(str(item["upload_id"]))
        return {
            "type": item.get("type") or "file",
            "path": str(up.path),
            "mime": item.get("mime"),
            "lang": item.get("lang"),
            "rate": item.get("rate"),
            "channels": item.get("channels"),
            "filename": up.name,
        }
    if not item.get("artifact_id"):
        return item
    art = state.artifacts.get(str(item["artifact_id"]))
    if not art.valid:
        raise DomainError(ErrorCode.INVALID_INPUT, f"artifact `{art.id}` has no file on disk")
    if art.kind == ArtifactKind.TEXT:
        return {"type": "text", "text": art.text or "", "lang": item.get("lang")}
    if art.kind == ArtifactKind.AUDIO:
        return {
            "type": "audio",
            "path": art.path,
            "rate": item.get("rate") or 16000,
            "channels": item.get("channels") or 1,
        }
    if art.kind in (ArtifactKind.IMAGE, ArtifactKind.PDF):
        mime = art.mime or ("application/pdf" if art.kind == ArtifactKind.PDF else "image/png")
        return {"type": "file", "path": art.path, "mime": mime}
    raise DomainError(ErrorCode.INVALID_INPUT, f"unsupported artifact kind `{art.kind.value}`")


def _artifact_meta(
    job: Job,
    descriptor: EngineDescriptor,
    result: dict[str, Any],
    artifact_kind: ArtifactKind,
) -> dict[str, Any]:
    """meta_json for a job output artifact: engine/model/params plus kind-specific fields."""
    rmeta = result.get("meta") or {}
    meta: dict[str, Any] = {
        "engine_id": job.engine_id,
        "engine_kind": descriptor.manifest.kind,
        "model_id": job.model_id,
        "params": redact_secret_params(descriptor, job.params),
    }
    if artifact_kind == ArtifactKind.AUDIO:
        meta["sample_rate"] = job.audio_rate or rmeta.get("sample_rate")
        meta["channels"] = 1
        meta["samples"] = len(job.audio_out)
        for k in ("input_rate", "input_samples", "output_samples"):
            if k in rmeta:
                meta[k] = rmeta[k]
    elif artifact_kind == ArtifactKind.TEXT:
        for k in ("language", "languages", "page_count"):
            if k in rmeta:
                meta[k] = rmeta[k]
        if result.get("segments"):
            meta["segments"] = result["segments"]
        if result.get("lines"):
            meta["lines"] = result["lines"]
    for k, v in rmeta.items():
        if k not in meta:
            meta[k] = v
    return meta


def _save_artifacts(
    state: AppState,
    job: Job,
    descriptor: EngineDescriptor,
    result: dict[str, Any],
) -> list[Artifact]:
    """Persist the done job's output as Artifact(s) and remember their ids on the job."""
    engine_kind = descriptor.manifest.kind
    created: list[Artifact] = []
    if engine_kind == "denoise" and job.audio_out:
        rate = job.audio_rate or 16000
        wav = encode_f32_to_wav(job.audio_out, rate)
        meta = _artifact_meta(job, descriptor, result, ArtifactKind.AUDIO)
        meta["duration_ms"] = int(round(len(job.audio_out) * 1000 / rate)) if rate else None
        art = state.artifacts.create(
            ArtifactKind.AUDIO,
            meta,
            data=wav,
            ext="wav",
            parent_id=job.parent_id,
            engine_id=job.engine_id,
            job_id=job.id,
            mime="audio/wav",
        )
        created.append(art)
    elif engine_kind == "tts" and job.audio_out:
        rate = job.audio_rate or 24000
        wav = encode_f32_to_wav(job.audio_out, rate)
        meta = _artifact_meta(job, descriptor, result, ArtifactKind.AUDIO)
        meta["duration_ms"] = int(round(len(job.audio_out) * 1000 / rate)) if rate else None
        if isinstance(result.get("text"), str):
            meta["source_text"] = result["text"]
        art = state.artifacts.create(
            ArtifactKind.AUDIO,
            meta,
            data=wav,
            ext="wav",
            parent_id=job.parent_id,
            engine_id=job.engine_id,
            job_id=job.id,
            mime="audio/wav",
        )
        created.append(art)
    elif engine_kind in ("ocr", "stt", "summarize", "translate"):
        text = result.get("text")
        if isinstance(text, str):
            meta = _artifact_meta(job, descriptor, result, ArtifactKind.TEXT)
            art = state.artifacts.create(
                ArtifactKind.TEXT,
                meta,
                text=text,
                parent_id=job.parent_id,
                engine_id=job.engine_id,
                job_id=job.id,
                mime="text/plain; charset=utf-8",
            )
            created.append(art)
    else:
        # Generic fallback for any other engine kind: text result -> text artifact.
        text = result.get("text")
        if isinstance(text, str):
            meta = _artifact_meta(job, descriptor, result, ArtifactKind.TEXT)
            art = state.artifacts.create(
                ArtifactKind.TEXT,
                meta,
                text=text,
                parent_id=job.parent_id,
                engine_id=job.engine_id,
                job_id=job.id,
                mime="text/plain; charset=utf-8",
            )
            created.append(art)
    job.artifact_id = created[0].id if created else None
    job.artifact_ids = [a.id for a in created]
    return created


async def prepare_single_inputs(
    state: AppState,
    descriptor: EngineDescriptor,
    inputs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Prepare inputs for one engine job (PDF expansion is handled by the caller)."""
    accepted = accepts_types(descriptor)
    required = required_accept_types(descriptor)
    has_optional_audio, optional_audio_rate = accepts_audio_reference(descriptor)
    prepared: list[dict[str, Any]] = []
    for item in inputs:
        item = await _resolve_artifact_input(state, item)
        t = item.get("type")
        if t == "text":
            prepared.append({"type": "text", "text": item.get("text", ""), "lang": item.get("lang")})
        elif t == "live":
            if "audio" not in required:
                raise DomainError(
                    ErrorCode.INVALID_INPUT, "engine does not accept audio (live microphone input)"
                )
            rate = audio_target_rate(descriptor)
            prepared.append({"type": "live", "queue": item["queue"], "rate": rate})
        elif t == "audio":
            path = Path(item.get("path", ""))
            optional_ref = has_optional_audio and "audio" not in required
            validate_file_input(path, accepted, allow_optional_audio=optional_ref)
            # An optional audio input (e.g. a TTS voice reference) is decoded at its own
            # declared rate; engines that accept audio normally use the manifest rate.
            rate = optional_audio_rate if optional_ref else audio_target_rate(descriptor)
            max_seconds = float(
                state.settings_store.get("max_audio_seconds") or state.settings.max_audio_seconds
            )
            if optional_ref:
                # Reference clips are capped at 5 seconds (PLAN card 13); longer files are
                # rejected rather than silently truncated.
                max_seconds = min(max_seconds, 5.0)
            samples = await decode_audio_to_f32(
                path,
                rate,
                int(item.get("channels") or 1),
                max_seconds=max_seconds,
                data_dir=state.settings.data_dir,
            )
            prepared.append({"type": "audio", "samples": samples, "rate": rate, "channels": 1})
        elif t == "file":
            path = Path(item.get("path", ""))
            validate_file_input(path, required)
            prepared.append({"type": "file", "path": str(path), "mime": item.get("mime")})
        else:
            raise DomainError(ErrorCode.INVALID_INPUT, f"unknown input type `{t}`")
    return prepared


def effective_params(
    descriptor: EngineDescriptor,
    params: dict[str, Any],
    saved: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Manifest defaults overlaid by saved engine defaults and then the request params.

    Unknown keys are passed through. Saved defaults (`engine_defaults`) make a configured
    initial prompt / API key / model setting apply to jobs and pipeline steps that send no
    params of their own.
    """
    out: dict[str, Any] = {}
    for key, schema in descriptor.manifest.params.items():
        if isinstance(schema, dict) and "default" in schema:
            out[key] = schema["default"]
    if saved:
        out.update(saved)
    out.update(params or {})
    return out


def effective_job_params(
    state: AppState,
    descriptor: EngineDescriptor,
    model_id: str | None,
    params: dict[str, Any],
) -> dict[str, Any]:
    """Job params for `model_id`: defaults and saved values, then API model config.

    An API model's own stored endpoint/model/key values override the manifest/saved/request
    values for the fields it defines, so selecting the model on a page or in a pipeline uses
    the API configuration that was entered when the model was defined.
    """
    merged = effective_params(
        descriptor, params, state.engine_defaults.public_values(descriptor)
    )
    spec, _ = state.models.find_model(descriptor, model_id)
    if spec is not None and spec.source == "api" and spec.config:
        merged.update(spec.config)
    return merged


def public_job_dict(state: "AppState", job: Job) -> dict[str, Any]:
    """Job dict for API/WebSocket consumers with secret params (`secret: true`) masked."""
    d = job.to_dict()
    try:
        descriptor = state.engines.get(job.engine_id)
    except DomainError:
        return d
    d["params"] = redact_secret_params(descriptor, job.params)
    return d


def resolve_model_dir(
    state: AppState, descriptor: EngineDescriptor, model_id: str, model_dir: str | None
) -> str:
    """Explicit model_dir wins; otherwise use the ModelManager directory for declared models."""
    if model_dir:
        return model_dir
    spec, _ = state.models.find_model(descriptor, model_id)
    if spec is None:
        return ""
    if not spec.files:
        return str(state.models.model_dir(descriptor.id, spec.id))
    status = state.models.model_status(descriptor, spec)
    if status.complete:
        return status.dir
    raise DomainError(
        ErrorCode.MODEL_NOT_FOUND,
        f"model `{model_id}` of engine `{descriptor.id}` is not installed; download or import it on the /models page",
    )


def load_params_for(descriptor: EngineDescriptor, params: dict[str, Any]) -> dict[str, Any]:
    """Only manifest params marked `"load": true` belong in the engine `load` message.

    Job-time params (`language`, `beam`, prompts, ...) still go to `start`; excluding them keeps
    consecutive jobs or graph nodes with different runtime params from reloading the model.
    """
    out: dict[str, Any] = {}
    for key, value in (params or {}).items():
        schema = descriptor.manifest.params.get(key)
        if isinstance(schema, dict) and schema.get("load") is True:
            out[key] = value
    return out


async def run_job_task(
    state: AppState, job: Job, inputs: list[dict[str, Any]], model_dir: str | None
) -> None:
    """Execute one job to a terminal state, publishing job events to WebSocket subscribers."""
    publish = state.events.publish
    job_tmp: Path | None = None
    cancel_event = state.job_cancel.setdefault(job.id, asyncio.Event())
    try:
        if cancel_event.is_set():
            # Cancelled while still queued: no engine is started and no model is loaded.
            job.status = JobStatus.CANCELLED
            return
        async with state.semaphore:
            if cancel_event.is_set():
                job.status = JobStatus.CANCELLED
                return
            job.status = JobStatus.RUNNING
            publish({"event": "job://started", "job": public_job_dict(state, job)})
            descriptor = state.engines.get(job.engine_id)
            model_id = job.model_id or state.models.default_model_id(descriptor) or "default"
            job.model_id = model_id
            job.params = effective_job_params(state, descriptor, model_id, job.params)
            load_params = load_params_for(descriptor, job.params)
            resolved_model_dir = await asyncio.to_thread(
                resolve_model_dir, state, descriptor, model_id, model_dir
            )
            accepted = required_accept_types(descriptor)
            inputs = [await _resolve_artifact_input(state, i) for i in inputs]

            # ---- expand PDF inputs when the engine accepts image but not pdf (§6.3) ----
            pdf_inputs = [
                i
                for i in inputs
                if i.get("type") == "file"
                and Path(i.get("path", "")).suffix.lower() == ".pdf"
            ]
            render_pdf = bool(pdf_inputs) and "pdf" not in accepted and "image" in accepted
            if render_pdf:
                if len(inputs) != 1:
                    raise DomainError(
                        ErrorCode.INVALID_REQUEST,
                        "a PDF input must be the only input of the job",
                    )
                state.tmp_dir.mkdir(parents=True, exist_ok=True)
                job_tmp = Path(
                    tempfile.mkdtemp(prefix=f"{job.id}-", dir=str(state.tmp_dir))
                )
                pdf_path = Path(pdf_inputs[0]["path"])
                validate_file_input(pdf_path, accepted)
                dpi = int(state.settings_store.get("pdf_render_dpi") or 200)
                max_pages = int(state.settings_store.get("max_pdf_pages") or 200)
                pages = await asyncio.to_thread(
                    render_pdf_pages, pdf_path, job_tmp, job.id, dpi, max_pages
                )
                plans: list[tuple[int, list[dict[str, Any]]]] = [
                    (n + 1, [{"type": "file", "path": str(p), "mime": "image/png"}])
                    for n, p in enumerate(pages)
                ]
                page_count = len(plans)
            else:
                prepared = await prepare_single_inputs(state, descriptor, inputs)
                plans = [(1, prepared)]
                page_count = 1


            def on_message(frame):
                ev: dict[str, Any] = {
                    "event": f"job://{frame.type}",
                    "job_id": job.id,
                    "header": frame.header,
                }
                if frame.type == "partial":
                    try:
                        d = json.loads(frame.payload.decode("utf-8"))
                        if isinstance(d, dict):
                            committed = str(d.get("committed", ""))
                            provisional = str(d.get("provisional", ""))
                            ev["committed"] = committed
                            ev["provisional"] = provisional
                            # Keep GET /api/jobs/{id} in sync with the live partial text.
                            job.partial_committed += committed
                            job.partial_provisional = provisional
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        pass
                publish(ev)

            def on_audio_out(samples: list[float], rate: int) -> None:
                job.audio_out.extend(samples)
                job.audio_rate = rate
                # Stream PCM16 chunks to the UI so playback can start before the job ends
                # (PLAN card 14: "پخش قبل از پایان تولید شروع می‌شود").
                pcm16 = wav_pcm16_chunks(samples, rate)[0]
                publish(
                    {
                        "event": "job://audio",
                        "job_id": job.id,
                        "rate": rate,
                        "samples": len(samples),
                        "pcm16_b64": base64.b64encode(pcm16).decode("ascii"),
                    }
                )

            page_texts: list[str] = []
            all_lines: list[dict[str, Any]] = []
            last_res: dict[str, Any] = {}
            for page_no, page_inputs in plans:
                if cancel_event.is_set() and page_no > 1:
                    # Cancelled between PDF pages: previous pages are kept, job ends cancelled.
                    last_res = {"status": "cancelled"}
                    break
                page_job_id = (
                    f"{job.id}-p{page_no:03d}" if page_count > 1 else job.id
                )
                # Load (if the process is not already loaded with this model/dir/params) and
                # run under the supervisor's per-engine lock. Engines read load-time params
                # (`threads`, bina `reader`/`single`, dpdfnet `mode`/`attenuation_limit_db`)
                # from the `load` message; the Supervisor reloads only when they change.
                res = await state.supervisor.load_and_run_job(
                    descriptor,
                    model_id,
                    resolved_model_dir,
                    job.params,
                    page_job_id,
                    page_inputs,
                    on_message=on_message,
                    on_audio_out=on_audio_out,
                    cancel_event=cancel_event,
                    load_params=load_params,
                )
                last_res = res
                if res["status"] == "done":
                    r = res.get("result") or {}
                    if "text" in r and r["text"]:
                        page_texts.append(r["text"])
                    for line in r.get("lines") or []:
                        line = dict(line)
                        line["page"] = page_no
                        all_lines.append(line)
                    job.partial_committed = "\n\n".join(page_texts)
                    publish({"event": "job://progress", "job_id": job.id, "page": page_no, "page_count": page_count})
                else:
                    break

            status = last_res.get("status")
            if page_count > 1:
                # Multi-page (PDF OCR): partial_committed holds the finished pages; the last
                # page may have been cancelled or failed, in which case its (empty) committed
                # text must not wipe the previous pages.
                job.partial_committed = "\n\n".join(page_texts)
                job.partial_provisional = ""
            else:
                job.partial_committed = last_res.get("committed", job.partial_committed)
                job.partial_provisional = last_res.get("provisional", "")
            if status == "done":
                last_result = last_res.get("result") or {}
                if page_count > 1:
                    job.result = {
                        "text": "\n\n".join(page_texts),
                        "segments": list(last_result.get("segments") or []),
                        "lines": all_lines,
                        "meta": {
                            **(last_result.get("meta") or {}),
                            "page_count": page_count,
                        },
                    }
                else:
                    job.result = last_result
                try:
                    # Encoding a long WAV is CPU work: keep it off the event loop.
                    await asyncio.to_thread(
                        _save_artifacts, state, job, descriptor, job.result or {}
                    )
                except DomainError as e:
                    log.error("could not store artifact for job %s: %s", job.id, e.message)
                    job.artifact_error = e.message
                # Status is set only after the artifact is stored, so a client that polls
                # GET /api/jobs/{id} until status == done always sees artifact_id (and text).
                job.status = JobStatus.DONE
            elif status == "cancelled":
                job.status = JobStatus.CANCELLED
            else:
                job.status = JobStatus.ERROR
                job.error_code = last_res.get("error_code")
                job.error_message = last_res.get("error_message")
            if last_res.get("fatal"):
                await state.supervisor.kill(job.engine_id)
    except DomainError as e:
        job.status = JobStatus.ERROR
        job.error_code = e.code
        job.error_message = e.message
        log.warning("job %s failed: %s: %s", job.id, e.code, e.message)
        if e.code == ErrorCode.TIMEOUT:
            # A timed-out engine may be stuck: kill it (the next job starts a fresh one).
            # A crashed engine is already closed and restarted once by the Supervisor.
            await state.supervisor.kill(job.engine_id)
    except Exception as e:  # noqa: BLE001
        job.status = JobStatus.ERROR
        job.error_code = ErrorCode.INTERNAL.value
        job.error_message = "internal error"
        log.exception("job %s crashed with unexpected error: %s", job.id, e)
    finally:
        if job_tmp is not None:
            shutil.rmtree(job_tmp, ignore_errors=True)
        job.finished_at = time.time()
        state.job_cancel.pop(job.id, None)
        publish({"event": "job://terminal", "job": public_job_dict(state, job)})


def start_job(
    state: AppState,
    engine_id: str,
    model_id: str | None,
    model_dir: str | None,
    params: dict[str, Any],
    inputs: list[dict[str, Any]],
    parent_id: str | None = None,
) -> Job:
    if engine_id not in state.engines:
        state.engines.get(engine_id)  # raises EngineNotFoundError
    descriptor = state.engines.get(engine_id)
    # Validate artifact references up front so the caller gets a synchronous 404.
    artifact_input_ids: list[str] = []
    for item in inputs:
        if item.get("upload_id") and not item.get("artifact_id"):
            state.uploads.get(str(item["upload_id"]))
        if item.get("artifact_id"):
            state.artifacts.get(str(item["artifact_id"]))
            artifact_input_ids.append(str(item["artifact_id"]))
    if parent_id is None and len(artifact_input_ids) == 1:
        # A job fed from a single Artifact is a derived artifact of it (PLAN §3.3).
        parent_id = artifact_input_ids[0]
    if parent_id is not None:
        state.artifacts.get(parent_id)
    job_id = new_job_id()
    resolved_model = model_id or state.models.default_model_id(descriptor)
    job = Job(
        id=job_id,
        engine_id=engine_id,
        model_id=resolved_model,
        params=effective_job_params(state, descriptor, resolved_model, params),
        parent_id=parent_id,
        engine_kind=descriptor.manifest.kind,
    )
    state.jobs[job_id] = job
    state.job_cancel[job_id] = asyncio.Event()
    _prune_old_jobs(state)
    task = asyncio.create_task(run_job_task(state, job, inputs, model_dir))
    state.job_tasks[job_id] = task

    def _cleanup(t: asyncio.Task) -> None:
        state.job_tasks.pop(job_id, None)

    task.add_done_callback(_cleanup)
    return job


MAX_RETAINED_JOBS = 200


def _prune_old_jobs(state: AppState) -> None:
    """Keep the in-memory job history bounded: drop the oldest terminal jobs past the cap."""
    excess = len(state.jobs) - MAX_RETAINED_JOBS
    if excess <= 0:
        return
    finished = [
        j
        for j in state.jobs.values()
        if j.status in (JobStatus.DONE, JobStatus.CANCELLED, JobStatus.ERROR)
        and state.job_tasks.get(j.id) is None
    ]
    finished.sort(key=lambda j: j.finished_at or j.created_at)
    for j in finished[:excess]:
        state.jobs.pop(j.id, None)


def cancel_job(state: AppState, job_id: str) -> Job:
    job = state.jobs.get(job_id)
    if job is None:
        raise DomainError(ErrorCode.INVALID_REQUEST, f"job `{job_id}` not found")
    ev = state.job_cancel.get(job_id)
    if ev is not None and job.status in (JobStatus.QUEUED, JobStatus.RUNNING):
        ev.set()
    return job


def artifact_accepts_target(descriptor: EngineDescriptor, artifact: Artifact) -> bool:
    """True when `descriptor` can accept `artifact` directly or after a general host conversion.

    - text -> engine accepts text
    - audio -> engine accepts audio
    - image -> engine accepts image
    - pdf -> engine accepts pdf, or accepts image (host renders pages at 200 DPI, §6.3)
    """
    accepted = required_accept_types(descriptor)
    if artifact.kind == ArtifactKind.TEXT:
        return "text" in accepted
    if artifact.kind == ArtifactKind.AUDIO:
        return "audio" in accepted
    if artifact.kind == ArtifactKind.IMAGE:
        return "image" in accepted
    if artifact.kind == ArtifactKind.PDF:
        return "pdf" in accepted or "image" in accepted
    return False


def check_artifact_target(descriptor: EngineDescriptor, artifact: Artifact) -> None:
    if not artifact.valid:
        raise DomainError(ErrorCode.INVALID_INPUT, f"artifact `{artifact.id}` has no file on disk")
    if not artifact_accepts_target(descriptor, artifact):
        raise DomainError(
            ErrorCode.INVALID_INPUT,
            f"engine `{descriptor.id}` does not accept artifact kind `{artifact.kind.value}`",
        )


def send_artifact_to_engine(
    state: AppState,
    artifact_id: str,
    engine_id: str,
    model_id: str | None = None,
    model_dir: str | None = None,
    params: dict[str, Any] | None = None,
) -> Job:
    """Use case SendArtifactTo: start a new job on `engine_id` with `artifact_id` as input."""
    artifact = state.artifacts.get(artifact_id)
    descriptor = state.engines.get(engine_id)
    check_artifact_target(descriptor, artifact)
    return start_job(
        state,
        engine_id,
        model_id,
        model_dir,
        params or {},
        [{"artifact_id": artifact.id}],
        parent_id=artifact.id,
    )
