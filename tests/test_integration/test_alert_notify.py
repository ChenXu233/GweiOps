# tests/test_integration/test_alert_notify.py
"""通知:有通道才叫通知,没有就如实写进事故。"""

from __future__ import annotations

import asyncio

from engine.incidents.notify import build_notification, send_notification


def test_rolled_back_notification_says_what_happened():
    note = build_notification(
        incident_id="inc-1",
        title="cpu high on web-01",
        reason="观察窗不通过,已撤销",
        location={"kind": "server", "ref": "web-01"},
        rolled_back=True,
    )
    assert note["title"].startswith("[已自动撤销]")
    assert "server web-01" in note["body"]
    assert note["severity"] == "critical"
    assert note["rolled_back"] is True


def test_unlocated_incident_says_so_instead_of_a_blank_scope():
    note = build_notification(
        incident_id="inc-2",
        title="disk full",
        reason="没有资源的身份字段能对上这些标签",
        location={"kind": "none"},
    )
    assert "未能定位到资源" in note["body"]
    assert note["severity"] == "warning"


def test_without_a_channel_it_says_nobody_was_notified():
    note = build_notification(incident_id="inc-3", title="t", reason="r")
    result = asyncio.run(send_notification(note))
    assert result["sent"] is False
    assert "只写进事故报告" in result["reason"]
    assert result["notification"] == note


def test_a_provider_receives_the_notification():
    note = build_notification(incident_id="inc-4", title="t", reason="r")
    seen = {}

    async def sender(capability, payload):
        seen["capability"] = capability
        seen["payload"] = payload
        return {"ok": True}

    result = asyncio.run(send_notification(note, sender=sender))
    assert result["sent"] is True
    assert seen["capability"] == "notify.send"
    assert seen["payload"]["incident_id"] == "inc-4"


def test_a_failing_provider_is_not_reported_as_sent():
    note = build_notification(incident_id="inc-5", title="t", reason="r")

    async def sender(capability, payload):
        raise RuntimeError("slack down")

    result = asyncio.run(send_notification(note, sender=sender))
    assert result["sent"] is False
    assert "slack down" in result["reason"]
