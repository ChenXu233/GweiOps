# engine/api/routes/ai_runs.py
"""AI Run 编排 API;所有执行仍由控制台会话与 run_tool 收口。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from engine.ai.runs import AIRunStore, control_run, create_run, execute_run
from engine.api.auth import actor_of, require, workspace_access
from engine.api.schemas import AIRunCreateDTO, AIRunDTO, AIRunListDTO
from engine.plugin_manager import registry

router = APIRouter()
runs = AIRunStore()


def _tenant(request: Request) -> str:
    tenant = workspace_access(request)
    if not tenant:
        raise HTTPException(status_code=400, detail="请选择工作区")
    return tenant


async def _owned(run_id: str, request: Request):
    tenant = _tenant(request)
    run = await runs.get(tenant, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="AI Run 不存在")
    actor = actor_of(request)
    if actor is not None and run.actor and run.actor != actor.name:
        raise HTTPException(status_code=403, detail="这个 AI Run 不属于当前身份")
    return run, actor


def _dto(run) -> AIRunDTO:
    return AIRunDTO(**run.to_dict())


@router.get("/api/ai/runs")
async def list_runs(request: Request) -> AIRunListDTO:
    require(request, "changes.read")
    items = await runs.list(_tenant(request))
    return AIRunListDTO(items=[_dto(run) for run in items], total=len(items))


@router.post("/api/ai/runs")
async def create(body: AIRunCreateDTO, request: Request) -> AIRunDTO:
    require(request, "changes.read")
    raw_steps = (
        [step.model_dump() for step in body.steps] if body.steps else None
    )
    try:
        run = await create_run(
            actor=actor_of(request),
            tenant=_tenant(request),
            goal=body.goal,
            raw_steps=raw_steps,
            store=runs,
            registry=registry,
            binding=body.binding,
            permissions=body.permissions,
            bindings=body.bindings,
            tools=body.tools,
            model=body.model,
        )
        return _dto(run)
    except LookupError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"AI 计划能力不可用:{exc};仍可提交结构化 steps 手动执行",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/api/ai/runs/{run_id}")
async def get_run(run_id: str, request: Request) -> AIRunDTO:
    require(request, "changes.read")
    run, _actor = await _owned(run_id, request)
    return _dto(run)


@router.post("/api/ai/runs/{run_id}/execute")
async def execute(run_id: str, request: Request) -> AIRunDTO:
    require(request, "changes.read")
    run, actor = await _owned(run_id, request)
    try:
        return _dto(await execute_run(run, actor=actor, store=runs, registry=registry))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/api/ai/runs/{run_id}/pause")
async def pause(run_id: str, request: Request) -> AIRunDTO:
    require(request, "changes.read")
    run, _actor = await _owned(run_id, request)
    try:
        return _dto(await control_run(run, "pause", runs))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/api/ai/runs/{run_id}/stop")
async def stop(run_id: str, request: Request) -> AIRunDTO:
    require(request, "changes.read")
    run, _actor = await _owned(run_id, request)
    try:
        return _dto(await control_run(run, "stop", runs))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/api/ai/runs/{run_id}/resume")
async def resume(run_id: str, request: Request) -> AIRunDTO:
    require(request, "changes.read")
    run, _actor = await _owned(run_id, request)
    try:
        return _dto(await control_run(run, "resume", runs))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


__all__ = ["router"]
