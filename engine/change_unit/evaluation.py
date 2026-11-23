# engine/change_unit/evaluation.py
"""同一批信号的 history 开/关对照;只汇总真实执行结果,不制造样本。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class HistoryOutcome:
    accepted: bool
    rolled_back: bool


@dataclass(frozen=True)
class HistoryRatio:
    samples: int
    accepted: int
    rolled_back: int
    accepted_rate: float
    rollback_rate: float

    @classmethod
    def from_outcomes(cls, outcomes: Iterable[HistoryOutcome]) -> "HistoryRatio":
        values = list(outcomes)
        total = len(values)
        accepted = sum(outcome.accepted for outcome in values)
        rolled_back = sum(outcome.rolled_back for outcome in values)
        return cls(
            samples=total,
            accepted=accepted,
            rolled_back=rolled_back,
            accepted_rate=(accepted / total if total else 0.0),
            rollback_rate=(rolled_back / total if total else 0.0),
        )


@dataclass(frozen=True)
class HistoryComparison:
    history_off: HistoryRatio
    history_on: HistoryRatio
    sufficient: bool
    conclusion: str
    reason: str = ""


async def compare_history(
    signals: Iterable[Any],
    run_once: Callable[[Any, bool], Awaitable[HistoryOutcome]],
    *,
    min_samples: int = 3,
) -> HistoryComparison:
    """逐条按 关 → 开 跑同一信号,返回两个真实比率。

    run_once 的第二个参数就是 history 开关。调用方负责让其余输入、提供者与时间窗
    保持一致;这里不替它执行,也不把替代动作算成当前单元已被接受。
    """
    if min_samples < 1:
        raise ValueError("min_samples 必须大于 0")
    off: list[HistoryOutcome] = []
    on: list[HistoryOutcome] = []
    for signal in signals:
        off.append(await run_once(signal, False))
        on.append(await run_once(signal, True))
    history_off = HistoryRatio.from_outcomes(off)
    history_on = HistoryRatio.from_outcomes(on)
    if history_off.samples < min_samples:
        return HistoryComparison(
            history_off=history_off,
            history_on=history_on,
            sufficient=False,
            conclusion="",
            reason=f"样本只有 {history_off.samples} 条,少于 {min_samples} 条;不下结论",
        )
    acceptance_delta = history_on.accepted_rate - history_off.accepted_rate
    rollback_delta = history_on.rollback_rate - history_off.rollback_rate
    conclusion = (
        f"history 开启后接受率变化 {acceptance_delta:+.1%},"
        f"回滚率变化 {rollback_delta:+.1%};样本 {history_off.samples} 条"
    )
    return HistoryComparison(
        history_off=history_off,
        history_on=history_on,
        sufficient=True,
        conclusion=conclusion,
    )


__all__ = [
    "HistoryComparison",
    "HistoryOutcome",
    "HistoryRatio",
    "compare_history",
]
