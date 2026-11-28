# engine/api/routes/resources.py
"""通用资源只读与维护 API;项目/仓库是该模型的兼容资源类型。"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select

from engine.api.auth import require, workspace_access
from engine.api.schemas import (
    InventoryRequestDTO,
    InventoryResultDTO,
    ResourceCreateDTO,
    ResourceListDTO,
    ResourceNodeDTO,
    ResourceRelationCreateDTO,
)
from engine.db import async_session_factory
from engine.db.models import Tenant
from engine.plugin_manager import registry
from engine.resources import (
    ResourceError,
    apply_inventory,
    mark_inventory_stale,
    create_resource,
    get_resource,
    link_resources,
    list_resources,
    relations_for,
    to_dict,
)

router = APIRouter()


async def _tenant(request: Request) -> Tenant:
    scope = workspace_access(request)
    if not scope:
        raise HTTPException(status_code=400, detail="请选择工作区")
    async with async_session_factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.slug == scope))
        if tenant is None:
            raise HTTPException(status_code=404, detail="工作区不存在")
        return tenant


def _ensure_fresh(resource, action: str) -> None:
    """过期清单不能当写入目标:它是上一次采集的事实,不是现在的世界。"""
    attributes = dict(getattr(resource, "attributes", None) or {})
    if attributes.get("stale") or str(attributes.get("health") or "") == "stale":
        reason = attributes.get("stale_reason") or "断连或未再出现"
        raise HTTPException(
            status_code=409,
            detail=f"{resource.slug} 的清单已过期({reason}),不能对它{action};先重新采集",
        )


async def _payload(session, tenant_id, resource) -> ResourceNodeDTO:
    relations = await relations_for(session, tenant_id, [resource.id])
    return ResourceNodeDTO(**to_dict(resource, relations))


@router.get("/api/resources")
async def list_all(request: Request, kind: str = "") -> ResourceListDTO:
    require(request, "changes.read")
    tenant = await _tenant(request)
    async with async_session_factory() as session:
        resources = await list_resources(session, tenant.id, kind=kind)
        relations = await relations_for(session, tenant.id, [item.id for item in resources])
        by_resource: dict[uuid.UUID, list] = {}
        for relation in relations:
            by_resource.setdefault(relation.from_resource_id, []).append(relation)
            by_resource.setdefault(relation.to_resource_id, []).append(relation)
        items = [
            ResourceNodeDTO(**to_dict(resource, by_resource.get(resource.id, [])))
            for resource in resources
        ]
    return ResourceListDTO(items=items, total=len(items))


@router.post("/api/resources/discovery")
async def discover_inventory(body: InventoryRequestDTO, request: Request) -> InventoryResultDTO:
    if body.scope != "inventory-ssh":
        raise HTTPException(status_code=422, detail="只支持 inventory-ssh 只读发现")
    tenant = await _tenant(request)
    require(request, "changes.approve")
    try:
        result = await registry.run_capability(
            "inventory.read", {"scope": body.scope}, tenant=tenant.slug, binding="local"
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"只读发现不可用:{type(exc).__name__}: {exc}") from exc
    resources = []
    async with async_session_factory() as session:
        try:
            for inventory in result.get("inventories") or []:
                resources.extend(await apply_inventory(session, tenant.id, inventory))
            for error in result.get("errors") or []:
                await mark_inventory_stale(
                    session,
                    tenant.id,
                    scope=str(error.get("scope") or body.scope),
                    target=str(error.get("target") or ""),
                    reason=str(error.get("error") or "连接失败"),
                )
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        relations = await relations_for(session, tenant.id, [item.id for item in resources])
    by_resource: dict[uuid.UUID, list] = {}
    for relation in relations:
        by_resource.setdefault(relation.from_resource_id, []).append(relation)
        by_resource.setdefault(relation.to_resource_id, []).append(relation)
    return InventoryResultDTO(
        items=[
            ResourceNodeDTO(**to_dict(resource, by_resource.get(resource.id, [])))
            for resource in resources
        ],
        total=len(resources),
        errors=result.get("errors") or [],
    )


@router.get("/api/resources/{resource_id}")
async def get_one(resource_id: str, request: Request) -> ResourceNodeDTO:
    require(request, "changes.read")
    tenant = await _tenant(request)
    try:
        wanted = uuid.UUID(resource_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="资源不存在") from None
    async with async_session_factory() as session:
        resource = await get_resource(session, tenant.id, wanted)
        if resource is None:
            raise HTTPException(status_code=404, detail="资源不存在")
        return await _payload(session, tenant.id, resource)


@router.post("/api/resources")
async def create(body: ResourceCreateDTO, request: Request) -> ResourceNodeDTO:
    tenant = await _tenant(request)
    parent = None
    async with async_session_factory() as session:
        if body.parent_id:
            try:
                parent = await get_resource(session, tenant.id, uuid.UUID(body.parent_id))
            except ValueError:
                parent = None
            if parent is None:
                raise HTTPException(status_code=404, detail="父资源不存在或不在当前工作区")
        if parent is not None:
            _ensure_fresh(parent, "挂子资源")
        repo, project = body.slug, (parent.slug if parent else "")
        require(request, "changes.approve", repo, project)
        try:
            resource = await create_resource(
                session,
                tenant_id=tenant.id,
                kind=body.kind,
                key=body.key,
                slug=body.slug,
                name=body.name,
                attributes=body.attributes,
            )
            if parent is not None:
                await link_resources(
                    session,
                    tenant_id=tenant.id,
                    from_resource_id=parent.id,
                    to_resource_id=resource.id,
                    kind=body.relation_kind,
                )
            await session.commit()
        except ResourceError as exc:
            await session.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return await _payload(session, tenant.id, resource)


@router.post("/api/resources/{resource_id}/relations")
async def relate(resource_id: str, body: ResourceRelationCreateDTO, request: Request) -> ResourceNodeDTO:
    tenant = await _tenant(request)
    try:
        source_id = uuid.UUID(resource_id)
        target_id = uuid.UUID(body.to_resource_id)
    except ValueError:
        raise HTTPException(status_code=422, detail="资源 id 必须是 UUID") from None
    async with async_session_factory() as session:
        source = await get_resource(session, tenant.id, source_id)
        target = await get_resource(session, tenant.id, target_id)
        if source is None or target is None:
            raise HTTPException(status_code=404, detail="关系两端必须都在当前工作区")
        _ensure_fresh(source, "加关系")
        require(request, "changes.approve", source.slug, "")
        try:
            await link_resources(
                session,
                tenant_id=tenant.id,
                from_resource_id=source.id,
                to_resource_id=target.id,
                kind=body.kind,
                attributes=body.attributes,
            )
            await session.commit()
        except ResourceError as exc:
            await session.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return await _payload(session, tenant.id, source)


__all__ = ["router"]
