# tests/test_integration/test_automation_routes.py
"""持续自动化接口:提议与批准是两条权限,批准要重新核一遍事实。

这一组的判据都在"谁能不能"上,不在"存没存下来":存下来是 `AutomationStore`
的事,这里问的是 —— 没有 `automation.manage` 的人批不了;批准者放不出自己没有的
权限;这个部署里没声明的能力批不下来;撤销之后不能再批准。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from engine.ai import automation as domain
from engine.ai.automation import AutomationStore


class MemoryStore:
    def __init__(self):
        self.data = {}

    async def load(self):
        return self.data

    async def put(self, scope, values, by="", tenant=""):
        bucket = self.data.setdefault(tenant, {}).setdefault(scope, {})
        bucket.update(values)
        return bucket


class Registry:
    def __init__(self):
        self._manifests = {
            "ops": SimpleNamespace(name="ops", version="1.0.0", capabilities=[])
        }

    def declared_effects(self):
        return {"compose.scale": {"args": ["service", "replicas"]}}

    def names(self):
        return list(self._manifests)

    def manifest(self, name):
        return self._manifests[name]


@pytest.fixture
def env(monkeypatch):
    from engine.api.routes import automations as routes

    store = AutomationStore(MemoryStore())
    registry = Registry()
    monkeypatch.setattr(routes, "default_store", lambda: store)
    monkeypatch.setattr(routes, "registry", registry)
    monkeypatch.setattr(routes, "workspace_access", lambda _request: "acme")
    monkeypatch.setattr(routes, "identity_of", lambda _request: None)
    monkeypatch.setattr(routes, "by_of", lambda _request, _declared: "值班人")

    async def no_audit(*args, **kwargs):
        return None

    monkeypatch.setattr(routes, "_audit", no_audit)
    domain.reset_store()
    yield SimpleNamespace(routes=routes, store=store, monkeypatch=monkeypatch)
    domain.reset_store()


class Actor:
    def __init__(self, permissions, scope="operate"):
        self.name = "值班人"
        self.permissions = frozenset(permissions)
        self.scope = scope
        self.static = False
        self.bindings = frozenset()


class Request:
    client = None


def _body(**overrides):
    from engine.api.schemas import AutomationCreateDTO

    values = {
        "capabilities": ["compose.scale"],
        "reason": "无状态服务掉副本时先补回来",
        "binding": "prod",
    }
    values.update(overrides)
    return AutomationCreateDTO(**values)


def test_proposing_is_not_approving(env):
    created = asyncio.run(env.routes.create_automation(_body(), Request()))
    assert created.status == domain.STATUS_PROPOSED
    assert created.approved_by == ""
    assert created.remaining == created.max_actions


def test_high_risk_capabilities_are_rejected_at_proposal_time(env):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as caught:
        asyncio.run(
            env.routes.create_automation(_body(capabilities=["compose.delete"]), Request())
        )
    assert caught.value.status_code == 422


def test_approving_needs_the_permission_and_the_powers(env):
    from fastapi import HTTPException

    created = asyncio.run(env.routes.create_automation(_body(), Request()))

    # 有 automation.manage,但没有 compose.scale 需要的 changes.execute:批不下来
    env.monkeypatch.setattr(
        env.routes, "actor_of", lambda _request: Actor({"automation.manage"})
    )
    with pytest.raises(HTTPException) as caught:
        asyncio.run(env.routes.approve_automation(created.id, Request(), None))
    assert caught.value.status_code == 403
    assert "权限不足" in caught.value.detail

    env.monkeypatch.setattr(
        env.routes,
        "actor_of",
        lambda _request: Actor({"automation.manage", "changes.execute"}),
    )
    approved = asyncio.run(env.routes.approve_automation(created.id, Request(), None))
    assert approved.status == domain.STATUS_ACTIVE
    assert approved.approved_by == "值班人"


def test_an_unknown_capability_cannot_be_approved(env):
    from fastapi import HTTPException

    created = asyncio.run(
        env.routes.create_automation(_body(capabilities=["service.restart"]), Request())
    )
    env.monkeypatch.setattr(
        env.routes,
        "actor_of",
        lambda _request: Actor({"automation.manage", "changes.execute"}),
    )
    with pytest.raises(HTTPException) as caught:
        asyncio.run(env.routes.approve_automation(created.id, Request(), None))
    assert caught.value.status_code == 409
    assert "没有声明" in caught.value.detail


def test_revoking_is_final_through_the_api(env):
    from fastapi import HTTPException

    env.monkeypatch.setattr(
        env.routes,
        "actor_of",
        lambda _request: Actor({"automation.manage", "changes.execute"}),
    )
    created = asyncio.run(env.routes.create_automation(_body(), Request()))
    asyncio.run(env.routes.approve_automation(created.id, Request(), None))
    revoked = asyncio.run(env.routes.revoke_automation(created.id, Request(), None))
    assert revoked.status == domain.STATUS_REVOKED
    with pytest.raises(HTTPException) as caught:
        asyncio.run(env.routes.approve_automation(created.id, Request(), None))
    assert caught.value.status_code == 409


def test_pausing_then_approving_again_is_allowed(env):
    env.monkeypatch.setattr(
        env.routes,
        "actor_of",
        lambda _request: Actor({"automation.manage", "changes.execute"}),
    )
    created = asyncio.run(env.routes.create_automation(_body(), Request()))
    asyncio.run(env.routes.approve_automation(created.id, Request(), None))
    paused = asyncio.run(env.routes.pause_automation(created.id, Request(), None))
    assert paused.status == domain.STATUS_PAUSED
    resumed = asyncio.run(env.routes.approve_automation(created.id, Request(), None))
    assert resumed.status == domain.STATUS_ACTIVE


def test_the_permission_catalog_offers_the_review_permission():
    from engine.auth import PERMISSIONS

    assert "automation.manage" in PERMISSIONS
