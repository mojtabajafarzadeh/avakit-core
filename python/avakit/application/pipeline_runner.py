"""PipelineRunner: run a saved linear pipeline as a chain of jobs.

Each step runs as a normal avakit job on the engine matching the step's `kind` (either the
pinned `engine_id` or the first installed engine of that kind). The output Artifact of step N
is the input of step N+1 (`artifact_id`), so `parent_id` chains are created in the Library.
A failure in any step keeps the artifacts produced by earlier steps.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any

from ..domain.errors import DomainError, ErrorCode
from ..domain.job import JobStatus

log = logging.getLogger("avakit.pipelines")


def new_run_id() -> str:
    return uuid.uuid4().hex


def _first_installed_engine(state: Any, kind: str) -> Any:
    """Pick the first engine of `kind` (sorted by id) whose default model is installed.

    Falls back to the first engine of that kind that declares models (so the job reports
    `model_not_found` clearly), then to any engine of that kind when none declares models.
    """
    candidates = [d for d in state.engines.list() if d.manifest.kind == kind]
    if not candidates:
        raise DomainError(
            ErrorCode.ENGINE_NOT_FOUND, f"no engine of kind `{kind}` is installed"
        )
    # Installed models win over engines that declare no models (e.g. the reference echo
    # engine): previously a model-less engine shadowed a fully installed one.
    for d in candidates:
        if d.manifest.models:
            mid = d.manifest.default_model_id()
            if state.models.model_dir_if_installed(d, mid) is not None:
                return d
    with_models = [d for d in candidates if d.manifest.models]
    if with_models:
        return with_models[0]
    return candidates[0]


def resolve_step_engine(state: Any, step: dict[str, Any]) -> Any:
    if step.get("engine_id"):
        d = state.engines.get(step["engine_id"])
        if d.manifest.kind != step["kind"]:
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                f"engine `{d.id}` has kind `{d.manifest.kind}`, but the step needs `{step['kind']}`",
            )
        return d
    return _first_installed_engine(state, step["kind"])


async def run_pipeline(
    state: Any,
    pipeline: dict[str, Any],
    inputs: list[dict[str, Any]],
    model_dir: str | None = None,
) -> None:
    """Execute a pipeline; updates the run record in `state.pipeline_runs`."""
    run_id = pipeline["_run_id"]
    rec = state.pipeline_runs[run_id]
    publish = state.events.publish
    steps = pipeline["steps"]
    rec["status"] = "running"
    rec["started_at"] = time.time()
    try:
        step_inputs = list(inputs)
        parent_artifact_id: str | None = None
        for idx, step in enumerate(steps):
            step_rec: dict[str, Any] = {
                "index": idx,
                "kind": step["kind"],
                "engine_id": None,
                "model_id": step.get("model_id"),
                "job_id": None,
                "status": "pending",
                "artifact_id": None,
                "error_code": None,
                "error_message": None,
            }
            rec["steps"].append(step_rec)
            publish(
                {
                    "event": "pipeline://step",
                    "run_id": run_id,
                    "pipeline_id": rec.get("pipeline_id"),
                    "step": step_rec,
                }
            )
            if rec.get("cancel"):
                step_rec["status"] = "cancelled"
                rec["status"] = "cancelled"
                break
            try:
                descriptor = resolve_step_engine(state, step)
            except DomainError as e:
                step_rec["status"] = "error"
                step_rec["error_code"] = e.code
                step_rec["error_message"] = e.message
                rec["status"] = "error"
                rec["error_step"] = idx
                rec["error_code"] = e.code
                rec["error_message"] = e.message
                break
            step_rec["engine_id"] = descriptor.id
            params = dict(step.get("params") or {})
            from .job_runner import start_job

            job = start_job(
                state,
                descriptor.id,
                step.get("model_id"),
                model_dir,
                params,
                step_inputs,
                parent_id=parent_artifact_id,
            )
            step_rec["job_id"] = job.id
            step_rec["status"] = "running"
            step_rec["model_id"] = job.model_id
            rec["current_job_id"] = job.id
            publish(
                {
                    "event": "pipeline://step",
                    "run_id": run_id,
                    "pipeline_id": rec.get("pipeline_id"),
                    "step": step_rec,
                }
            )
            task = state.job_tasks.get(job.id)
            if task is not None:
                try:
                    await task
                except asyncio.CancelledError:
                    raise
            rec["job_ids"].append(job.id)
            step_rec["status"] = job.status.value
            step_rec["artifact_id"] = job.artifact_id
            step_rec["error_code"] = job.error_code
            step_rec["error_message"] = job.error_message
            step_rec["text"] = job.result.get("text") if job.result else None
            if job.status == JobStatus.DONE and job.artifact_id:
                rec["artifacts"].append(job.artifact_id)
                parent_artifact_id = job.artifact_id
                step_inputs = [{"artifact_id": job.artifact_id}]
                publish(
                    {
                        "event": "pipeline://step",
                        "run_id": run_id,
                        "pipeline_id": rec.get("pipeline_id"),
                        "step": step_rec,
                    }
                )
                continue
            if job.status == JobStatus.CANCELLED:
                rec["status"] = "cancelled"
                publish(
                    {
                        "event": "pipeline://step",
                        "run_id": run_id,
                        "pipeline_id": rec.get("pipeline_id"),
                        "step": step_rec,
                    }
                )
                break
            rec["status"] = "error"
            rec["error_step"] = idx
            rec["error_code"] = job.error_code or ErrorCode.INTERNAL.value
            rec["error_message"] = job.error_message or "step failed"
            publish(
                {
                    "event": "pipeline://step",
                    "run_id": run_id,
                    "pipeline_id": rec.get("pipeline_id"),
                    "step": step_rec,
                }
            )
            break
        else:
            rec["status"] = "done"
    except DomainError as e:
        rec["status"] = "error"
        rec["error_code"] = e.code
        rec["error_message"] = e.message
    except Exception as e:  # noqa: BLE001
        log.exception("pipeline run %s crashed: %s", run_id, e)
        rec["status"] = "error"
        rec["error_code"] = ErrorCode.INTERNAL.value
        rec["error_message"] = "internal error"
    finally:
        rec["finished_at"] = time.time()
        rec["current_job_id"] = None
        publish({"event": "pipeline://terminal", "run": pipeline_run_to_dict(rec)})


def pipeline_run_to_dict(rec: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in rec.items() if not k.startswith("_")}


def start_pipeline_run(
    state: Any,
    pipeline: dict[str, Any],
    inputs: list[dict[str, Any]],
    model_dir: str | None = None,
) -> dict[str, Any]:
    """Create a run record and start it as a background task."""
    run_id = new_run_id()
    rec: dict[str, Any] = {
        "run_id": run_id,
        "pipeline_id": pipeline["id"],
        "pipeline_name": pipeline["name"],
        "status": "queued",
        "steps": [],
        "job_ids": [],
        "artifacts": [],
        "started_at": None,
        "finished_at": None,
        "cancel": False,
        "current_job_id": None,
        "error_step": None,
        "error_code": None,
        "error_message": None,
    }
    state.pipeline_runs[run_id] = rec
    _prune_old_runs(state)
    state.events.publish(
        {"event": "pipeline://started", "run_id": run_id, "pipeline_id": pipeline["id"]}
    )
    pipeline_with_id = {**pipeline, "_run_id": run_id}
    task = asyncio.create_task(run_pipeline(state, pipeline_with_id, inputs, model_dir))
    state.pipeline_runs[run_id]["_task"] = task
    return rec


MAX_RETAINED_PIPELINE_RUNS = 50


def _prune_old_runs(state: Any) -> None:
    """Keep the in-memory pipeline run history bounded (oldest finished runs are dropped)."""
    excess = len(state.pipeline_runs) - MAX_RETAINED_PIPELINE_RUNS
    if excess <= 0:
        return
    finished = [
        r
        for r in state.pipeline_runs.values()
        if r.get("status") in ("done", "error", "cancelled")
    ]
    finished.sort(key=lambda r: r.get("finished_at") or r.get("started_at") or 0)
    for r in finished[:excess]:
        state.pipeline_runs.pop(r["run_id"], None)


def cancel_pipeline_run(state: Any, run_id: str) -> dict[str, Any]:
    rec = state.pipeline_runs.get(run_id)
    if rec is None:
        raise DomainError(ErrorCode.INVALID_REQUEST,
                          f"pipeline run `{run_id}` not found")
    rec["cancel"] = True
    jid = rec.get("current_job_id")
    if jid and jid in state.jobs:
        ev = state.job_cancel.get(jid)
        if ev is not None:
            ev.set()
    return rec
