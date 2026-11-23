# engine/change_unit/canary.py
"""按验证边界推进金丝雀;每阶段仍是独立变更单元。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .ledger import Ledger
from .model import (
    VERDICT_BLOCKED,
    VERDICT_FAILED,
    VERDICT_IRREVERSIBLE,
    VERDICT_KEPT,
    VERDICT_ROLLED_BACK,
    VERDICT_UNKNOWN,
    VERDICT_VETOED,
    ChangeUnit,
    Effect,
)
from .policy import Policy
from .runner import apply as apply_unit
from .runner import rollback as rollback_unit


@dataclass(frozen=True)
class CanaryStage:
    effect: Effect
    binding: str
    tenant: str = ""
    repo: str = ""


@dataclass
class CanaryResult:
    id: str
    status: str
    stopped_at: int
    units: list[ChangeUnit] = field(default_factory=list)

    @property
    def completed(self) -> bool:
        return self.status == "completed"


async def _latest(unit: ChangeUnit, ledger: Ledger) -> ChangeUnit:
    rows = await ledger.history(unit.id, tenant=unit.tenant)
    return ChangeUnit.from_dict(rows[-1]) if rows else unit


async def run_canary(
    *,
    canary_id: str,
    idempotency_prefix: str,
    incident_id: str,
    intent: dict[str, Any],
    stages: list[CanaryStage],
    target: Any,
    ledger: Ledger,
    policy: Policy | None = None,
) -> CanaryResult:
    """逐阶段执行;任何未 kept 的阶段都阻止后续并回退此前 kept 阶段。"""
    if not canary_id.strip() or not idempotency_prefix.strip():
        raise ValueError("canary_id 与 idempotency_prefix 必须非空且可重放")
    if not stages:
        raise ValueError("金丝雀至少需要一个阶段")
    if any(not stage.effect.verify for stage in stages):
        raise ValueError("每个金丝雀阶段都必须声明独立 verify")

    result = CanaryResult(id=canary_id, status="rolled_back", stopped_at=0)
    completed_before: list[int] = []

    for index, stage in enumerate(stages):
        result.stopped_at = index
        unit = ChangeUnit(
            intent=intent,
            effect=stage.effect,
            tenant=stage.tenant,
            repo=stage.repo,
            binding=stage.binding,
            incident_id=incident_id,
            idempotency_key=f"{idempotency_prefix}:canary:{canary_id}:stage:{index}",
            facts={
                "canary": {
                    "id": canary_id,
                    "stage": index,
                    "total": len(stages),
                }
            },
        )
        result.units.append(unit)
        outcome = await apply_unit(unit, target, ledger, policy=policy)
        result.units[index] = outcome
        if outcome.verdict == VERDICT_KEPT:
            completed_before.append(index)
            continue

        # 当前阶段由 runner 自己决定是否已撤销;这里只逆序处理此前已保持的阶段。
        for previous in reversed(completed_before):
            latest = await _latest(result.units[previous], ledger)
            if latest.verdict != VERDICT_KEPT:
                result.units[previous] = latest
                continue
            try:
                reverted = await rollback_unit(
                    latest,
                    target,
                    ledger,
                    reason=f"金丝雀阶段 {index} 未通过,回退到开始前",
                )
            except Exception as exc:  # noqa: BLE001 - 兑现不了必须显式记账
                latest.verdict = VERDICT_IRREVERSIBLE
                latest.reason = f"金丝雀逆序撤销失败:{exc}"
                await ledger.append(latest)
                reverted = latest
            result.units[previous] = reverted

        if any(item.verdict in (VERDICT_IRREVERSIBLE, VERDICT_UNKNOWN) for item in result.units):
            result.status = (
                VERDICT_IRREVERSIBLE
                if any(item.verdict == VERDICT_IRREVERSIBLE for item in result.units)
                else VERDICT_UNKNOWN
            )
        elif outcome.verdict == VERDICT_VETOED:
            result.status = VERDICT_VETOED
        elif outcome.verdict == VERDICT_BLOCKED:
            result.status = VERDICT_BLOCKED
        elif outcome.verdict == VERDICT_FAILED:
            result.status = VERDICT_FAILED
        else:
            result.status = VERDICT_ROLLED_BACK
        return result

    result.status = "completed"
    return result


__all__ = ["CanaryResult", "CanaryStage", "run_canary"]
