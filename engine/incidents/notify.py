# engine/incidents/notify.py
"""撤销或转人工之后要有人知道 —— 但没有通知通道时不许假装已经通知过了。

告警来源(Alertmanager)本身没有话题可回评:通知走 `notify.send` 能力,
谁提供由部署决定。没有提供者时,通知原文写进事故报告,并注明"没有人收到"。
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable

LOOKUP_ERROR = LookupError


def build_notification(
    *,
    incident_id: str,
    title: str,
    reason: str,
    location: dict[str, Any] | None = None,
    rolled_back: bool = False,
) -> dict[str, Any]:
    """一条可读的通知;字段稳定,换通道也不用改上游。"""
    where = str((location or {}).get("ref") or "")
    kind = str((location or {}).get("kind") or "none")
    if kind in ("server", "service") and where:
        scope = f"{kind} {where}"
    else:
        scope = "未能定位到资源"
    verdict = "已自动撤销" if rolled_back else "需要人工接手"
    return {
        "incident_id": incident_id,
        "title": f"[{verdict}] {title}"[:180],
        "body": f"{scope};{reason}"[:1000],
        "severity": "critical" if rolled_back else "warning",
        "rolled_back": rolled_back,
        "location": where,
    }


async def send_notification(
    notification: dict[str, Any],
    *,
    sender: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """尝试发出去;没有通道时如实返回,不把"记录了"说成"通知了"。"""
    if sender is None:
        return {
            "sent": False,
            "reason": "这个部署没有 notify.send 提供者,通知只写进事故报告",
            "notification": notification,
        }
    try:
        result = await sender("notify.send", notification)
    except LookupError:
        return {
            "sent": False,
            "reason": "没有插件声明 notify.send,通知只写进事故报告",
            "notification": notification,
        }
    except Exception as exc:  # noqa: BLE001 - 发送失败不是"发过了"
        return {
            "sent": False,
            "reason": f"通知发送失败:{type(exc).__name__}: {exc}"[:200],
            "notification": notification,
        }
    return {"sent": True, "result": result, "notification": notification}


__all__ = ["build_notification", "send_notification"]
