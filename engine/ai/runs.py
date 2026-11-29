# engine/ai/runs.py
"""结构化 AI Run:状态机、权限交集、审计与唯一工具出口。"""

from __future__ import annotations

import json
import secrets
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from engine.agent.console import (
    call_tool,
    get_session,
    open_session,
    record,
    session_allows,
)
from engine.ai.automation import apply_automation
from engine.change_unit.risk import HUMAN
from engine.shared.settings_store import create_settings_store

RUN_SCOPE = "ai-runs"
RISKS = {"read", "draft", "propose", "reversible", "high"}
_CONTROLS: dict[str, set[str]] = {}
# 检查点只放行"停下来等人"的那一步。风险等级或参数变了都算实质变化,
# 由计划的修订而不是这里的批准负责:一次批准不覆盖后来新增的动作。
_CHECKPOINT_STATUSES = ("awaiting_human",)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class AIStep:
    id: str
    capability: str
    args: dict[str, Any] = field(default_factory=dict)
    risk: str = "reversible"
    status: str = "pending"
    result: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)
    plugin: str = ""
    plugin_version: str = ""
    started_at: str = ""
    finished_at: str = ""
    resource_id: str = ""
    bundle_ceiling: str = ""
    risk_assessment: dict[str, Any] = field(default_factory=dict)


@dataclass
class AIRun:
    id: str
    tenant: str
    actor: str
    goal: str
    session_id: str
    steps: list[AIStep]
    status: str = "planned"
    # 等人的那一步 id;其余时间保持空串。恢复必须指名道姓,不猜
    pending_step: str = ""
    model: str = "structured"
    # 「当前对象」交给计划者的那一段:页面说清自己在看什么,模型才谈得上理解它。
    # 同一份也留在 Run 上,回看时知道当时看的是什么。
    context: dict[str, Any] = field(default_factory=dict)
    permissions: list[str] = field(default_factory=list)
    # 这次执行落在哪个下游目标上。持续自动化的覆盖按它对齐:批在 prod 上的
    # 不替 staging 放行,所以 Run 得把自己这一份记下来。
    binding: str = ""
    bindings: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AIRun":
        data = dict(raw)
        data["steps"] = [AIStep(**step) for step in data.get("steps") or []]
        return cls(**data)

    def event(self, kind: str, detail: dict[str, Any] | None = None) -> None:
        self.events.append({"at": _now(), "kind": kind, "detail": dict(detail or {})})
        self.updated_at = _now()


class AIRunStore:
    def __init__(self, store: Any = None):
        self.store = store or create_settings_store()

    async def save(self, run: AIRun) -> None:
        await self.store.put(
            RUN_SCOPE,
            {run.id: json.dumps(run.to_dict(), ensure_ascii=False, sort_keys=True)},
            by=run.actor,
            tenant=run.tenant,
        )

    async def get(self, tenant: str, run_id: str) -> AIRun | None:
        data = await self.store.load()
        raw = (data.get(tenant) or {}).get(RUN_SCOPE, {}).get(run_id)
        if not raw:
            return None
        try:
            return AIRun.from_dict(json.loads(raw))
        except (ValueError, TypeError) as exc:
            raise ValueError(f"AI Run {run_id} 的持久化状态不可读") from exc

    async def list(self, tenant: str) -> list[AIRun]:
        data = await self.store.load()
        rows = (data.get(tenant) or {}).get(RUN_SCOPE, {})
        runs = []
        for run_id, raw in rows.items():
            try:
                runs.append(AIRun.from_dict(json.loads(raw)))
            except (ValueError, TypeError) as exc:
                raise ValueError(f"AI Run {run_id} 的持久化状态不可读") from exc
        return sorted(runs, key=lambda run: run.created_at, reverse=True)


