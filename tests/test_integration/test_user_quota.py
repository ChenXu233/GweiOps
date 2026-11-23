# tests/test_integration/test_user_quota.py
"""按人配额覆盖与人工效果出口。"""

from __future__ import annotations

import asyncio
import uuid

import pytest

from engine.quota.store import Limit, QuotaExceeded


def test_zero_limit_blocks_only_that_user(monkeypatch):
    from engine.quota import limits_for_user
    from engine.quota import store as quota_store
    from engine.shared.config import config

    blocked = str(uuid.uuid4())
    other = str(uuid.uuid4())

    async def no_usage(*args):
        return 0

    monkeypatch.setattr(quota_store, "used_since", no_usage)
    config.apply_stored({f"user:{blocked}": {"quota": {"agent_runs": "0/5h"}}})
    try:
        assert limits_for_user(blocked, "acme")["agent_runs"].amount == 0
        assert limits_for_user(blocked, "acme")["agent_runs"].window_hours == 5
        assert limits_for_user(other, "acme")["agent_runs"].amount > 0
        with pytest.raises(QuotaExceeded, match="agent_runs"):
            asyncio.run(quota_store.check("user", blocked, "agent_runs", "acme"))
        assert asyncio.run(quota_store.check("user", other, "agent_runs", "acme")).used == 0
    finally:
        config.apply_stored({})


def test_approve_gate_runs_before_effect_execution(monkeypatch):
    from engine.api.routes import changes as routes

    latest = {
        "verdict": "blocked",
        "intent": {},
        "effect": {"task": "run", "args": {}, "undo_task": "undo"},
        "binding": "prod",
    }

    class Ledger:
        async def history(self, *args, **kwargs):
            return [latest]

    async def latest_or_404(*args):
        return Ledger(), latest

    async def no_project(*args):
        return ""

    async def denied(*args):
        raise QuotaExceeded(Limit("agent_runs", 0, 5), 0)

    called = []

    async def approve(*args, **kwargs):
        called.append(True)

    monkeypatch.setattr(routes, "workspace_access", lambda _request: "acme")
    monkeypatch.setattr(routes, "by_of", lambda _request, by: by)
    monkeypatch.setattr(routes, "require", lambda *args: None)
    monkeypatch.setattr(routes, "_project_of", no_project)
    monkeypatch.setattr(routes, "_latest_or_404", latest_or_404)
    monkeypatch.setattr(routes, "_check_user_quota", denied)
    monkeypatch.setattr(routes, "approve", approve)

    with pytest.raises(QuotaExceeded):
        asyncio.run(routes.approve_change("unit", object()))
    assert called == []


def test_user_gate_uses_person_id_not_static_actor_name(monkeypatch):
    from types import SimpleNamespace

    from engine.api.routes import changes as routes
    from engine.quota import store as quota_store

    person = str(uuid.uuid4())
    seen = []

    async def check(kind, subject, resource, tenant):
        seen.append((kind, subject, resource, tenant))

    monkeypatch.setattr(quota_store, "check", check)
    monkeypatch.setattr(
        routes,
        "actor_of",
        lambda _request: SimpleNamespace(person_id=person, user_id="membership"),
    )
    asyncio.run(routes._check_user_quota(object(), "acme"))
    assert seen == [("user", person, "agent_runs", "acme")]
