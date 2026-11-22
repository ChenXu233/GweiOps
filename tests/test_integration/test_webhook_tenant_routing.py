# tests/test_integration/test_webhook_tenant_routing.py
"""真实来源投递只能进入仓库的唯一接入工作区。"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from engine.api.routes import webhook as webhook_mod


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows


class _Session:
    """执行真实 Select,按测试队列返回答复并保留查询供身份断言。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return _Result(response)


def _issue(repo: str, number: int) -> dict:
    owner, name = repo.split("/", 1)
    return {
        "action": "opened",
        "repository": {"id": 100 + number, "name": name, "owner": {"login": owner}},
        "issue": {"id": 200 + number, "number": number, "title": "路由", "body": "正文"},
        "sender": {"login": "octocat"},
    }


def _post(client: TestClient, repo: str, number: int, delivery: str):
    body = json.dumps(_issue(repo, number), separators=(",", ":")).encode()
    signature = hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    return client.post(
        "/webhook/github",
        content=body,
        headers={
            "X-GitHub-Event": "issues",
            "X-GitHub-Delivery": delivery,
            "X-Hub-Signature-256": f"sha256={signature}",
        },
    )


def _client(monkeypatch, session, captured, dedup_keys):
    import importlib

    from engine.shared.config import config

    plugin = importlib.import_module("plugins.builtin.adapters.github-app.plugin")
    handlers = importlib.import_module("plugins.builtin.adapters.github-app.handlers")
    adapter = plugin.GitHubAppAdapter()
    adapter.config = SimpleNamespace(webhook_secret="s3cret")
    adapter.webhook_handler = handlers.WebhookHandler(adapter.config)
    monkeypatch.setattr(webhook_mod, "source_adapter", lambda _: adapter)
    monkeypatch.setattr(config.settings, "default_tenant_slug", "default-must-not-win")
    scopes = []

    @asynccontextmanager
    async def fake_connecting(scope):
        scopes.append(scope)
        yield session

    monkeypatch.setattr(webhook_mod, "connecting", fake_connecting)

    async def enqueue(prefix, workflow, delivery_id, payload):
        captured.append((prefix, delivery_id, payload))
        return {"status": "queued", "workflow_id": f"{prefix}-{delivery_id}"}

    async def dedup(key, ttl):
        dedup_keys.append(key)
        return True

    monkeypatch.setattr(webhook_mod, "_enqueue_workflow", enqueue)
    monkeypatch.setattr(webhook_mod, "dedup_once", dedup)
    app = FastAPI()
    app.include_router(webhook_mod.router)
    return TestClient(app), scopes


def test_real_github_deliveries_route_to_each_connected_workspace(monkeypatch):
    session = _Session([["acme"], ["beta"]])
    captured, dedup_keys = [], []
    client, scopes = _client(monkeypatch, session, captured, dedup_keys)

    first = _post(client, "acme/api", 1, "delivery-a")
    second = _post(client, "acme/web", 2, "delivery-b")

    assert first.status_code == second.status_code == 200
    assert first.json()["status"] == second.json()["status"] == "queued"
    assert [item[2]["tenant_slug"] for item in captured] == ["acme", "beta"]
    assert [item[2]["repo_full_name"] for item in captured] == ["acme/api", "acme/web"]
    assert [item[2]["source_adapter"] for item in captured] == ["github", "github"]
    assert scopes == ["*", "*"]
    params = [dict(statement.compile().params) for statement in session.statements]
    assert [item["source_1"] for item in params] == ["github", "github"]
    assert [item["name_1"] for item in params] == ["acme/api", "acme/web"]
    assert "default-must-not-win" not in repr(captured + dedup_keys)


def test_unconnected_delivery_has_no_dedup_or_workflow_side_effects(monkeypatch):
    captured, dedup_keys = [], []
    client, _ = _client(monkeypatch, _Session([[]]), captured, dedup_keys)

    resp = _post(client, "stranger/repo", 3, "delivery-unconnected")

    assert resp.status_code == 200
    assert resp.json()["status"] == "unconnected"
    assert captured == []
    assert dedup_keys == []


@pytest.mark.parametrize(
    "response",
    [RuntimeError("database unavailable"), ["acme", "beta"]],
    ids=["query-failure", "ambiguous-ownership"],
)
def test_routing_failures_never_fall_back_to_the_default_tenant(monkeypatch, response):
    captured, dedup_keys = [], []
    client, _ = _client(monkeypatch, _Session([response]), captured, dedup_keys)

    resp = _post(client, "acme/api", 4, "delivery-fail-closed")

    assert resp.status_code == 200
    assert resp.json()["status"] == "unconnected"
    assert captured == []
    assert dedup_keys == []


@pytest.mark.skipif(
    not os.environ.get("GWEI_TEST_DATABASE_URL"),
    reason="需要 GWEI_TEST_DATABASE_URL 指向可写的 Postgres",
)
def test_postgres_repository_routing_is_unique_and_fail_closed(monkeypatch):
    """门控:真实 Postgres 上验证两个接入方、未接入与重复归属。"""

    import asyncio
    import uuid

    import sqlalchemy as sa

    import engine.db.models  # noqa: F401 — 注册全部模型
    from engine.db import connecting
    from engine.db.base import Base
    from engine.db.models import Project, Tenant
    from engine.projects.connect import connect
    from engine.shared.config import config

    sync_engine = sa.create_engine(os.environ["GWEI_TEST_DATABASE_URL"])
    Base.metadata.create_all(sync_engine)
    run = uuid.uuid4().hex[:8]
    slugs = [f"route-a-{run}", f"route-b-{run}"]
    ids = []
    monkeypatch.setattr(config.settings, "default_tenant_slug", "default-must-not-win")

    async def exercise():
        async with connecting("*") as session:
            for slug in slugs:
                tenant = Tenant(slug=slug, name=slug)
                session.add(tenant)
                await session.flush()
                ids.append(tenant.id)
            await connect(session, ids[0], "github", f"routing-{run}/api")
            await connect(session, ids[1], "github", f"routing-{run}/web")
            await connect(session, ids[0], "github", f"routing-{run}/shared")
            await connect(session, ids[1], "github", f"routing-{run}/shared")
            await session.commit()

        assert await webhook_mod._route_delivery("github", f"routing-{run}/api") == (
            slugs[0],
            "github",
            f"routing-{run}/api",
        )
        assert await webhook_mod._route_delivery("github", f"routing-{run}/web") == (
            slugs[1],
            "github",
            f"routing-{run}/web",
        )
        assert await webhook_mod._route_delivery("github", f"routing-{run}/missing") is None
        assert await webhook_mod._route_delivery("github", f"routing-{run}/shared") is None

        async with connecting("*") as session:
            for row in list((await session.execute(sa.select(Project))).scalars()):
                if row.tenant_id in ids:
                    await session.delete(row)
            for row in list((await session.execute(sa.select(Tenant))).scalars()):
                if row.id in ids:
                    await session.delete(row)
            await session.commit()

    try:
        asyncio.run(exercise())
    finally:
        sync_engine.dispose()
