# engine/incidents/evidence.py
"""告警处理前能拿到的证据:清单事实、近期变更、告警自身。

证据只从已经存在的东西里取,不推断、不补全。取不到的那一项写清"取不到",
而不是留空让人以为是"没有异常"。
"""

from __future__ import annotations

from typing import Any, Iterable

SERVICE_FIELDS = ("version", "image", "replicas", "status", "health")
SERVER_FIELDS = ("hostname", "os", "version", "health", "collected_at", "automation_level")


def _brief(value: Any) -> str:
    text = str(value or "").strip()
    return text[:200]


def collect_evidence(
    *,
    location: dict[str, Any],
    resource: dict[str, Any] | None,
    changes: Iterable[dict[str, Any]] = (),
) -> list[dict[str, Any]]:
    """返回按来源分组的证据;每一项都带 source 与 ref,报告里可以逐条展开。"""
    evidence: list[dict[str, Any]] = []
    kind = str(location.get("kind") or "none")

    if kind in ("none", "ambiguous"):
        evidence.append(
            {
                "source": "location",
                "ref": kind,
                "summary": str(location.get("reason") or "告警没有对上任何资源"),
            }
        )
    elif resource is not None:
        attributes = dict(resource.get("attributes") or {})
        fields = SERVER_FIELDS if kind == "server" else SERVICE_FIELDS
        facts = {key: _brief(attributes.get(key)) for key in fields if attributes.get(key) not in (None, "")}
        evidence.append(
            {
                "source": "inventory",
                "ref": str(resource.get("slug") or ""),
                "summary": f"{kind} 清单",
                "facts": facts,
                "stale": bool(attributes.get("stale")) or str(attributes.get("health") or "") == "stale",
            }
        )

    recent = list(changes)[:5]
    if recent:
        evidence.append(
            {
                "source": "ledger",
                "ref": "recent-changes",
                "summary": f"最近 {len(recent)} 次变更",
                "facts": [
                    {
                        "capability": str(item.get("effect", {}).get("capability") or ""),
                        "verdict": str(item.get("verdict") or ""),
                        "at": str(item.get("created_at") or ""),
                    }
                    for item in recent
                ],
            }
        )
    else:
        evidence.append(
            {"source": "ledger", "ref": "recent-changes", "summary": "这个目标上没有变更记录"}
        )

    return evidence


__all__ = ["collect_evidence"]
