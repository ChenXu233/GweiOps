# tests/test_integration/test_incident_filters.py
"""9.21:事故视图要能按状态、服务、资源筛。

筛在返回之前做,所以"筛出 3 条"是真的 3 条,不是"最近 50 条里恰好 3 条"。
"""

from __future__ import annotations

import asyncio

from engine.api.routes.incidents import list_incidents


class _Store:
    def __init__(self, rows):
        self._rows = rows

    async def list(self, *, tenant="", limit=50):
        return list(self._rows[:limit])


ROWS = [
    {
        "id": "a",
        "status": "open",
        "severity": "critical",
        "owner": "alice",
        "environment": "prod",
        "location": {"kind": "service", "ref": "gwei-acceptance", "name": "gwei-acceptance"},
    },
    {
        "id": "b",
        "status": "closed",
        "severity": "warning",
        "owner": "bob",
        "environment": "staging",
        "location": {"kind": "service", "ref": "billing", "name": "billing"},
    },
    {"id": "c", "status": "closed", "severity": "", "owner": "", "environment": "", "location": {}},
]


async def _run(monkeypatch, **filters):
    import engine.api.routes.incidents as module

    monkeypatch.setattr(module, "create_incident_store", lambda: _Store(ROWS))
    monkeypatch.setattr(module, "workspace_access", lambda request: "")
    result = await list_incidents(object(), **filters)
    return [row.id for row in result.items]


def test_status_filter(monkeypatch):
    assert asyncio.run(_run(monkeypatch, status="open")) == ["a"]


def test_service_filter(monkeypatch):
    assert asyncio.run(_run(monkeypatch, service="gwei-acceptance")) == ["a"]


def test_resource_filter_matches_name_too(monkeypatch):
    assert asyncio.run(_run(monkeypatch, resource="billing")) == ["b"]


def test_filters_combine(monkeypatch):
    assert asyncio.run(_run(monkeypatch, status="closed", service="billing")) == ["b"]
    assert asyncio.run(_run(monkeypatch, status="open", service="billing")) == []


def test_no_filter_returns_everything(monkeypatch):
    assert asyncio.run(_run(monkeypatch)) == ["a", "b", "c"]


def test_severity_owner_and_environment_filters(monkeypatch):
    assert asyncio.run(_run(monkeypatch, severity="critical")) == ["a"]
    assert asyncio.run(_run(monkeypatch, owner="bob")) == ["b"]
    assert asyncio.run(_run(monkeypatch, environment="prod")) == ["a"]
    assert asyncio.run(_run(monkeypatch, severity="critical", environment="staging")) == []
