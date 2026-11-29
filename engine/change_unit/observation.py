# engine/change_unit/observation.py
"""变更之后的观察窗:等一会儿,再看一次它还是不是好的。

执行成功不代表稳定。观察窗把"刚做完的那一下"与"过一会儿仍然好"分开:
窗口内再验一次,失败交给调用方撤销;窗口读不到或撤销窗口已关,一律转人工。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .model import ChangeUnit

PASSED = "passed"
FAILED = "failed"
UNKNOWN = "unknown"
SKIPPED = "skipped"

Sleeper = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class ObservationPlan:
    """观察多久;0 表示不观察(默认路径不变)。"""

    seconds: int = 0

    def __post_init__(self) -> None:
        if self.seconds < 0:
            raise ValueError("观察窗不能是负数")

    @property
    def active(self) -> bool:
        return self.seconds > 0


@dataclass
class ObservationResult:
    status: str
    waited_seconds: int = 0
    reason: str = ""
    facts: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == PASSED

    @property
    def needs_human(self) -> bool:
        return self.status == UNKNOWN


async def observe(
    unit: ChangeUnit,
    target: Any,
    plan: ObservationPlan,
    *,
    sleep: Sleeper | None = None,
) -> ObservationResult:
    """等完观察窗再验一次;任何"读不出来"都算 unknown,不算通过。"""
    if not plan.active:
        return ObservationResult(status=SKIPPED, reason="没有配置观察窗")
    if not unit.handle:
        return ObservationResult(status=UNKNOWN, reason="单元没有句柄,观察不出结论")

    waiter = sleep or asyncio.sleep
    await waiter(plan.seconds)

    provider = getattr(target, "provider", target)
    try:
        window = await provider.window(unit.effect, unit.handle)
    except Exception as exc:  # noqa: BLE001 - 读不到窗口就不知道还能不能撤
        return ObservationResult(
            status=UNKNOWN,
            waited_seconds=plan.seconds,
            reason=f"观察时读不到撤销窗口:{type(exc).__name__}: {exc}"[:200],
        )

    try:
        ok, facts = await provider.verify(unit.effect, unit.handle)
    except Exception as exc:  # noqa: BLE001 - 验证本身失败不是"验证不通过"
        return ObservationResult(
            status=UNKNOWN,
            waited_seconds=plan.seconds,
            reason=f"观察窗内验证失败:{type(exc).__name__}: {exc}"[:200],
        )

    facts = dict(facts or {})
    if ok:
        return ObservationResult(status=PASSED, waited_seconds=plan.seconds, facts=facts)

    reason = "观察窗内验证不通过"
    if not getattr(window, "known", True):
        reason += ";撤销窗口已读不到,可能撤不回来"
    return ObservationResult(status=FAILED, waited_seconds=plan.seconds, reason=reason, facts=facts)


__all__ = ["FAILED", "ObservationPlan", "ObservationResult", "PASSED", "SKIPPED", "UNKNOWN", "observe"]
