# engine/api/routes/workflows.py
"""WorkflowDefinition 与固定版本运行实例只读/恢复 API。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from engine.api.auth import require, workspace_access
from engine.api.schemas import (
    WorkflowDefinitionDTO,
    WorkflowDefinitionListDTO,
    WorkflowRunDTO,
    WorkflowRunListDTO,
)
from engine.plugin_manager import registry
from engine.workflows.definition import WorkflowError, WorkflowRuntime

router = APIRouter()
runtime = WorkflowRuntime(registry)


def _tenant(request: Request) -> str:
    tenant = workspace_access(request)
    if not tenant:
        raise HTTPException(status_code=400, detail="请选择工作区")
    return tenant


@router.get("/api/workflows/definitions")
async def definitions(request: Request) -> WorkflowDefinitionListDTO:
    require(request, "changes.read")
    try:
        items = runtime.definitions(_tenant(request))
    except WorkflowError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return WorkflowDefinitionListDTO(
        items=[WorkflowDefinitionDTO(**item.to_dict()) for item in items], total=len(items)
    )


@router.get("/api/workflows/runs")
async def runs(request: Request) -> WorkflowRunListDTO:
    require(request, "changes.read")
    items = await runtime.store.list(_tenant(request))
    return WorkflowRunListDTO(
        items=[WorkflowRunDTO(**item.to_dict()) for item in items], total=len(items)
    )


@router.get("/api/workflows/runs/{run_id}")
async def get_run(run_id: str, request: Request) -> WorkflowRunDTO:
    require(request, "changes.read")
    run = await runtime.store.get(_tenant(request), run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Workflow Run 不存在")
    return WorkflowRunDTO(**run.to_dict())


@router.post("/api/workflows/runs/{run_id}/resume")
async def resume(run_id: str, request: Request) -> WorkflowRunDTO:
    require(request, "changes.approve")
    run = await runtime.resume(_tenant(request), run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Workflow Run 不存在")
    return WorkflowRunDTO(**run.to_dict())


__all__ = ["router"]
