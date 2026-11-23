# engine/resources/store.py
"""资源身份、关系与 scoped-permission 兼容层。"""

from __future__ import annotations

import re
import uuid
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from engine.db.models import Resource, ResourceRelation

KIND = re.compile(r"^[a-z][a-z0-9_.-]{0,62}$")


class ResourceError(ValueError):
    pass


def _text(value: str, field: str, maximum: int = 255) -> str:
    result = str(value or "").strip()
    if not result or len(result) > maximum:
        raise ResourceError(f"{field} 必须是 1..{maximum} 个字符")
    return result


def _kind(value: str) -> str:
    result = _text(value, "kind", 63)
    if not KIND.fullmatch(result):
        raise ResourceError("kind 必须以小写字母开头,只含小写字母、数字、点、下划线或短横线")
    return result


async def create_resource(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    kind: str,
    key: str,
    slug: str,
    name: str,
    attributes: dict[str, Any] | None = None,
) -> Resource:
    kind = _kind(kind)
    key = _text(key, "key")
    slug = _text(slug, "slug")
    name = _text(name, "name")
    existing = await session.scalar(
        select(Resource).where(
            Resource.tenant_id == tenant_id,
            Resource.kind == kind,
            or_(Resource.key == key, Resource.slug == slug),
        )
    )
    if existing is not None:
        raise ResourceError(f"同一工作区已存在 {kind}:{key} 或同名 slug")
    resource = Resource(
        tenant_id=tenant_id,
        kind=kind,
        key=key,
        slug=slug,
        name=name,
        attributes=dict(attributes or {}),
    )
    session.add(resource)
    await session.flush()
    return resource


async def get_resource(
    session: AsyncSession, tenant_id: uuid.UUID, resource_id: uuid.UUID
) -> Resource | None:
    return await session.scalar(
        select(Resource).where(Resource.id == resource_id, Resource.tenant_id == tenant_id)
    )


async def list_resources(
    session: AsyncSession, tenant_id: uuid.UUID, *, kind: str = ""
) -> list[Resource]:
    stmt = select(Resource).where(Resource.tenant_id == tenant_id)
    if kind:
        stmt = stmt.where(Resource.kind == _kind(kind))
    return list((await session.scalars(stmt.order_by(Resource.kind, Resource.slug))).all())


async def link_resources(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    from_resource_id: uuid.UUID,
    to_resource_id: uuid.UUID,
    kind: str = "contains",
    attributes: dict[str, Any] | None = None,
) -> ResourceRelation:
    kind = _kind(kind)
    if from_resource_id == to_resource_id:
        raise ResourceError("资源不能关联到自己")
    source = await get_resource(session, tenant_id, from_resource_id)
    target = await get_resource(session, tenant_id, to_resource_id)
    if source is None or target is None:
        raise ResourceError("关系两端都必须是当前工作区可见的资源")
    existing = await session.scalar(
        select(ResourceRelation).where(
            ResourceRelation.from_resource_id == from_resource_id,
            ResourceRelation.to_resource_id == to_resource_id,
            ResourceRelation.kind == kind,
        )
    )
    if existing is not None:
        return existing
    relation = ResourceRelation(
        tenant_id=tenant_id,
        from_resource_id=from_resource_id,
        to_resource_id=to_resource_id,
        kind=kind,
        attributes=dict(attributes or {}),
    )
    session.add(relation)
    await session.flush()
    return relation


async def relations_for(
    session: AsyncSession, tenant_id: uuid.UUID, resource_ids: list[uuid.UUID]
) -> list[ResourceRelation]:
    if not resource_ids:
        return []
    rows = await session.scalars(
        select(ResourceRelation).where(
            ResourceRelation.tenant_id == tenant_id,
            or_(
                ResourceRelation.from_resource_id.in_(resource_ids),
                ResourceRelation.to_resource_id.in_(resource_ids),
            ),
        )
    )
    return list(rows.all())


def scope_chain(resource: Resource, parent: Resource | None = None) -> tuple[str, str]:
    """复用现有 repo/project scoped permission:资源 slug 与父资源 slug。"""
    return resource.slug, (parent.slug if parent is not None else "")


def to_dict(resource: Resource, relations: list[ResourceRelation] | None = None) -> dict[str, Any]:
    links = []
    for relation in relations or []:
        direction = "outgoing" if relation.from_resource_id == resource.id else "incoming"
        links.append(
            {
                "kind": relation.kind,
                "direction": direction,
                "resource_id": str(
                    relation.to_resource_id if direction == "outgoing" else relation.from_resource_id
                ),
                "attributes": dict(relation.attributes or {}),
            }
        )
    return {
        "id": str(resource.id),
        "kind": resource.kind,
        "key": resource.key,
        "slug": resource.slug,
        "name": resource.name,
        "attributes": dict(resource.attributes or {}),
        "created_at": resource.created_at.isoformat(),
        "relations": links,
    }


__all__ = [
    "ResourceError",
    "create_resource",
    "get_resource",
    "link_resources",
    "list_resources",
    "relations_for",
    "scope_chain",
    "to_dict",
]
