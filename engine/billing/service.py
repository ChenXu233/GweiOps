# engine/billing/service.py
"""按自然月逐条对账:变更事件一行一条,LLM quota_usage 一行一条。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from engine.billing.metering import PREFIX, llm_resource
from engine.db import async_session_factory
from engine.db.models import ChangeEvent, QuotaUsage, Tenant
from engine.shared.metrics import metrics


def month_range(month: str) -> tuple[datetime, datetime, bool]:
    if len(month) != 7:
        raise ValueError("month 必须是 YYYY-MM")
    try:
        start = datetime.strptime(month, "%Y-%m").replace(tzinfo=timezone.utc)
    except ValueError:
        raise ValueError("month 必须是 YYYY-MM") from None
    end = datetime(start.year + (start.month == 12), start.month % 12 + 1, 1, tzinfo=timezone.utc)
    current = datetime.now(timezone.utc)
    return start, end, start.year == current.year and start.month == current.month


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


async def build_bill(tenant_slug: str, month: str, session_factory=None) -> dict[str, Any]:
    start, end, current_month = month_range(month)
    factory = session_factory or async_session_factory
    start_text = _iso(start)
    end_text = _iso(end)
    async with factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.slug == tenant_slug))
        if tenant is None:
            raise LookupError("工作区不存在")
        events = list(
            (
                await session.execute(
                    select(ChangeEvent)
                    .where(
                        ChangeEvent.tenant == tenant_slug,
                        ChangeEvent.created_at >= start_text,
                        ChangeEvent.created_at < end_text,
                    )
                    .order_by(ChangeEvent.id)
                )
            ).scalars()
        )
        usages = list(
            (
                await session.execute(
                    select(QuotaUsage)
                    .where(
                        QuotaUsage.subject_kind == "tenant",
                        QuotaUsage.subject_id == tenant.id,
                        QuotaUsage.resource.startswith(PREFIX),
                        QuotaUsage.used_at >= start,
                        QuotaUsage.used_at < end,
                    )
                    .order_by(QuotaUsage.id)
                )
            ).scalars()
        )

    lines: list[dict[str, Any]] = []
    mismatches: list[dict[str, Any]] = []
    for event in events:
        effect = (event.payload or {}).get("effect") or {}
        capability = str(effect.get("capability") or "")
        evidence = {
            "event_id": event.id,
            "unit_id": event.unit_id,
            "verdict": event.verdict,
            "binding": event.binding,
        }
        if not capability:
            mismatches.append(
                {
                    "kind": "change",
                    "resource": "",
                    "expected": 1,
                    "actual": 0,
                    "difference": 1,
                    "reason": f"账本事件 {event.id} 缺少 effect.capability,无法归类",
                }
            )
        lines.append(
            {
                "id": f"change:{event.id}",
                "kind": "change",
                "resource": capability or "unknown",
                "quantity": 1,
                "unit": "effect",
                "occurred_at": event.created_at,
                "evidence": evidence,
            }
        )

    recorded: dict[str, int] = {}
    for usage in usages:
        recorded[usage.resource] = recorded.get(usage.resource, 0) + int(usage.amount)
        lines.append(
            {
                "id": f"llm:{usage.id}",
                "kind": "llm",
                "resource": usage.resource,
                "quantity": int(usage.amount),
                "unit": "token",
                "occurred_at": _iso(usage.used_at),
                "evidence": {"usage_id": usage.id, "subject_id": str(usage.subject_id)},
            }
        )

    if current_month:
        observed: dict[str, int] = {}
        for metric in metrics.snapshot(prefix="gwei_llm_tokens_total"):
            if metric.name != "gwei_llm_tokens_total":
                continue
            resource = llm_resource(str(metric.labels.get("model") or "unknown"))
            observed[resource] = observed.get(resource, 0) + int(metric.value)
        for resource in sorted(set(observed) | set(recorded)):
            expected = observed.get(resource, 0)
            actual = recorded.get(resource, 0)
            if expected == actual:
                continue
            mismatches.append(
                {
                    "kind": "llm",
                    "resource": resource,
                    "expected": expected,
                    "actual": actual,
                    "difference": expected - actual,
                    "reason": "进程内 LLM 累计计量与月内持久化用量不同(可能重启),需要复核",
                }
            )

    return {
        "tenant": tenant_slug,
        "month": month,
        "lines": lines,
        "mismatches": mismatches,
        "totals": {
            "change_events": sum(line["kind"] == "change" for line in lines),
            "llm_events": sum(line["kind"] == "llm" for line in lines),
            "llm_tokens": sum(recorded.values()),
        },
    }


__all__ = ["build_bill", "month_range"]
