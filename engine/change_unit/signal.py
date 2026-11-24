# engine/change_unit/signal.py
"""从归一化信号反查一个仍在窗口内的变更,不猜目标、不直接执行。"""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from typing import Any, Iterable

from .model import ChangeUnit, VERDICT_KEPT
from .undo import undo_state


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _nested(mapping: dict[str, Any], *path: str) -> str:
    current: Any = mapping
    for part in path:
        if not isinstance(current, dict):
            return ""
        current = current.get(part)
    return str(current or "")


def _binding(signal: dict[str, Any]) -> str:
    return (
        str(signal.get("binding") or "")
        or _nested(signal, "labels", "binding")
        or _nested(signal, "annotations", "binding")
        or _nested(signal, "extra", "labels", "binding")
        or _nested(signal, "extra", "annotations", "binding")
    )


def _row_subject(row: dict[str, Any]) -> str:
    intent = row.get("intent") or {}
    effect = row.get("effect") or {}
    args = effect.get("args") or {}
    return (
        str(intent.get("subject") or intent.get("service") or "")
        or _nested(intent, "signal", "subject")
        or str(args.get("subject") or args.get("service") or "")
    )


def rollback_candidate_for_signal(
    rows: Iterable[dict[str, Any]], signal: dict[str, Any], *, within_seconds: int = 300
) -> ChangeUnit | None:
    """同租户、binding、主体、时间窗内恰好一个 kept 单元才生成候选。

    缺少任一证据、时间无法解析、窗口已过或多个候选都只当普通信号。
    返回的新单元保留原 created_at / handle / window,避免把撤销窗口从信号时刻重新起算。
    """
    if within_seconds <= 0:
        raise ValueError("within_seconds 必须大于 0")
    tenant = str(signal.get("tenant") or signal.get("tenant_slug") or "")
    binding = _binding(signal)
    subject = str(signal.get("subject") or "")
    occurrence_text = str(
        signal.get("occurrence") or signal.get("started_at") or _nested(signal, "extra", "started_at")
    )
    occurrence = _time(occurrence_text)
    if not all((tenant, binding, subject, occurrence_text)) or occurrence is None:
        return None

    candidates: list[dict[str, Any]] = []
    for row in rows:
        if row.get("tenant") != tenant or row.get("binding") != binding:
            continue
        if row.get("verdict") != VERDICT_KEPT or _row_subject(row) != subject:
            continue
        created = _time(row.get("created_at"))
        if created is None:
            continue
        age = (occurrence - created).total_seconds()
        if age < 0 or age > within_seconds or not undo_state(row, now=occurrence).undoable:
            continue
        candidates.append(row)
    if len(candidates) != 1:
        return None

    original = ChangeUnit.from_dict(candidates[0])
    ref = str(signal.get("ref") or occurrence_text)
    digest = sha256(f"{original.id}|{ref}|{occurrence_text}".encode("utf-8")).hexdigest()
    return ChangeUnit(
        intent={
            "summary": f"信号触发的回滚:{signal.get('title') or subject}",
            "rollback_of": original.id,
            "signal": {
                "source": str(signal.get("source") or ""),
                "subject": subject,
                "ref": ref,
                "occurrence": occurrence_text,
            },
        },
        effect=original.effect,
        created_at=original.created_at,
        tenant=original.tenant,
        repo=original.repo,
        binding=original.binding,
        incident_id=str(signal.get("incident_id") or original.incident_id),
        idempotency_key=f"signal.rollback:{digest}",
        handle=original.handle,
        window=original.window,
    )


__all__ = ["rollback_candidate_for_signal"]
