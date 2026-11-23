# tests/test_integration/test_resource_model.py
"""通用资源、关系、兼容 API 与工作区隔离。"""

from __future__ import annotations

import asyncio
import uuid

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from engine.api.auth import Actor
from engine.db.base import Base
from engine.db.models import Tenant
from engine.db.tenancy import isolated_tables
from engine.resources import (
    create_resource,
    get_resource,
    link_resources,
    list_resources,
    relations_for,
    scope_chain,
)


def _session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    async def init():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(init())
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)()


def test_resources_relations_scope_and_cross_workspace_isolation():
    session = _session()
    acme, beta = uuid.uuid4(), uuid.uuid4()

    async def run():
        session.add_all(
            [Tenant(id=acme, slug="acme", name="Acme"), Tenant(id=beta, slug="beta", name="Beta")]
        )
        await session.flush()
        project = await create_resource(
            session, tenant_id=acme, kind="project", key="acme", slug="acme", name="Acme"
        )
        repo = await create_resource(
            session,
            tenant_id=acme,
            kind="repository",
            key="github:acme/api",
            slug="github-acme-api",
            name="acme/api",
        )
        server = await create_resource(
            session,
            tenant_id=acme,
            kind="server",
            key="ssh:server-1",
            slug="server-1",
            name="server 1",
            attributes={"address": "127.0.0.1"},
        )
        await create_resource(
            session, tenant_id=beta, kind="server", key="ssh:server-2", slug="server-2", name="other"
        )
        await link_resources(
            session,
            tenant_id=acme,
            from_resource_id=project.id,
            to_resource_id=repo.id,
            kind="contains",
        )
        await session.commit()

        assert len(await list_resources(session, acme)) == 3
        assert len(await list_resources(session, acme, kind="server")) == 1
        assert await get_resource(session, beta, server.id) is None
        assert await relations_for(session, beta, [repo.id]) == []
        relations = await relations_for(session, acme, [repo.id])
        assert len(relations) == 1 and relations[0].kind == "contains"

        repo_scope, project_scope = scope_chain(repo, project)
        actor = Actor(
            token_id="t",
            name="tester",
            tenant="acme",
            scoped_permissions={"changes.approve": frozenset({"acme"})},
        )
        assert actor.allows("changes.approve", repo_scope, project_scope)
        assert not actor.allows("changes.approve", "server-1", "")

    asyncio.run(run())


def test_resource_api_exposes_project_repository_and_new_types(monkeypatch):
    session = _session()
    acme = uuid.uuid4()

    async def seed():
        session.add(Tenant(id=acme, slug="acme", name="Acme"))
        await session.flush()
        project = await create_resource(
            session, tenant_id=acme, kind="project", key="acme", slug="acme", name="Acme"
        )
        repo = await create_resource(
            session,
            tenant_id=acme,
            kind="repository",
            key="github:acme/api",
            slug="github-acme-api",
            name="acme/api",
        )
        await link_resources(
            session,
            tenant_id=acme,
            from_resource_id=project.id,
            to_resource_id=repo.id,
        )
        await create_resource(
            session, tenant_id=acme, kind="environment", key="prod", slug="prod", name="Production"
        )
        await session.commit()

    asyncio.run(seed())
    from engine.api.routes import resources as routes

    monkeypatch.setattr(routes, "async_session_factory", lambda: session)
    monkeypatch.setattr(routes, "workspace_access", lambda _request: "acme")
    monkeypatch.setattr(routes, "require", lambda *args: None)
    result = asyncio.run(routes.list_all(object()))
    assert result.total == 3
    assert {item.kind for item in result.items} == {"project", "repository", "environment"}
    repository = next(item for item in result.items if item.kind == "repository")
    assert repository.relations[0].direction == "incoming"


def test_rls_manifest_and_migration_cover_generic_tables():
    assert {"resources", "resource_relations"} <= set(isolated_tables())
    from pathlib import Path

    migration = Path("engine/migrations/versions/021_resource_model.py").read_text(encoding="utf-8")
    assert "FROM projects" in migration
    assert "FORCE ROW LEVEL SECURITY" in migration
    assert "tenancy_policy_manifest" in migration
