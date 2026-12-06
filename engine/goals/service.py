# engine/goals/service.py
"""把 SetupPlan 接到当前工作区事实与插件清单。"""

from __future__ import annotations

from typing import Any

from fastapi import Request
from sqlalchemy import func, select

from engine.api.auth import actor_of
from engine.db import async_session_factory
from engine.db.models import Incident, Issue, Project, Tenant
from engine.plugin_manager import registry
from engine.shared.config import config

from .planner import GoalPlanner, SetupError, parse_goal


class WorkspaceSetupFacts:
    def __init__(self, request: Request, tenant: str, repos: int, issues: int):
        self.request = request
        self.tenant = tenant
        self.repos = repos
        self.issues = issues

    def check(self, kind: str, tenant: str, declaration: dict[str, Any]) -> bool | None:
        if kind == "always":
            return bool(declaration.get("value", True))
        if kind == "repo_connected":
            return self.repos > 0
        if kind == "issues_synced":
            return self.issues > 0
        if kind == "actor_permission":
            permission = str(declaration.get("permission") or "")
            return self.has_permission(permission, tenant) if permission else None
        if kind == "pr_verified":
            evidence = self.request.scope.get("setup_verification") or {}
            pull = evidence.get("pr") or {}
            if not pull.get("created"):
                declaration["pending_reason"] = "还没有 PR;先完成真实 Issue 试跑与检查"
            elif evidence.get("status") != "passed":
                declaration["pending_reason"] = "PR 已创建,代码未验证"
            return bool(pull.get("created")) and evidence.get("status") == "passed"
        if kind == "scope_configured":
            scope = str(declaration.get("scope") or "")
            if not scope:
                return None
            values = config.get_scope_config(scope, tenant)
            required = [str(item) for item in declaration.get("required") or []]
            if any(values.get(name) in (None, "") for name in required):
                return False
            return not config.validate_scope(scope, tenant)
        return None

    def has_permission(self, permission: str, tenant: str) -> bool:
        actor = actor_of(self.request)
        return actor is None or actor.allows(permission)


async def tenant_context(request: Request, slug: str) -> tuple[Tenant, int, int]:
    async with async_session_factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.slug == slug))
        if tenant is None:
            raise LookupError("工作区不存在")
        repos = int(
            await session.scalar(
                select(func.count()).select_from(Project).where(
                    Project.tenant_id == tenant.id, Project.parent_id.is_not(None)
                )
            )
            or 0
        )
        issues = int(
            await session.scalar(
                select(func.count()).select_from(Issue).join(Project).where(
                    Project.tenant_id == tenant.id
                )
            )
            or 0
        )
        latest = await session.scalar(
            select(Incident)
            # 事故按租户 slug 落库(incidents.tenant),不是 tenant_id:拿 id 比较会
            # AttributeError,首屏 /api/bootstrap 直接 500。
            .where(Incident.tenant == tenant.slug)
            .order_by(Incident.started_at.desc())
            .limit(1)
        )
        request.scope["setup_verification"] = dict(latest.verification or {}) if latest else {}
        return tenant, repos, issues


def planners(request: Request, tenant: str, repos: int, issues: int):
    facts = WorkspaceSetupFacts(request, tenant, repos, issues)
    for state in registry.states(tenant=tenant):
        if not state.enabled or not state.manifest.setup:
            continue
        yield state.manifest.name, GoalPlanner(parse_goal(state.manifest), facts)


async def recommended_goal_action(request: Request, tenant: str) -> dict[str, str] | None:
    if not tenant:
        return None
    if not any(
        state.enabled and state.manifest.setup for state in registry.states(tenant=tenant)
    ):
        return None
    try:
        _tenant, repos, issues = await tenant_context(request, tenant)
    except LookupError:
        return None
    candidates = []
    for _name, planner in planners(request, tenant, repos, issues):
        plan = planner.plan(tenant)
        action = plan.get("recommended_action")
        if action:
            candidates.append((plan["goal"], action))
    return sorted(candidates, key=lambda item: item[0])[0][1] if candidates else None


__all__ = [
    "SetupError",
    "WorkspaceSetupFacts",
    "planners",
    "recommended_goal_action",
    "tenant_context",
]
