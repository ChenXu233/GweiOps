# tests/test_integration/test_goals.py
"""Goal/SetupPlan 的事实、过期重查与管理员协作。"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from engine.db.base import Base
from engine.db.models import Tenant
from engine.db.tenancy import isolated_tables
from engine.goals.planner import GoalPlanner, SetupError, parse_goal
from engine.goals.requests import complete_admin_request, create_admin_request, list_admin_requests
from engine.goals.service import WorkspaceSetupFacts
from engine.plugin_manager.base import PluginType
from engine.plugin_manager.manifest import Manifest


@pytest.fixture(autouse=True)
def clear_goal_cache():
    GoalPlanner._shared_cache.clear()
    yield
    GoalPlanner._shared_cache.clear()


def _manifest():
    return Manifest(
        name="source",
        version="1.0.0",
        type=PluginType.ADAPTER,
        description="source",
        class_name="Source",
        setup={
            "goal": "source-connect",
            "title": "Connect source",
            "steps": [
                {
                    "id": "credentials",
                    "title": "Configure credentials",
                    "form": {"scope": "source"},
                    "check": {"kind": "always", "value": True},
                    "action": {"route": "/signals"},
                },
                {
                    "id": "connect",
                    "title": "Connect repository",
                    "requires": ["credentials"],
                    "check": {"kind": "repo_connected"},
                    "admin_permission": "changes.approve",
                    "form": {"fields": [{"name": "repo"}]},
                },
            ],
        },
    )


class _Facts:
    def __init__(self):
        self.repos = 0
        self.allowed = False
        self.calls = 0

    def check(self, kind, tenant, declaration):
        self.calls += 1
        if kind == "always":
            return self.calls > 1
        if kind == "repo_connected":
            return self.repos > 0
        return None

    def has_permission(self, permission, tenant):
        return self.allowed


def test_plan_recommends_one_action_and_rechecks_stale_facts(monkeypatch):
    facts = _Facts()
    planner = GoalPlanner(parse_goal(_manifest()), facts, max_age_s=1)
    first = planner.plan("acme")
    assert first["recommended_action"]["key"] == "credentials"
    assert first["steps"][1]["status"] == "blocked"

    now = [1000.0]
    monkeypatch.setattr("engine.goals.planner.time.time", lambda: now[0])
    second = planner.recheck("acme", "connect")
    assert second["recommended_action"]["key"] == "admin-request"
    now[0] += 5
    stale = planner.plan("acme")
    assert stale["stale"] is True
    calls = facts.calls
    refreshed = planner.recheck("acme", "connect")
    assert refreshed["stale"] is False
    assert facts.calls > calls


def test_missing_permission_becomes_a_trackable_admin_request():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    acme, beta = uuid.uuid4(), uuid.uuid4()

    async def run():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)()
        session.add_all(
            [Tenant(id=acme, slug="acme", name="Acme"), Tenant(id=beta, slug="beta", name="Beta")]
        )
        await session.flush()
        first, created = await create_admin_request(
            session,
            tenant_id=acme,
            goal="source-connect",
            step="connect",
            permission="changes.approve",
        )
        second, again = await create_admin_request(
            session,
            tenant_id=acme,
            goal="source-connect",
            step="connect",
            permission="changes.approve",
        )
        assert created is True and again is False and first.id == second.id
        assert await list_admin_requests(session, beta) == []
        completed = await complete_admin_request(session, acme, first.id)
        assert completed.status == "completed"
        await session.commit()

    asyncio.run(run())
    assert "admin_requests" in isolated_tables()


def test_setup_verification_reads_incidents_by_tenant_slug(monkeypatch):
    """事故按 slug 落库。按 tenant_id 查会 AttributeError —— 首屏 /api/bootstrap 直接 500。"""
    from engine.db.models import Incident
    from engine.goals import service as goals_service

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    async def run():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        async with factory() as session:
            session.add(Tenant(id=uuid.uuid4(), slug="acme", name="Acme"))
            session.add(
                Incident(
                    id="inc-acme",
                    tenant="acme",
                    status="closed",
                    verification={"status": "passed", "pr": {"created": True}},
                )
            )
            await session.commit()
        monkeypatch.setattr(goals_service, "async_session_factory", factory)
        request = SimpleNamespace(scope={})
        tenant_row, repos, issues = await goals_service.tenant_context(request, "acme")
        await engine.dispose()
        return tenant_row, repos, issues, request.scope.get("setup_verification")

    tenant_row, repos, issues, verification = asyncio.run(run())
    assert tenant_row.slug == "acme"
    assert repos == 0 and issues == 0
    assert verification["status"] == "passed"


def test_goal_api_returns_declared_plan_and_persistent_admin_request(monkeypatch):
    planner = GoalPlanner(parse_goal(_manifest()), _Facts())
    tenant = Tenant(id=uuid.uuid4(), slug="acme", name="Acme")
    from engine.api.routes import goals as routes

    async def goal(*args):
        return planner, tenant

    async def step(*args):
        return planner, tenant, planner.goal.steps[1]

    monkeypatch.setattr(routes, "_goal", goal)
    monkeypatch.setattr(routes, "_step", step)
    monkeypatch.setattr(routes, "workspace_access", lambda _request: "acme")
    monkeypatch.setattr(routes, "require", lambda *args: None)
    result = asyncio.run(routes.plan("source-connect", object()))
    assert result.goal == "source-connect"
    assert result.steps[1].admin_permission == "changes.approve"

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async def init():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    asyncio.run(init())
    session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)()
    monkeypatch.setattr(routes, "async_session_factory", lambda: session)
    created = asyncio.run(routes.request_admin("source-connect", "connect", object()))
    assert created.permission == "changes.approve"
    assert created.status == "pending"


def test_github_goal_requires_real_pr_and_platform_verification():
    manifest = Manifest.from_yaml(
        Path(__file__).resolve().parents[2] / "plugins/builtin/adapters/github-app/plugin.yaml"
    )
    goal = parse_goal(manifest)
    assert goal.title == "从真实 GitHub Issue 到已核验 PR"
    assert [step.id for step in goal.steps] == [
        "source", "repository", "model", "authorization", "trial"
    ]
    assert goal.steps[0].check["scope"] == "adapter-github-app"
    assert goal.steps[0].check["required"] == ["app_id", "private_key"]
    request = SimpleNamespace(scope={"actor": None, "setup_verification": {}})
    facts = WorkspaceSetupFacts(request, "acme", repos=1, issues=1)
    declaration = dict(goal.steps[-1].check)
    assert facts.check("pr_verified", "acme", declaration) is False
    assert "还没有 PR" in declaration["pending_reason"]

    request.scope["setup_verification"] = {"status": "missing", "pr": {"created": True}}
    assert facts.check("pr_verified", "acme", declaration) is False
    assert declaration["pending_reason"] == "PR 已创建,代码未验证"

    request.scope["setup_verification"] = {"status": "passed", "pr": {"created": True}}
    assert facts.check("pr_verified", "acme", declaration) is True
    assert facts.check("actor_permission", "acme", {"permission": "changes.approve"}) is True


def test_permission_block_precedes_a_successful_fact_check():
    manifest = _manifest()
    manifest.setup["steps"][0]["admin_permission"] = "changes.approve"
    facts = _Facts()
    facts.allowed = False
    facts.repos = 1
    planner = GoalPlanner(parse_goal(manifest), facts)
    plan = planner.plan("acme")
    assert plan["steps"][0]["status"] == "blocked"


def test_goal_list_returns_each_enabled_goal_once(monkeypatch):
    from engine.api.routes import goals as routes

    planner = GoalPlanner(parse_goal(_manifest()), _Facts())

    async def context(*_args):
        return object(), 1, 1

    def goal_planners(*_args):
        yield "source", planner
        yield "source-copy", planner

    monkeypatch.setattr(routes, "workspace_access", lambda _request: "acme")
    monkeypatch.setattr(routes, "require", lambda *args: None)
    monkeypatch.setattr(routes, "tenant_context", context)
    monkeypatch.setattr(routes, "planners", goal_planners)

    listed = asyncio.run(routes.list_goals(object()))
    assert [(item.goal, item.title) for item in listed] == [
        ("source-connect", "Connect source")
    ]


def test_invalid_setup_graph_and_bootstrap_goal_action():
    manifest = _manifest()
    manifest.setup["steps"][1]["requires"] = ["connect"]
    try:
        parse_goal(manifest)
        raise AssertionError("cycle must fail")
    except SetupError as exc:
        assert "循环" in str(exc) or "依赖" in str(exc)

    from engine.api.routes.bootstrap import _recommended

    action = _recommended(
        "acme",
        None,
        object(),
        {"key": "connect", "label": "Connect", "route": "/setup", "reason": "next"},
    )
    assert action.key == "connect"
    assert action.route == "/setup"
