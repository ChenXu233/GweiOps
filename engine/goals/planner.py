# engine/goals/planner.py
"""Manifest setup → 可重查的 Goal/SetupPlan。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from engine.plugin_manager.manifest import Manifest

CHECK_KINDS = {
    "always", "scope_configured", "repo_connected", "issues_synced", "actor_permission", "pr_verified",
}


class SetupError(ValueError):
    pass


class SetupFacts(Protocol):
    def check(self, kind: str, tenant: str, declaration: dict[str, Any]) -> bool | None: ...

    def has_permission(self, permission: str, tenant: str) -> bool: ...


@dataclass(frozen=True)
class SetupStep:
    id: str
    title: str
    form: dict[str, Any]
    check: dict[str, Any]
    requires: tuple[str, ...] = ()
    admin_permission: str = ""
    action: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SetupGoal:
    id: str
    title: str
    steps: tuple[SetupStep, ...]


def parse_goal(manifest: Manifest) -> SetupGoal:
    raw = manifest.setup
    if not isinstance(raw, dict) or not raw:
        raise SetupError(f"{manifest.name}: 没有 setup 声明")
    goal_id = str(raw.get("goal") or "").strip()
    title = str(raw.get("title") or goal_id).strip()
    raw_steps = raw.get("steps")
    if not goal_id or not isinstance(raw_steps, list) or not raw_steps:
        raise SetupError(f"{manifest.name}: setup.goal 与非空 steps 必填")
    steps: list[SetupStep] = []
    seen: set[str] = set()
    for item in raw_steps:
        if not isinstance(item, dict):
            raise SetupError(f"{manifest.name}: setup.steps 项必须是映射")
        step_id = str(item.get("id") or "").strip()
        # 不能复用 goal 的 title 变量:循环走完会把目标标题覆盖成最后一步的标题。
        step_title = str(item.get("title") or "").strip()
        form = item.get("form") or {}
        check = item.get("check") or {}
        requires = item.get("requires") or []
        admin_permission = str(item.get("admin_permission") or "").strip()
        action = item.get("action") or {}
        if not step_id or step_id in seen or not step_title:
            raise SetupError(f"{manifest.name}: step id 必须唯一且 title 必填")
        if not isinstance(form, dict) or not isinstance(check, dict):
            raise SetupError(f"{manifest.name}: step {step_id} 的 form/check 必须是映射")
        kind = str(check.get("kind") or "")
        if kind not in CHECK_KINDS:
            raise SetupError(f"{manifest.name}: step {step_id} 使用未知检查 {kind}")
        if not isinstance(requires, list) or any(not isinstance(value, str) for value in requires):
            raise SetupError(f"{manifest.name}: step {step_id} 的 requires 必须是字符串列表")
        if not isinstance(action, dict):
            raise SetupError(f"{manifest.name}: step {step_id} 的 action 必须是映射")
        seen.add(step_id)
        steps.append(
            SetupStep(
                id=step_id,
                title=step_title,
                form=dict(form),
                check=dict(check),
                requires=tuple(requires),
                admin_permission=admin_permission,
                action=dict(action),
            )
        )
    ids = {step.id for step in steps}
    for step in steps:
        missing = set(step.requires) - ids
        if missing:
            raise SetupError(f"{manifest.name}: step {step.id} 依赖不存在 {sorted(missing)}")
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(step_id: str) -> None:
        if step_id in visiting:
            raise SetupError(f"{manifest.name}: setup.steps 存在循环依赖")
        if step_id in visited:
            return
        visiting.add(step_id)
        step = next(item for item in steps if item.id == step_id)
        for parent in step.requires:
            visit(parent)
        visiting.remove(step_id)
        visited.add(step_id)

    for step in steps:
        visit(step.id)
    return SetupGoal(id=goal_id, title=title, steps=tuple(steps))


class GoalPlanner:
    _shared_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}

    def __init__(self, goal: SetupGoal, facts: SetupFacts, *, max_age_s: int = 300):
        self.goal = goal
        self.facts = facts
        self.max_age_s = max_age_s

    def plan(self, tenant: str, *, refresh: bool = False) -> dict[str, Any]:
        now = time.time()
        cache_key = (self.goal.id, tenant)
        cached = self._shared_cache.get(cache_key)
        if cached and not refresh:
            checked, plan = cached
            if now - checked > self.max_age_s:
                return {**plan, "stale": True}
            return plan
        steps = []
        recommended: dict[str, str] | None = None
        for step in self.goal.steps:
            result = self.facts.check(step.check["kind"], tenant, step.check)
            permitted = (
                self.facts.has_permission(step.admin_permission, tenant)
                if step.admin_permission
                else True
            )
            if not permitted:
                status = "blocked"
                reason = f"需要管理员权限 {step.admin_permission}"
            elif result is True:
                status = "done"
                reason = "检查已通过"
            elif result is None:
                status = "unknown"
                reason = str(step.check.get("unknown_reason") or "这次检查没有确定结果,请重查")
            else:
                status = "pending"
                reason = str(step.check.get("pending_reason") or "等待完成")
            action = dict(step.action)
            if status not in ("done", "unknown") and recommended is None:
                if not permitted:
                    recommended = {
                        "key": "admin-request",
                        "label": "请求管理员协助",
                        "route": "/setup#requests",
                        "reason": reason,
                    }
                else:
                    recommended = {
                        "key": step.id,
                        "label": str(action.get("label") or step.title),
                        "route": str(action.get("route") or f"/setup?goal={self.goal.id}&step={step.id}"),
                        "reason": str(action.get("reason") or reason),
                    }
            steps.append(
                {
                    "id": step.id,
                    "title": step.title,
                    "status": status,
                    "reason": reason,
                    "requires": list(step.requires),
                    "form": dict(step.form),
                    "check": dict(step.check),
                    "admin_permission": step.admin_permission,
                    "action": action,
                }
            )
        checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        plan = {
            "goal": self.goal.id,
            "title": self.goal.title,
            "steps": steps,
            "complete": all(step["status"] == "done" for step in steps),
            "recommended_action": recommended,
            "checked_at": checked_at,
            "stale": False,
        }
        self._shared_cache[cache_key] = (now, plan)
        return plan

    def recheck(self, tenant: str, step_id: str) -> dict[str, Any]:
        if step_id not in {step.id for step in self.goal.steps}:
            raise SetupError(f"未知 setup step:{step_id}")
        return self.plan(tenant, refresh=True)


__all__ = ["GoalPlanner", "SetupError", "SetupFacts", "SetupGoal", "SetupStep", "parse_goal"]
