# engine/incidents/locate.py
"""把一条告警对到资源上 —— 对不上就说对不上,不硬套最近的机器。

匹配只看告警自己带的标签与资源自己的身份字段:名称、slug、key、主机名与地址。
多个候选同样算对不上:猜一个去动手,比承认不知道更危险。
"""

from __future__ import annotations

from typing import Any, Iterable

SERVER_LABELS = ("server", "host", "hostname", "node", "instance")
SERVICE_LABELS = ("service", "job", "app", "container", "workload")
IDENTITY_FIELDS = ("hostname", "external_id", "key", "slug", "name")


def _labels(signal: dict[str, Any]) -> dict[str, str]:
    """告警标签可能在顶层,也可能在 extra/annotations 里;三处都看。"""
    out: dict[str, str] = {}
    for container in (
        signal.get("extra", {}).get("labels") if isinstance(signal.get("extra"), dict) else {},
        signal.get("labels") if isinstance(signal.get("labels"), dict) else {},
        signal.get("annotations") if isinstance(signal.get("annotations"), dict) else {},
    ):
        for key, value in (container or {}).items():
            if str(value or "").strip():
                out[str(key).lower()] = str(value).strip()
    return out


def _addresses(resource: dict[str, Any]) -> list[str]:
    attributes = resource.get("attributes") or {}
    raw = attributes.get("addresses") or attributes.get("ip") or []
    if isinstance(raw, str):
        return [raw]
    return [str(item) for item in raw if str(item or "").strip()]


def _matches(resource: dict[str, Any], value: str) -> bool:
    needle = value.strip().lower()
    if not needle:
        return False
    haystack = {str(resource.get(field) or "").strip().lower() for field in IDENTITY_FIELDS}
    haystack.update(_addresses(resource))
    attributes = resource.get("attributes") or {}
    for key in ("hostname", "external_id"):
        if attributes.get(key):
            haystack.add(str(attributes[key]).strip().lower())
    haystack.discard("")
    if needle in haystack:
        return True
    # `10.0.0.11:22` 这类地址带端口:也按主机部分比一次
    host = needle.split(":")[0]
    return bool(host) and host in haystack


def locate_signal(
    signal: dict[str, Any], resources: Iterable[dict[str, Any]]
) -> dict[str, Any]:
    """返回 {kind, ref, name, matched_by, evidence} 或 {kind: "none", reason}。"""
    labels = _labels(signal)
    pool = [item for item in resources if isinstance(item, dict)]

    for kind, names in (("server", SERVER_LABELS), ("service", SERVICE_LABELS)):
        for label in names:
            value = labels.get(label, "")
            if not value:
                continue
            hits = [item for item in pool if _matches(item, value)]
            if len(hits) == 1:
                hit = hits[0]
                return {
                    "kind": kind,
                    "ref": str(hit.get("slug") or hit.get("id") or ""),
                    "name": str(hit.get("name") or ""),
                    "matched_by": label,
                    "evidence": {"label_value": value, "resource_kind": str(hit.get("kind") or "")},
                }
            if len(hits) > 1:
                return {
                    "kind": "ambiguous",
                    "reason": f"标签 {label}={value} 命中 {len(hits)} 个资源,不猜",
                    "matched_by": label,
                }

    tried = ", ".join(sorted(labels)) or "(没有标签)"
    return {"kind": "none", "reason": f"没有资源的身份字段能对上这些标签:{tried}"}


__all__ = ["locate_signal"]
