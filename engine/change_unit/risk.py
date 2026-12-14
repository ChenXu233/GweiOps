# engine/change_unit/risk.py
"""可追溯、只能收紧的 RiskAssessment 决策链。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

LEVELS = ("read", "draft", "propose", "reversible", "high", "unknown")
RANK = {level: index for index, level in enumerate(LEVELS)}
EXECUTE = "execute"
HUMAN = "human"
BLOCK = "block"


@dataclass(frozen=True)
class RiskContext:
    capability: str
    args: dict[str, Any] = field(default_factory=dict)
    declared_risk: str = "reversible"
    tenant: str = ""
    binding: str = ""
    target_known: bool = True
    undo_known: bool = True
    verify_known: bool = True
    execution_state_known: bool = True
    downstream_result_known: bool = True
    resource_policy: dict[str, Any] = field(default_factory=dict)
    bundle_ceiling: str = ""


@dataclass
class RiskAssessment:
    level: str
    decision: str
    reason: str
    sources: list[dict[str, Any]]
    retry: str = "never"
    allow_write: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _source(origin: str, decision: str, reason: str, **extra: Any) -> dict[str, Any]:
    return {"origin": origin, "decision": decision, "reason": reason, **extra}


def _higher(left: str, right: str) -> str:
    if left not in RANK:
        return right if right in RANK else "unknown"
    if right not in RANK:
        return left
    return left if RANK[left] >= RANK[right] else right


def _heuristic(context: RiskContext) -> tuple[str, str]:
    capability = context.capability.lower()
    if capability.endswith(".read"):
        return "read", "能力名明确为只读"
    if any(word in capability for word in ("delete", "destroy", "production", "deploy", "approve", "iam")):
        return "high", "能力名指向删除、生产部署、审批或身份权限"
    declared = context.declared_risk
    if declared in ("draft", "propose"):
        return declared, f"计划声明为 {declared}"
    if declared == "reversible" and context.undo_known and context.verify_known:
        return "reversible", "计划声明可逆且撤销、验证均已知"
    return "unknown", "没有足够事实分类"


def _resolve_policy(registry: Any, tenant: str, binding: str) -> tuple[Any, str]:
    """策略提供者在哪:先按资源目标找,再退到"整个部署一份"。

    风险策略与效果提供者不是同一类东西。效果必须精确打到那个目标 —— 让 `local`
    的 compose 插件替 `prod` 干活,是会动错机器的。策略不是:一条"生产部署要人点"
    的规则属于这个部署,不属于某个仓库。

    但按目标写的策略仍然优先:同一个部署里给 `prod` 单独挂一个更严的实例,那一份
    说了算。所以先问精确的,问不到才退到共享的那一份;两次都没有才是真没有。

    退到共享只发生在**插件能力**这一格。效果与别的按目标解析的能力一行没动。
    """
    if binding:
        try:
            return registry.resolve("risk.assess", tenant=tenant, binding=binding), binding
        except LookupError:
            pass
    return registry.resolve("risk.assess", tenant=tenant, binding=""), ""


async def assess_risk(context: RiskContext, registry: Any) -> RiskAssessment:
    sources: list[dict[str, Any]] = []
    unknown_core = [
        name
        for name, known in (
            ("target", context.target_known),
            ("undo", context.undo_known),
            ("verify", context.verify_known),
            ("execution_state", context.execution_state_known),
            ("downstream_result", context.downstream_result_known),
        )
        if not known
    ]
    if unknown_core:
        reason = "核心事实未知:" + ",".join(unknown_core)
        sources.append(_source("core", BLOCK, reason))
        return RiskAssessment("unknown", BLOCK, reason, sources, retry="never")

    sources.append(_source("core", EXECUTE, "目标、撤销、验证与执行状态均有确定事实"))
    declared = context.declared_risk if context.declared_risk in RANK else "unknown"
    level = declared
    decision = HUMAN if level in ("high", "unknown") else EXECUTE
    resource = context.resource_policy or {}
    required_plugin = str(resource.get("required_risk_plugin") or "").strip()
    resource_level = str(resource.get("level") or "")
    if resource:
        if resource_level:
            level = _higher(level, resource_level)
        if resource.get("requires_human"):
            decision = HUMAN
        reason = str(resource.get("reason") or "资源策略已应用")
        sources.append(
            _source("resource", decision, reason, required_plugin=required_plugin or None)
        )

    ceiling = str(resource.get("bundle_ceiling") or context.bundle_ceiling or "")
    if ceiling:
        if ceiling not in RANK:
            decision = BLOCK
            sources.append(_source("bundle", BLOCK, f"未知 Bundle 风险上限 {ceiling}"))
        elif RANK[level] > RANK[ceiling]:
            decision = HUMAN if decision != BLOCK else decision
            sources.append(
                _source("bundle", decision, f"步骤风险 {level} 超过 Bundle 上限 {ceiling}")
            )
        else:
            sources.append(_source("bundle", decision, f"Bundle 上限 {ceiling} 未放宽核心判定"))

    plugin_error = ""
    provider_resolved = False
    try:
        provider, policy_binding = _resolve_policy(registry, context.tenant, context.binding)
        manifest = registry._manifest_for_instance(provider)
        if required_plugin and manifest.name != required_plugin:
            raise LookupError(f"需要 {required_plugin},实际为 {manifest.name}")
        provider_resolved = True
        result = await registry.run_capability(
            "risk.assess",
            {
                "capability": context.capability,
                "args": dict(context.args),
                "declared_risk": declared,
                "level": level,
                "decision": decision,
            },
            tenant=context.tenant,
            binding=policy_binding,
        )
        if not isinstance(result, dict):
            raise ValueError("risk.assess 必须返回对象")
        plugin_level = str(result.get("level") or "unknown")
        level = _higher(level, plugin_level)
        plugin_decision = str(result.get("decision") or HUMAN)
        if plugin_decision == BLOCK:
            decision = BLOCK
        elif plugin_decision == HUMAN and decision != BLOCK:
            decision = HUMAN
        reason = str(result.get("reason") or "插件检查点已应用")
        sources.append(
            _source("plugin", decision, reason, plugin=manifest.name, version=manifest.version)
        )
    except Exception as exc:  # noqa: BLE001 - 策略失效必须转成确定回退
        plugin_error = f"{type(exc).__name__}: {exc}"
        if required_plugin:
            reason = f"必需风险策略插件不可用:{plugin_error}"
            sources.append(_source("fallback", BLOCK, reason, required_plugin=required_plugin))
            return RiskAssessment("unknown", BLOCK, reason, sources, retry="never")
        if not provider_resolved and isinstance(exc, LookupError):
            sources.append(_source("plugin", decision, "未配置可选风险策略插件"))
        else:
            decision = HUMAN if decision != BLOCK else decision
            level = _higher(level, "unknown")
            sources.append(_source("plugin", decision, f"可选策略插件不可用:{plugin_error}"))

    if not any(source["origin"] == "heuristic" for source in sources):
        heuristic, heuristic_reason = _heuristic(context)
        # 插件已经给出更高风险时,启发式不能把它降回去。
        level = _higher(level, heuristic)
        if heuristic in ("high", "unknown") and decision != BLOCK:
            decision = HUMAN
        sources.append(_source("heuristic", decision, heuristic_reason, level=heuristic))
    if level == "unknown" and decision != BLOCK:
        decision = HUMAN
        reason = "分类仍不确定,回退为人在回路且不重试"
        sources.append(_source("fallback", HUMAN, reason))
    if level == "high" and decision == EXECUTE:
        decision = HUMAN
        sources.append(_source("fallback", HUMAN, "高风险不允许自动执行"))
    reason = "；".join(source["reason"] for source in sources if source.get("reason"))
    return RiskAssessment(
        level=level,
        decision=decision,
        reason=reason,
        sources=sources,
        retry="never",
        allow_write=decision == EXECUTE and level != "read",
    )


__all__ = ["BLOCK", "EXECUTE", "HUMAN", "RiskAssessment", "RiskContext", "assess_risk"]
