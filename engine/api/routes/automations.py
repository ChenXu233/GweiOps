# engine/api/routes/automations.py
"""持续自动化:「以后自动执行」单独评审的落点。

提议不需要写权限 —— 一个人可以把「想让它以后自己做什么」写下来;批准是另一条
权限(`automation.manage`),而且批准那一刻重新核一遍:这些能力在这个部署里装没装、
批准者自己有没有对应的权限。AI 提得出建议,批不了自己提的那份。

撤销是终局。要恢复就重新提一份,于是"离开"与"回来"在事件流里各有一行,不会
被同一条记录的状态反复覆盖。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from engine.ai.automation import (
    MAX_ACTIONS_CEILING,
    MAX_WINDOW_HOURS,
    approve,
    default_store,
    pause,
    propose,
    revoke,
)
from engine.api.auth import actor_of, by_of, identity_of, require, workspace_access
from engine.api.schemas import AutomationCreateDTO, AutomationDTO, AutomationListDTO
from engine.plugin_manager import registry

router = APIRouter()


class AutomationReasonDTO(BaseModel):
    """批准 / 暂停 / 撤销时说明为什么。批准可以不给,暂停与撤销要写。"""

    reason: str = Field("", max_length=500)


def _tenant(request: Request) -> str:
    tenant = workspace_access(request)
    if not tenant:
        raise HTTPException(status_code=400, detail="请选择工作区")
    return tenant


def _dto(automation) -> AutomationDTO:
    return AutomationDTO(**automation.to_dict())


async def _audit(request: Request, action: str, automation, detail: dict) -> None:
    from engine.auth import audit

    await audit.record(
        action,
        identity=identity_of(request),
        target=automation.id,
        detail={"tenant": automation.tenant, **detail},
        ip=request.client.host if request.client else "",
    )


@router.get("/api/automations")
async def list_automations(request: Request) -> AutomationListDTO:
    require(request, "changes.read")
    items = await default_store().list(_tenant(request))
    return AutomationListDTO(items=[_dto(item) for item in items], total=len(items))


@router.post("/api/automations")
async def create_automation(body: AutomationCreateDTO, request: Request) -> AutomationDTO:
    """提一份。提议不等于放权:它落成 proposed,等一个够权限的人批准。"""
    require(request, "changes.read")
    try:
        automation = propose(
            tenant=_tenant(request),
            capabilities=body.capabilities,
            reason=body.reason,
            binding=body.binding,
            proposed_by=by_of(request, ""),
            origin_run=body.origin_run,
            max_actions=body.max_actions,
            window_hours=body.window_hours,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await default_store().save(automation)
    await _audit(request, "automation.propose", automation, {"capabilities": automation.capabilities})
    return _dto(automation)


@router.get("/api/automations/{automation_id}")
async def get_automation(automation_id: str, request: Request) -> AutomationDTO:
    require(request, "changes.read")
    automation = await default_store().get(_tenant(request), automation_id)
    if automation is None:
        raise HTTPException(status_code=404, detail="持续自动化不存在")
    return _dto(automation)


@router.post("/api/automations/{automation_id}/approve")
async def approve_automation(
    automation_id: str, request: Request, body: AutomationReasonDTO | None = None
) -> AutomationDTO:
    require(request, "automation.manage")
    store = default_store()
    automation = await store.get(_tenant(request), automation_id)
    if automation is None:
        raise HTTPException(status_code=404, detail="持续自动化不存在")
    try:
        approve(
            automation,
            actor=actor_of(request),
            registry=registry,
            approver=by_of(request, ""),
        )
    except ValueError as exc:
        status = 403 if str(exc).startswith("权限不足") else 409
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    await store.save(automation)
    await _audit(
        request,
        "automation.approve",
        automation,
        {"capabilities": automation.capabilities, "note": (body.reason if body else "")[:200]},
    )
    return _dto(automation)


@router.post("/api/automations/{automation_id}/pause")
async def pause_automation(
    automation_id: str, request: Request, body: AutomationReasonDTO | None = None
) -> AutomationDTO:
    require(request, "automation.manage")
    store = default_store()
    automation = await store.get(_tenant(request), automation_id)
    if automation is None:
        raise HTTPException(status_code=404, detail="持续自动化不存在")
    try:
        pause(automation, approver=by_of(request, ""))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await store.save(automation)
    await _audit(request, "automation.pause", automation, {"note": (body.reason if body else "")[:200]})
    return _dto(automation)


@router.post("/api/automations/{automation_id}/revoke")
async def revoke_automation(
    automation_id: str, request: Request, body: AutomationReasonDTO | None = None
) -> AutomationDTO:
    require(request, "automation.manage")
    store = default_store()
    automation = await store.get(_tenant(request), automation_id)
    if automation is None:
        raise HTTPException(status_code=404, detail="持续自动化不存在")
    try:
        revoke(automation, approver=by_of(request, ""))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await store.save(automation)
    await _audit(request, "automation.revoke", automation, {"note": (body.reason if body else "")[:200]})
    return _dto(automation)


__all__ = ["router", "MAX_ACTIONS_CEILING", "MAX_WINDOW_HOURS"]
