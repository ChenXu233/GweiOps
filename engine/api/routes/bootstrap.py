# engine/api/routes/bootstrap.py
"""首屏统一读模型:身份、工作区、健康、功能与唯一下一步。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import select

from engine.api.auth import actor_of, auth_required, identity_of, workspace_access
from engine.api.routes.auth import me_dto
from engine.api.routes.console import _any_read, accessible_workspaces
from engine.api.routes.health import health_check
from engine.api.schemas import (
    BootstrapCurrentWorkspaceDTO,
    BootstrapDTO,
    BootstrapFeatureDTO,
    BootstrapInstanceDTO,
    BootstrapRecommendedActionDTO,
)
from engine.shared.config import config

router = APIRouter()

# 领域功能只由权限决定,不按部署名称拼功能。空权限项与 Bootstrap 自身同级。
_FEATURES = (
    ("issues", "议题", "/issues", "changes.read"),
    ("changes", "变更账本", "/changes", "changes.read"),
    # 事故 = 告警收进来之后发生了什么。页面与接口都在;不在这里点名的功能,
    # 侧边栏与命令面板都按 features 过滤,那一栏就永远看不到。
    ("incidents", "事故", "/incidents", "changes.read"),
    # 交给 AI 的落点:计划与只读检查对看得见账的人开放;放行是 changes.approve
    ("runs", "交给 AI", "/runs", "changes.read"),
    ("setup", "开通向导", "/setup", "settings.read"),
    ("repos", "仓库", "/repos", "settings.read"),
    # 只读服务器清单不额外要一条权限:看得见账的人看得见自己机器上的运行资源。
    # 在服务器上跑命令是另一条(`servers.terminal`),它不出现在这张功能表里 ——
    # 一个页面不该因为"服务器可见"就顺带把终端也打开。
    ("servers", "服务器", "/servers", "changes.read"),
    ("signals", "信号源", "/signals", "settings.read"),
    ("marketplace", "插件", "/marketplace", "plugins.read"),
    ("mcp", "MCP 接入", "/mcp", "keys.read"),
    ("workspaces", "工作区管理", "/workspaces", ""),
    ("observability", "指标观测", "/observability", "plugins.read"),
    ("team", "成员", "/team", "users.read"),
    ("settings", "设置", "/settings", "settings.read"),
)


def _scoped_permissions(actor) -> list[str]:
    return sorted(
        f"{permission}@{scope}"
        for permission, scopes in (getattr(actor, "scoped_permissions", {}) or {}).items()
        for scope in scopes
    )


def _can(request: Request, permission: str) -> bool:
    if not auth_required():
        return True
    actor = actor_of(request)
    if actor is None:
        return False
    from engine.auth.keys import is_scoped

    if not is_scoped(actor):
        return actor.can_write or permission.endswith(".read")
    return actor.has(permission)


def _visible_features(request: Request) -> list[BootstrapFeatureDTO]:
    return [
        BootstrapFeatureDTO(key=key, label=label, route=route)
        for key, label, route, permission in _FEATURES
        if not permission or _can(request, permission)
    ]


async def _actor_payload(request: Request, current: str) -> dict[str, Any]:
    identity = identity_of(request)
    if identity is not None and identity.person_id:
        payload = await me_dto(identity.person_id, current)
        payload["authenticated"] = True
        return payload
    actor = actor_of(request)
    return {
        "authenticated": actor is not None or not auth_required(),
        "display_name": actor.name if actor else "本地调用",
        "workspace": current,
        "person_id": "",
        "permissions": sorted(getattr(actor, "permissions", ()) or ()),
        "scoped_permissions": _scoped_permissions(actor),
        "roles": [],
        "workspaces": [],
        "is_sub_user": False,
    }


def _recommended(
    current: str,
    setup: dict[str, Any] | None,
    request: Request,
    goal_action: dict[str, str] | None = None,
) -> BootstrapRecommendedActionDTO:
    if goal_action:
        return BootstrapRecommendedActionDTO(**goal_action)
    if not current:
        return BootstrapRecommendedActionDTO(
            key="workspace", label="选择或创建工作区", route="/workspaces", reason="先确定数据边界"
        )
    if setup:
        incomplete = next((step for step in setup.get("steps", []) if not step.get("done")), None)
        if incomplete is None:
            return BootstrapRecommendedActionDTO(
                key="issues", label="查看议题", route="/issues", reason="首次工作流已验证"
            )
        key = str(incomplete.get("key") or "")
        route = {
            "workspace": "/workspaces",
            "source": "/signals",
            "repo": "/repos",
            "first-workflow": "/issues",
        }.get(key, "/workspaces")
        return BootstrapRecommendedActionDTO(
            key=key or "setup",
            label=str(incomplete.get("title") or "继续开通"),
            route=route,
            reason=str(incomplete.get("next") or ""),
        )
    fallback = _visible_features(request)
    picked = next((item for item in fallback if item.key == "issues"), fallback[0])
    return BootstrapRecommendedActionDTO(
        key=picked.key,
        label=picked.label,
        route=picked.route,
        reason="当前工作区的开通进度需要 settings.read 才能读取",
    )


@router.get("/api/bootstrap", response_model=BootstrapDTO)
async def bootstrap(request: Request) -> BootstrapDTO:
    """一次返回首屏元数据;各部署形态共用同一领域能力与权限判定。"""
    _any_read(request)
    from engine.db import connecting
    from engine.db.models import Tenant
    from engine.projects.onboarding import onboarding_status

    listing = await accessible_workspaces(request, all_accessible=True)
    current = listing.current or workspace_access(request) or ""
    actor = await _actor_payload(request, current)
    setup: dict[str, Any] | None = None
    setup_error = ""
    if current and _can(request, "settings.read"):
        async with connecting(current) as session:
            tenant_id = await session.scalar(select(Tenant.id).where(Tenant.slug == current))
            if tenant_id is not None:
                setup = await onboarding_status(session, tenant_id, settings=config.settings)
    elif current:
        setup_error = "缺少权限 settings.read"
    goal_action = None
    if current and _can(request, "settings.read"):
        from engine.goals.service import recommended_goal_action

        goal_action = await recommended_goal_action(request, current)
    health = await health_check()
    return BootstrapDTO(
        actor=actor,
        instance=BootstrapInstanceDTO(status=health.status, version=health.version),
        workspaces=listing,
        workspace=BootstrapCurrentWorkspaceDTO(
            slug=current,
            resource_scopes=_scoped_permissions(actor_of(request)),
            setup=setup,
            setup_error=setup_error,
        ),
        features=_visible_features(request),
        recommended_action=_recommended(current, setup, request, goal_action),
    )


__all__ = ["router"]
