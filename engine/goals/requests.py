# engine/goals/requests.py
"""权限不足时生成可追踪的管理员协作请求。"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from engine.db.models import AdminRequest


async def create_admin_request(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    goal: str,
    step: str,
    permission: str,
    payload: dict[str, Any] | None = None,
) -> tuple[AdminRequest, bool]:
    existing = await session.scalar(
        select(AdminRequest).where(
            AdminRequest.tenant_id == tenant_id,
            AdminRequest.goal == goal,
            AdminRequest.step == step,
            AdminRequest.permission == permission,
            AdminRequest.status == "pending",
        )
    )
    if existing is not None:
        return existing, False
    request = AdminRequest(
        tenant_id=tenant_id,
        goal=goal,
        step=step,
        permission=permission,
        status="pending",
        payload=dict(payload or {}),
    )
    session.add(request)
    await session.flush()
    return request, True


async def list_admin_requests(
    session: AsyncSession, tenant_id: uuid.UUID, *, status: str = ""
) -> list[AdminRequest]:
    stmt = select(AdminRequest).where(AdminRequest.tenant_id == tenant_id)
    if status:
        stmt = stmt.where(AdminRequest.status == status)
    return list((await session.scalars(stmt.order_by(AdminRequest.created_at.desc()))).all())


async def complete_admin_request(
    session: AsyncSession, tenant_id: uuid.UUID, request_id: uuid.UUID
) -> AdminRequest | None:
    request = await session.scalar(
        select(AdminRequest).where(
            AdminRequest.id == request_id, AdminRequest.tenant_id == tenant_id
        )
    )
    if request is None or request.status != "pending":
        return None
    request.status = "completed"
    request.updated_at = datetime.now(timezone.utc)
    await session.flush()
    return request


def to_dict(request: AdminRequest) -> dict[str, Any]:
    return {
        "id": str(request.id),
        "goal": request.goal,
        "step": request.step,
        "permission": request.permission,
        "status": request.status,
        "payload": dict(request.payload or {}),
        "created_at": request.created_at.isoformat(),
        "updated_at": request.updated_at.isoformat(),
    }


__all__ = ["complete_admin_request", "create_admin_request", "list_admin_requests", "to_dict"]