def parse_steps(raw_steps: list[dict[str, Any]]) -> list[AIStep]:
    if not raw_steps:
        raise ValueError("AI Run 至少需要一个结构化步骤")
    steps = []
    seen = set()
    for index, raw in enumerate(raw_steps):
        step_id = str(raw.get("id") or f"step-{index + 1}").strip()
        capability = str(raw.get("capability") or "").strip()
        risk = str(raw.get("risk") or "reversible")
        args = raw.get("args") or {}
        if not step_id or step_id in seen or not capability or not isinstance(args, dict):
            raise ValueError("步骤 id 必须唯一,capability 必填,args 必须是对象")
        if risk not in RISKS:
            raise ValueError(f"未知风险等级 {risk}")
        if risk == "read" and not capability.endswith(".read"):
            raise ValueError("read 风险只能用于 .read 能力")
        seen.add(step_id)
        steps.append(
            AIStep(
                id=step_id,
                capability=capability,
                args=dict(args),
                risk=risk,
                resource_id=str(raw.get("resource_id") or ""),
                bundle_ceiling=str(raw.get("bundle_ceiling") or ""),
            )
        )
    return steps


async def generate_plan(
    goal: str,
    *,
    tenant: str,
    binding: str,
    registry: Any,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """AI 计划能力不可用时明确失败,不把模板冒充模型计划。"""
    params: dict[str, Any] = {"goal": goal}
    if context:
        params["context"] = dict(context)
    result = await registry.run_capability("ai.plan", params, tenant=tenant, binding=binding)
    if not isinstance(result, dict):
        raise ValueError("ai.plan 必须返回结构化对象")
    steps = parse_steps(result.get("steps") or [])
    return {
        "steps": steps,
        "model": str(result.get("model") or "unknown"),
        "usage": dict(result.get("usage") or {}),
    }


def provider_release(registry: Any, capability: str, tenant: str, binding: str) -> tuple[str, str]:
    try:
        provider = registry.resolve(capability, tenant=tenant, binding=binding)
        manifest = registry._manifest_for_instance(provider)
        return manifest.name, manifest.version
    except (LookupError, AttributeError):
        return "", ""


async def create_run(
    *,
    actor: Any,
    tenant: str,
    goal: str,
    raw_steps: list[dict[str, Any]] | None,
    store: AIRunStore,
    registry: Any,
    binding: str = "",
    permissions: list[str] | None = None,
    bindings: list[str] | None = None,
    tools: list[str] | None = None,
    model: str = "",
    context: dict[str, Any] | None = None,
    session_storage: bool = True,
) -> AIRun:
    usage: dict[str, Any] = {}
    plan_source = "structured"
    if raw_steps:
        steps = parse_steps(raw_steps)
        model = model or "structured"
    else:
        generated = await generate_plan(
            goal, tenant=tenant, binding=binding, registry=registry, context=context
        )
        steps = generated["steps"]
        model = generated["model"]
        usage = generated["usage"]
        plan_source = "ai.plan"
    selected_tools = sorted({step.capability for step in steps} | set(tools or []))
    session = await open_session(
        actor=actor,
        tenant=tenant,
        binding=binding,
        permissions=permissions,
        bindings=bindings,
        tools=selected_tools,
        confirm=False,
        model=model,
        storage=session_storage,
    )
    run = AIRun(
        id=secrets.token_urlsafe(12),
        tenant=tenant,
        actor=session.actor,
        goal=goal,
        session_id=session.id,
        steps=steps,
        model=model,
        context=dict(context or {}),
        permissions=sorted(session.permissions),
        binding=session.binding,
        bindings=sorted(session.bindings),
        tools=selected_tools,
        usage=usage,
    )
    for step in run.steps:
        step.plugin, step.plugin_version = provider_release(
            registry, step.capability, tenant, binding
        )
    run.event(
        "plan.created",
        {
            "source": plan_source,
            "model": model,
            "usage": usage,
            "permissions": run.permissions,
            "bindings": run.bindings,
            "tools": run.tools,
            "steps": [step.id for step in steps],
            # 「当前对象」的轮廓留在事件里:回看时知道模型当时看的是什么。
            "context": {"keys": sorted((context or {}).keys())},
        },
    )
    await store.save(run)
    await record(session, "ai_run", run.id, run.events[-1])
    return run


async def control_run(run: AIRun, action: str, store: AIRunStore) -> AIRun:
    controls = _CONTROLS.setdefault(run.id, set())
    if action == "pause":
        if run.status not in ("planned", "running"):
            raise ValueError("只有 planned/running Run 可以暂停")
        controls.add("pause")
        run.status = "paused"
    elif action == "stop":
        if run.status in ("completed", "stopped"):
            raise ValueError("Run 已结束")
        controls.add("stop")
        run.status = "stopped"
    elif action == "resume":
        if run.status != "paused":
            raise ValueError("只有 paused Run 可以恢复;等待人工的 Run 不能由 AI 自行放行")
        controls.discard("pause")
        run.status = "planned"
    else:
        raise ValueError("未知控制动作")
    run.event(f"run.{action}", {"status": run.status})
    await store.save(run)
    session = await get_session(run.session_id)
    await record(session, "ai_run", run.id, run.events[-1])
    return run


async def _resource_policy(step: AIStep, tenant: str) -> tuple[dict[str, Any], bool, str]:
    if not step.resource_id:
        return {}, True, step.bundle_ceiling
    import uuid
    from sqlalchemy import select
    from engine.db import async_session_factory
    from engine.db.models import Resource, Tenant

    try:
        resource_id = uuid.UUID(step.resource_id)
    except ValueError:
        return {}, False, step.bundle_ceiling
    async with async_session_factory() as session:
        attributes = await session.scalar(
            select(Resource.attributes)
            .join(Tenant, Tenant.id == Resource.tenant_id)
            .where(Tenant.slug == tenant, Resource.id == resource_id)
        )
    if attributes is None:
        return {}, False, step.bundle_ceiling
    policy = dict(attributes.get("risk_policy") or {})
    ceiling = str(policy.get("bundle_ceiling") or step.bundle_ceiling or "")
    return policy, True, ceiling


def _checkpoint_step(run: AIRun) -> AIStep:
    """找到等人的那一步。找不到就说明没有检查点在等 —— 拒绝放行,不猜。"""
    if run.status != "waiting_human" or not run.pending_step:
        raise ValueError("没有等待人工的步骤")
    for step in run.steps:
        if step.id == run.pending_step and step.status in _CHECKPOINT_STATUSES:
            return step
    raise ValueError(f"步骤 {run.pending_step} 不在等待人工的状态")


async def approve_checkpoint(
    run: AIRun,
    *,
    store: AIRunStore,
    actor: Any,
    session_allows_fn: Any,
    tool_bindings: Any = None,
) -> AIRun:
    """人工放行检查点:批准这一次,不批准永远。

    批准即授权,所以按当前调用者重新求权限交集:等待期间权限被收回,
    批准不能把旧权限延长到执行。放行只解除暂停,风险评估本身不被覆盖 ——
    下一步执行时风险链照走一遍,任何来源升级成 block 仍会拦住。
    """
    step = _checkpoint_step(run)
    session = await get_session(run.session_id)
    if not session_allows_fn(session, step.capability, tool_bindings, actor):
        raise ValueError(
            f"权限不足:{step.capability} 当前不在你的权限交集里,不能放行这一步"
        )
    step.status = "pending"
    step.result = {**step.result, "approved_by": str(getattr(actor, "name", "") or ""), "retry": "once_approved"}
    run.status = "planned"
    run.pending_step = ""
    run.event(
        "step.approved",
        {"step": step.id, "by": str(getattr(actor, "name", "") or ""), "scope": "once"},
    )
    await store.save(run)
    await record(session, "ai_run", run.id, run.events[-1])
    return run


async def revise_plan(
    run: AIRun,
    raw_steps: list[dict[str, Any]],
    *,
    store: AIRunStore,
    registry: Any,
) -> AIRun:
    """计划实质变化后重评:未执行的步骤整段替换,已完成的保留。

    模型改了主意、人换了参数,都从这里走。已完成步骤不重放;替换后的
    步骤照常过权限与风险检查点。目标本身不变 —— 改目标是开一个新 Run。
    """
    if run.status in ("completed", "stopped", "failed"):
        raise ValueError(f"Run 已结束({run.status}),不能修订计划")
    replacement = parse_steps(raw_steps)
    done = [step for step in run.steps if step.status == "done"]
    run.steps = done + replacement
    # 新步骤照常解析插件版本;binding 跟会话走,Run 不自带资源口径
    session = await get_session(run.session_id)
    for step in replacement:
        step.plugin, step.plugin_version = provider_release(
            registry, step.capability, run.tenant, session.binding
        )
    if run.status == "waiting_human":
        run.status = "planned"
    run.pending_step = ""
    run.event(
        "plan.revised",
        {
            "kept_done": [step.id for step in done],
            "steps": [step.id for step in replacement],
        },
    )
    await store.save(run)
    await record(session, "ai_run", run.id, run.events[-1])
    return run


async def execute_run(
    run: AIRun,
    *,
    actor: Any,
    store: AIRunStore,
    registry: Any,
    automations: Any = None,
) -> AIRun:
    """逐步执行。`automations` 给了才查持续自动化:没给就是一概等人。"""
    if run.status in ("stopped", "completed", "failed", "paused", "waiting_human"):
        raise ValueError(f"当前状态 {run.status} 不能执行")
    session = await get_session(run.session_id)
    controls = _CONTROLS.setdefault(run.id, set())
    run.status = "running"
    run.event("run.started", {"model": run.model})
    await store.save(run)
    for step in run.steps:
        if step.status == "done":
            continue
        latest = await store.get(run.tenant, run.id)
        persisted_control = latest.status if latest and latest.status in ("paused", "stopped") else ""
        if persisted_control or controls & {"pause", "stop"}:
            run.status = persisted_control or ("stopped" if "stop" in controls else "paused")
            run.event(f"run.{run.status}", {"before_step": step.id})
            await store.save(run)
            return run
        from engine.change_unit.risk import BLOCK, EXECUTE, RiskContext, assess_risk

        plugin, version = provider_release(registry, step.capability, run.tenant, session.binding)
        resource_policy, resource_known, bundle_ceiling = await _resource_policy(step, run.tenant)
        undo_known = verify_known = True
        if not step.capability.endswith(".read") and step.risk not in ("high", "draft", "propose"):
            try:
                _provider, declaration = registry.effect_decl(
                    step.capability, tenant=run.tenant, binding=session.binding
                )
                undo_known = bool(declaration.undo_task and declaration.window_read)
                verify_known = bool(declaration.verify)
            except (LookupError, AttributeError):
                undo_known = verify_known = False
        assessment = await assess_risk(
            RiskContext(
                capability=step.capability,
                args=dict(step.args),
                declared_risk=step.risk,
                tenant=run.tenant,
                binding=session.binding,
                target_known=bool(plugin) and resource_known,
                undo_known=undo_known,
                verify_known=verify_known,
                resource_policy=resource_policy,
                bundle_ceiling=bundle_ceiling,
            ),
            registry,
        )
        # 「以后自动执行」只在这里生效,而且只把 `human` 改成 `execute`:
        # `block` 是核心硬规则,`high` 每次都要人 —— 持续自动化不覆盖它们。
        authorized_by = ""
        covered = None
        if automations is not None and assessment.decision == HUMAN:
            try:
                covered = await automations.cover(run.tenant, step.capability, session.binding)
            except Exception as exc:  # noqa: BLE001 - 读不到策略就是没有策略
                # 读不到就回到等人,不因为读不到而放宽。这件事要说出来:
                # 悄悄等人会让人以为是策略没批,而不是策略没读到。
                covered = None
                run.event(
                    "automation.unavailable",
                    {"step": step.id, "error": f"{type(exc).__name__}: {exc}"},
                )
            if covered is not None:
                relaxed = apply_automation(assessment, covered)
                if relaxed.decision == EXECUTE:
                    assessment = relaxed
                    authorized_by = covered.id
        step.risk_assessment = assessment.to_dict()
        if assessment.decision != EXECUTE:
            step.status = "failed" if assessment.decision == BLOCK else "awaiting_human"
            run.status = "failed" if assessment.decision == BLOCK else "waiting_human"
            run.pending_step = step.id if step.status == "awaiting_human" else ""
            step.result = {"ok": False, "reason": assessment.reason, "retry": "never"}
            step.finished_at = _now()
            run.event(
                "step.risk_checkpoint",
                {"step": step.id, "assessment": step.risk_assessment},
            )
            await store.save(run)
            await record(session, "ai_run", run.id, run.events[-1])
            return run
        if not plugin or not session_allows(
            session, step.capability, getattr(registry, "tool_bindings", None), actor
        ):
            step.status = "failed"
            step.result = {"ok": False, "reason": "权限交集或插件解析不满足,未执行"}
            run.status = "failed"
            run.event("step.rejected", {"step": step.id, "reason": step.result["reason"]})
            await store.save(run)
            return run
        if covered is not None and authorized_by:
            # 额度只在真的要动的时候扣:被权限交集拦下的那一步不该吃掉一次。
            # 扣不上就不执行 —— 没有记账的放行等于没有上限的放行。
            try:
                await automations.spend(covered)
            except Exception as exc:  # noqa: BLE001 - 记不下来就回到等人
                step.status = "awaiting_human"
                run.status = "waiting_human"
                run.pending_step = step.id
                step.result = {
                    "ok": False,
                    "reason": f"持续自动化的额度没记上({type(exc).__name__}),按等人处理",
                    "retry": "never",
                }
                step.finished_at = _now()
                run.event(
                    "automation.unavailable",
                    {"step": step.id, "error": f"{type(exc).__name__}: {exc}"},
                )
                await store.save(run)
                await record(session, "ai_run", run.id, run.events[-1])
                return run
        step.plugin, step.plugin_version = plugin, version
        step.status = "running"
        step.started_at = _now()
        started = time.monotonic()
        run.event(
            "step.started",
            {
                "step": step.id,
                "capability": step.capability,
                "plugin": plugin,
                "version": version,
                # 这一步是谁放行的:空 = 本来就可以自动做,有值 = 那份持续自动化
                "automation": authorized_by,
            },
        )
        await store.save(run)
        result = await call_tool(
            session, registry, step.capability, dict(step.args), actor=actor
        )
        step.usage = {"duration_ms": round((time.monotonic() - started) * 1000, 3)}
        step.result = dict(result)
        step.finished_at = _now()
        run.usage["tool_calls"] = int(run.usage.get("tool_calls") or 0) + 1
        run.usage["duration_ms"] = float(run.usage.get("duration_ms") or 0) + step.usage["duration_ms"]
        if result.get("ok"):
            step.status = "done"
        elif result.get("verdict") in ("blocked", "unknown"):
            step.status = "awaiting_human"
            run.status = "waiting_human"
            run.pending_step = step.id
        else:
            step.status = "failed"
            run.status = "failed"
        run.event(
            "step.finished",
            {
                "step": step.id,
                "status": step.status,
                "usage": step.usage,
                "result": step.result,
                "plugin": plugin,
                "version": version,
            },
        )
        latest = await store.get(run.tenant, run.id)
        if latest and latest.status in ("paused", "stopped"):
            run.status = latest.status
        await store.save(run)
        await record(session, "ai_run", run.id, run.events[-1])
        if step.status != "done" or run.status in ("paused", "stopped"):
            return run
    run.status = "completed"
    run.event("run.completed", {"usage": run.usage})
    await store.save(run)
    await record(session, "ai_run", run.id, run.events[-1])
    return run


__all__ = [
    "AIRun",
    "AIRunStore",
    "AIStep",
    "approve_checkpoint",
    "control_run",
    "create_run",
    "execute_run",
    "generate_plan",
    "parse_steps",
    "provider_release",
    "revise_plan",
]
