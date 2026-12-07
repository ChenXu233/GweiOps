# engine/api/routes/goals.py
"""Goal/SetupPlan 与管理员协作请求。"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, Request

from engine.api.auth import require, workspace_access
from engine.api.schemas import AdminRequestDTO, AdminRequestListDTO, SetupGoalDTO, SetupPlanDTO
from engine.db import async_session_factory
from engine.goals.planner import SetupError
from engine.goals.requests import (
    complete_admin_request,
    create_admin_request,
    list_admin_requests,
    to_dict,
)
from engine.goals.service import planners, tenant_context

router = APIRouter()


async def _goal(goal: str, request: Request):
    slug = workspace_access(request)
    if not slug:
        raise HTTPException(status_code=400, detail="请选择工作区")
    try:
        tenant, repos, issues = await tenant_context(request, slug)
        for _name, planner in planners(request, slug, repos, issues):
            if planner.goal.id == goal:
                return planner, tenant
    except SetupError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    raise HTTPException(status_code=404, detail="没有找到这个 Goal 的启用插件")


async def _step(goal: str, step_id: str, request: Request):
    planner, tenant = await _goal(goal, request)
    step = next((item for item in planner.goal.steps if item.id == step_id), None)
    if step is None:
        raise HTTPException(status_code=404, detail="Setup step 不存在")
    return planner, tenant, step


@router.get("/api/goals")
async def list_goals(request: Request) -> list[SetupGoalDTO]:
    """当前工作区里由启用插件声明的 Goal。

    页面没有显式指定 Goal 时按这里的第一条读计划;清单顺序来自注册表,
    与 `_goal` 的解析顺序一致。
    """
    require(request, "settings.read")
    slug = workspace_access(request)
    if not slug:
        raise HTTPException(status_code=400, detail="请选择工作区")
    try:
        _tenant, repos, issues = await tenant_context(request, slug)
        found: dict[str, SetupGoalDTO] = {}
        for _name, planner in planners(request, slug, repos, issues):
            found.setdefault(
                planner.goal.id,
                SetupGoalDTO(goal=planner.goal.id, title=planner.goal.title),
            )
        return list(found.values())
    except SetupError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/api/goals/requests")
async def requests(request: Request, status: str = "") -> AdminRequestListDTO:
    require(request, "settings.read")
    slug = workspace_access(request)
    tenant, _repos, _issues = await tenant_context(request, slug or "")
    async with async_session_factory() as session:
        rows = await list_admin_requests(session, tenant.id, status=status)
    return AdminRequestListDTO(
        items=[AdminRequestDTO(**to_dict(row)) for row in rows], total=len(rows)
    )


@router.post("/api/goals/requests/{request_id}/complete")
async def complete_request(request_id: str, request: Request) -> AdminRequestDTO:
    require(request, "changes.approve")
    slug = workspace_access(request)
    tenant, _repos, _issues = await tenant_context(request, slug or "")
    try:
        wanted = uuid.UUID(request_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="管理员请求不存在") from None
    async with async_session_factory() as session:
        row = await complete_admin_request(session, tenant.id, wanted)
        if row is None:
            raise HTTPException(status_code=404, detail="管理员请求不存在或已处理")
        await session.commit()
        return AdminRequestDTO(**to_dict(row))


@router.get("/api/goals/{goal}/plan")
async def plan(goal: str, request: Request) -> SetupPlanDTO:
    require(request, "settings.read")
    planner, _tenant = await _goal(goal, request)
    slug = workspace_access(request) or ""
    return SetupPlanDTO(**planner.plan(slug))


@router.post("/api/goals/{goal}/steps/{step_id}/recheck")
async def recheck(goal: str, step_id: str, request: Request) -> SetupPlanDTO:
    require(request, "settings.read")
    planner, _tenant = await _goal(goal, request)
    slug = workspace_access(request) or ""
    try:
        return SetupPlanDTO(**planner.recheck(slug, step_id))
    except SetupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/goals/{goal}/steps/{step_id}/admin-requests", status_code=202)
async def request_admin(goal: str, step_id: str, request: Request) -> AdminRequestDTO:
    require(request, "settings.read")
    planner, tenant, step = await _step(goal, step_id, request)
    slug = workspace_access(request) or ""
    if not step.admin_permission:
        raise HTTPException(status_code=409, detail="这一步不需要管理员授权")
    if planner.facts.has_permission(step.admin_permission, slug):
        raise HTTPException(status_code=409, detail="当前身份已经具备所需权限")
    async with async_session_factory() as session:
        row, _created = await create_admin_request(
            session,
            tenant_id=tenant.id,
            goal=goal,
            step=step.id,
            permission=step.admin_permission,
            payload={"plugin": planner.goal.title, "reason": "SetupPlan 权限不足"},
        )
        await session.commit()
        return AdminRequestDTO(**to_dict(row))


__all__ = ["router"]
