"""Pipeline endpoints (PLAN card 16): saved pipeline graphs and running them."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from ...application.pipeline_runner import (
    cancel_pipeline_run,
    pipeline_run_to_dict,
    start_pipeline_run,
)
from ...domain.errors import DomainError, ErrorCode
from ..schemas import PipelineInput, PipelineRunRequest, PipelineUpsertRequest
from ..state import AppState

router = APIRouter(prefix="/api", tags=["pipelines"])


def _resolve_inputs(inputs: list[PipelineInput]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in inputs:
        d = item.model_dump(exclude_none=True)
        out.append(d)
    return out


@router.get("/pipelines")
async def list_pipelines(request: Request):
    state: AppState = request.app.state.avakit
    return {"pipelines": state.pipelines.list()}


@router.post("/pipelines")
async def create_pipeline(req: PipelineUpsertRequest, request: Request):
    state: AppState = request.app.state.avakit
    if req.nodes is not None:
        p = state.pipelines.create(
            req.name,
            nodes=[n.model_dump() for n in req.nodes],
            edges=[e.model_dump() for e in (req.edges or [])],
            preset=req.preset,
        )
    elif req.steps is not None:
        p = state.pipelines.create(
            req.name, [s.model_dump() for s in req.steps], preset=req.preset
        )
    else:
        raise DomainError(ErrorCode.INVALID_REQUEST, "pipeline needs nodes or steps")
    return p


@router.get("/pipelines/{pipeline_id}")
async def get_pipeline(pipeline_id: str, request: Request):
    state: AppState = request.app.state.avakit
    return state.pipelines.get(pipeline_id)


@router.put("/pipelines/{pipeline_id}")
async def update_pipeline(pipeline_id: str, req: PipelineUpsertRequest, request: Request):
    state: AppState = request.app.state.avakit
    if req.nodes is not None:
        return state.pipelines.update(
            pipeline_id,
            req.name,
            nodes=[n.model_dump() for n in req.nodes],
            edges=[e.model_dump() for e in (req.edges or [])],
        )
    if req.steps is not None:
        return state.pipelines.update(
            pipeline_id, req.name, [s.model_dump() for s in req.steps]
        )
    return state.pipelines.update(pipeline_id, req.name)


@router.delete("/pipelines/{pipeline_id}")
async def delete_pipeline(pipeline_id: str, request: Request):
    state: AppState = request.app.state.avakit
    state.pipelines.delete(pipeline_id)
    return {"deleted": True, "id": pipeline_id}


@router.post("/pipelines/{pipeline_id}/run")
async def run_pipeline_endpoint(pipeline_id: str, req: PipelineRunRequest, request: Request):
    state: AppState = request.app.state.avakit
    p = state.pipelines.get(pipeline_id)
    inputs = _resolve_inputs(req.inputs)
    rec = start_pipeline_run(state, p, inputs, model_dir=req.model_dir)
    return pipeline_run_to_dict(rec)


@router.get("/pipeline-runs/{run_id}")
async def get_pipeline_run(run_id: str, request: Request):
    state: AppState = request.app.state.avakit
    rec = state.pipeline_runs.get(run_id)
    if rec is None:
        from ...domain.errors import DomainError, ErrorCode

        raise DomainError(ErrorCode.NOT_FOUND, f"pipeline run `{run_id}` not found")
    return pipeline_run_to_dict(rec)


@router.post("/pipeline-runs/{run_id}/cancel")
async def cancel_pipeline_run_endpoint(run_id: str, request: Request):
    state: AppState = request.app.state.avakit
    rec = cancel_pipeline_run(state, run_id)
    return pipeline_run_to_dict(rec)
