# engine/change_unit/batch.py
"""批量变更:默认一台一台来,逐批验证,失败就停在那。

与金丝雀的区别是失败后的动作:金丝雀把已经改过的阶段回退,
批量只停止后续 —— 已经验证通过的机器是好的,不该为了整齐一起撤掉。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .ledger import Ledger
from .model import VERDICT_KEPT, ChangeUnit, Effect
from .policy import Policy
from .runner import apply as apply_unit


@dataclass(frozen=True)
class BatchItem:
    """一台目标上的一次变更。"""

    effect: Effect
    binding: str
    tenant: str = ""
    repo: str = ""


@dataclass
class BatchResult:
    id: str
    status: str = "paused"
    stopped_at: int = 0
    batch_size: int = 1
    batches: list[list[ChangeUnit]] = field(default_factory=list)

    @property
    def completed(self) -> bool:
        return self.status == "completed"

    @property
    def units(self) -> list[ChangeUnit]:
        return [unit for batch in self.batches for unit in batch]


async def run_batch(
    *,
    batch_id: str,
    idempotency_prefix: str,
    incident_id: str,
    intent: dict[str, Any],
    items: list[BatchItem],
    target: Any,
    ledger: Ledger,
    batch_size: int = 1,
    policy: Policy | None = None,
) -> BatchResult:
    """按批推进;任一台没 kept 就停,后面的机器一台都不碰。"""
    if not batch_id.strip() or not idempotency_prefix.strip():
        raise ValueError("batch_id 与 idempotency_prefix 必须非空且可重放")
    if not items:
        raise ValueError("批量至少需要一台目标")
    if batch_size < 1:
        raise ValueError("batch_size 至少是 1")
    if any(not item.effect.verify for item in items):
        raise ValueError("批量里每一台都必须声明独立 verify")

    result = BatchResult(id=batch_id, batch_size=batch_size)
    for start in range(0, len(items), batch_size):
        chunk = items[start : start + batch_size]
        result.stopped_at = start
        current: list[ChangeUnit] = []
        for offset, item in enumerate(chunk):
            index = start + offset
            unit = ChangeUnit(
                intent=intent,
                effect=item.effect,
                tenant=item.tenant,
                repo=item.repo,
                binding=item.binding,
                incident_id=incident_id,
                idempotency_key=f"{idempotency_prefix}:batch:{batch_id}:item:{index}",
                facts={"batch": {"id": batch_id, "index": index, "of": len(items), "size": batch_size}},
            )
            outcome = await apply_unit(unit, target, ledger, policy=policy)
            current.append(outcome)
            if outcome.verdict != VERDICT_KEPT:
                break
        result.batches.append(current)
        if any(unit.verdict != VERDICT_KEPT for unit in current):
            # 停在这里:失败的那台由 runner 按自己的规则处理,同批已成功的也不回退。
            return result

    result.status = "completed"
    return result


__all__ = ["BatchItem", "BatchResult", "run_batch"]
