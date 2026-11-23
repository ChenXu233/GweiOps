# engine/change_unit/recommendation.py
"""履历到三个保守动作的纯规则层;不直接执行任何替代方案。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from .model import ChangeUnit
from .record import TrackRecord, summarize

SWITCH_BINDING = "switch_binding"
SWITCH_FORM = "switch_form"
BLOCK = "block"


@dataclass(frozen=True)
class HistoryRecommendation:
    action: str
    reason: str
    record: TrackRecord
    binding: str = ""
    capability: str = ""


def _bad_enough(record: TrackRecord, min_attempts: int, max_failure_rate: float) -> bool:
    return record.attempts >= min_attempts and record.failure_rate >= max_failure_rate


def _best(
    rows: list[dict[str, Any]],
    *,
    tenant: str,
    capability: str,
    values: Iterable[str],
    field: str,
    current_binding: str,
    min_attempts: int,
    max_failure_rate: float,
) -> tuple[str, TrackRecord] | None:
    candidates: list[tuple[float, int, str, TrackRecord]] = []
    for value in sorted(set(values)):
        if not value or (field == "capability" and value == capability):
            continue
        binding = value if field == "binding" else current_binding
        selected_capability = capability if field == "binding" else value
        record = summarize(
            rows,
            tenant=tenant,
            binding=binding,
            capability=selected_capability,
        )
        if record.attempts < min_attempts or record.failure_rate >= max_failure_rate:
            continue
        candidates.append((record.failure_rate, -record.attempts, value, record))
    if not candidates:
        return None
    _, _, value, record = sorted(candidates, key=lambda item: item[:3])[0]
    return value, record


def recommend_from_history(
    rows: Iterable[dict[str, Any]],
    unit: ChangeUnit,
    *,
    form_capabilities: tuple[str, ...] = (),
    min_attempts: int = 3,
    max_failure_rate: float = 0.5,
) -> HistoryRecommendation | None:
    """当前履历足够差时,给出换下游、换形态或阻断;否则不插话。

    替代目标必须有同能力的成功履历;替代形态必须由调用方明确允许且也有成功履历。
    没有账本证据的候选项不会被推荐,更不会在这里执行。
    """
    capability = unit.effect.capability
    materialized = list(rows)
    record = summarize(
        materialized,
        tenant=unit.tenant,
        binding=unit.binding,
        capability=capability,
    )
    if not _bad_enough(record, min_attempts, max_failure_rate):
        return None
    bindings = {
        str(row.get("binding") or "")
        for row in materialized
        if row.get("binding") != unit.binding
    }
    alternate_binding = _best(
        materialized,
        tenant=unit.tenant,
        capability=capability,
        values=bindings,
        field="binding",
        current_binding="",
        min_attempts=min_attempts,
        max_failure_rate=max_failure_rate,
    )
    current = f"当前 {unit.binding}/{capability} 已失败 {record.failures}/{record.attempts} 次"
    if alternate_binding:
        binding, candidate = alternate_binding
        return HistoryRecommendation(
            action=SWITCH_BINDING,
            reason=f"{current};改到 {binding}(失败 {candidate.failures}/{candidate.attempts})",
            record=record,
            binding=binding,
            capability=capability,
        )
    alternate_form = _best(
        materialized,
        tenant=unit.tenant,
        capability=capability,
        values=form_capabilities,
        field="capability",
        current_binding=unit.binding,
        min_attempts=min_attempts,
        max_failure_rate=max_failure_rate,
    )
    if alternate_form:
        alternate, candidate = alternate_form
        return HistoryRecommendation(
            action=SWITCH_FORM,
            reason=f"{current};改用 {alternate}(失败 {candidate.failures}/{candidate.attempts})",
            record=record,
            binding=unit.binding,
            capability=alternate,
        )
    return HistoryRecommendation(
        action=BLOCK,
        reason=f"{current};没有带成功履历的替代目标或形态,先阻断",
        record=record,
        binding=unit.binding,
        capability=capability,
    )


__all__ = [
    "BLOCK",
    "SWITCH_BINDING",
    "SWITCH_FORM",
    "HistoryRecommendation",
    "recommend_from_history",
]
