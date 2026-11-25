# engine/resources/discovery.py
"""只读清单到通用资源模型:身份可更新,断连只标过期,不伪造新事实。"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from engine.db.models import Resource
from .store import create_resource, link_resources

SOURCE = "inventory-discovery"


def _scoped_attributes(item: dict[str, Any], inventory: dict[str, Any]) -> dict[str, Any]:
    return {
        **dict(item.get("attributes") or {}),
        "source": SOURCE,
        "scope": inventory["scope"],
        "target": inventory["target"],
        "server_external_id": inventory["server_external_id"],
        "collected_at": inventory["collected_at"],
    }


async def apply_inventory(
    session: AsyncSession, tenant_id: uuid.UUID, inventory: dict[str, Any]
) -> list[Resource]:
    mapped: dict[str, Resource] = {}
    for item in inventory["resources"]:
        kind, key = str(item["kind"]), str(item["key"])
        existing = await session.scalar(
            select(Resource).where(
                Resource.tenant_id == tenant_id,
                Resource.kind == kind,
                Resource.key == key,
            )
        )
        attributes = _scoped_attributes(item, inventory)
        if existing is None:
            attributes["automation_level"] = "L0"
            resource = await create_resource(
                session,
                tenant_id=tenant_id,
                kind=kind,
                key=key,
                slug=str(item["slug"]),
                name=str(item["name"]),
                attributes=attributes,
            )
        else:
            # 动态组新机器默认 L0,已有等级不因重新采集被悄悄抬高或降低。
            attributes["automation_level"] = (existing.attributes or {}).get("automation_level", "L0")
            existing.name = str(item["name"])
            existing.attributes = attributes
            existing.attributes.pop("stale", None)
            existing.attributes.pop("stale_reason", None)
            resource = existing
        mapped[resource.slug] = resource

    existing_rows = list(
        (
            await session.scalars(
                select(Resource).where(
                    Resource.tenant_id == tenant_id,
                    Resource.attributes["source"].as_string() == SOURCE,
                    Resource.attributes["scope"].as_string() == inventory["scope"],
                    Resource.attributes["target"].as_string() == inventory["target"],
                )
            )
        ).all()
    )
    for row in existing_rows:
        if row.slug in mapped:
            continue
        row.attributes = {
            **(row.attributes or {}),
            "health": "stale",
            "stale": True,
            "stale_reason": "本次采集未再出现",
        }

    for relation in inventory["relations"]:
        source = mapped.get(relation["from"])
        target = mapped.get(relation["to"])
        if source is not None and target is not None:
            await link_resources(
                session,
                tenant_id=tenant_id,
                from_resource_id=source.id,
                to_resource_id=target.id,
                kind=relation["kind"],
            )
    return list(mapped.values())


async def mark_inventory_stale(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    scope: str,
    target: str,
    reason: str,
) -> int:
    rows = list(
        (
            await session.scalars(
                select(Resource).where(
                    Resource.tenant_id == tenant_id,
                    Resource.attributes["source"].as_string() == SOURCE,
                    Resource.attributes["scope"].as_string() == scope,
                    Resource.attributes["target"].as_string() == target,
                )
            )
        ).all()
    )
    for row in rows:
        row.attributes = {
            **(row.attributes or {}),
            "health": "stale",
            "stale": True,
            "stale_reason": reason[:300],
        }
    return len(rows)


__all__ = ["SOURCE", "apply_inventory", "mark_inventory_stale"]
