# tests/test_integration/test_queue_quota.py
"""工作流入队的租户配额门与 429 契约。"""

from __future__ import annotations

import asyncio
import json

import pytest

from engine.quota.store import Limit, QuotaExceeded
from engine.workflows.queue import enqueue_workflow


def test_quota_blocks_only_the_over_limit_tenant_before_dbos(monkeypatch):
    from dbos import DBOS
    from engine.quota import store as quota_store

    checks = []
    writes = []

    async def check(subject_kind, subject, resource, tenant):
        checks.append((subject_kind, subject, resource, tenant))
        if subject == "acme":
            raise QuotaExceeded(Limit(resource, 0, 5), 3)

    async def enqueue(*args):
        writes.append(args)

    monkeypatch.setattr(quota_store, "check", check)
    monkeypatch.setattr(DBOS, "enqueue_workflow_async", enqueue)

    with pytest.raises(QuotaExceeded, match="agent_runs"):
        asyncio.run(enqueue_workflow("gwei-fix", object(), "one", {"tenant_slug": "acme"}))
    assert writes == []

    result = asyncio.run(enqueue_workflow("gwei-fix", object(), "two", {"tenant_slug": "beta"}))
    assert result["status"] == "queued"
    assert result["workflow_id"] == "gwei-fix-two"
    assert len(writes) == 1
    assert checks[0][2] == checks[1][2] == "agent_runs"


def test_triage_can_use_the_issues_quota(monkeypatch):
    from dbos import DBOS
    from engine.quota import store as quota_store

    seen = []

    async def check(_kind, _subject, resource, _tenant):
        seen.append(resource)

    async def enqueue(*args):
        return None

    async def issue_triage_workflow(payload):
        return payload

    monkeypatch.setattr(quota_store, "check", check)
    monkeypatch.setattr(DBOS, "enqueue_workflow_async", enqueue)
    asyncio.run(
        enqueue_workflow("gwei-triage", issue_triage_workflow, "one", {"tenant_slug": "acme"})
    )
    assert seen == ["issues"]


def test_quota_exception_maps_to_429_with_resource_and_reason():
    from engine.api.app import app

    exc = QuotaExceeded(Limit("agent_runs", 0, 5), 3)
    handler = app.exception_handlers[QuotaExceeded]
    response = asyncio.run(handler(None, exc))
    body = json.loads(response.body)
    assert response.status_code == 429
    assert body["quota"] == {
        "resource": "agent_runs",
        "used": 3,
        "limit": 0,
        "window_hours": 5,
    }
    assert "agent_runs" in body["detail"]
    assert "3" in body["detail"]
