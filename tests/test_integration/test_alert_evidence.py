# tests/test_integration/test_alert_evidence.py
"""证据采集:有就写有,没有就说没有,不拿空当成正常。"""

from __future__ import annotations

from engine.incidents.evidence import collect_evidence


def _server_resource(stale: bool = False) -> dict:
    return {
        "slug": "web-01",
        "attributes": {
            "hostname": "web-01",
            "os": "Debian 12",
            "health": "stale" if stale else "ok",
            "collected_at": "2026-11-20T09:12:00+08:00",
            "automation_level": "L0",
            "stale": stale,
        },
    }


def test_inventory_facts_are_carried_with_the_evidence():
    evidence = collect_evidence(
        location={"kind": "server", "ref": "web-01"}, resource=_server_resource(), changes=[]
    )
    inventory = next(item for item in evidence if item["source"] == "inventory")
    assert inventory["ref"] == "web-01"
    assert inventory["facts"]["hostname"] == "web-01"
    assert inventory["stale"] is False


def test_stale_inventory_is_marked_so_nobody_acts_on_it():
    evidence = collect_evidence(
        location={"kind": "server", "ref": "web-01"}, resource=_server_resource(stale=True), changes=[]
    )
    inventory = next(item for item in evidence if item["source"] == "inventory")
    assert inventory["stale"] is True


def test_no_changes_is_stated_not_left_blank():
    evidence = collect_evidence(
        location={"kind": "server", "ref": "web-01"}, resource=_server_resource(), changes=[]
    )
    ledger = next(item for item in evidence if item["source"] == "ledger")
    assert ledger["summary"] == "这个目标上没有变更记录"


def test_recent_changes_are_summarised_with_verdicts():
    rows = [
        {"effect": {"capability": "compose.release"}, "verdict": "kept", "created_at": "2026-11-29T10:00:00Z"},
        {"effect": {"capability": "compose.release"}, "verdict": "rolled_back", "created_at": "2026-11-29T11:00:00Z"},
    ]
    evidence = collect_evidence(
        location={"kind": "server", "ref": "web-01"}, resource=_server_resource(), changes=rows
    )
    ledger = next(item for item in evidence if item["source"] == "ledger")
    assert ledger["summary"] == "最近 2 次变更"
    assert [item["verdict"] for item in ledger["facts"]] == ["kept", "rolled_back"]


def test_unlocated_alert_records_the_reason():
    evidence = collect_evidence(
        location={"kind": "none", "reason": "没有资源的身份字段能对上这些标签"},
        resource=None,
        changes=[],
    )
    first = evidence[0]
    assert first["source"] == "location"
    assert "没有资源" in first["summary"]
