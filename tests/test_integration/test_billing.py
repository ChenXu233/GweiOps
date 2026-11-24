# tests/test_integration/test_billing.py
"""月度账单逐条对账、LLM 持久化计量与差异清单。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from engine.billing.metering import llm_resource, record_llm_tokens
from engine.billing.service import build_bill, month_range
from engine.db.base import Base
from engine.db.models import ChangeEvent, QuotaUsage, Tenant
from engine.llm.client import LLMService
from engine.llm.tenancy import reset_llm_tenant, use_llm_tenant
from engine.shared.metrics import Metric


def _sessions():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    async def init():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(init())
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)()


def test_month_range_is_strict():
    start, end, _ = month_range("2026-11")
    assert start == datetime(2026, 11, 1, tzinfo=timezone.utc)
    assert end == datetime(2026, 12, 1, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        month_range("2026-11-01")
    with pytest.raises(ValueError):
        month_range("2026-1")


def test_monthly_bill_links_every_line_and_lists_mismatches(monkeypatch):
    session = _sessions()
    acme, beta = uuid.uuid4(), uuid.uuid4()
    now = datetime.now(timezone.utc)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    inside = month_start + timedelta(days=1)
    before = month_start - timedelta(days=1)
    model = "model-a"

    async def seed():
        session.add_all([Tenant(id=acme, slug="acme", name="Acme"), Tenant(id=beta, slug="beta", name="Beta")])
        session.add_all(
            [
                ChangeEvent(
                    id=1,
                    unit_id="u1",
                    tenant="acme",
                    binding="local",
                    verdict="kept",
                    idempotency_key="k1",
                    created_at=inside.isoformat(),
                    payload={"effect": {"capability": "compose.scale"}},
                ),
                ChangeEvent(
                    id=2,
                    unit_id="u2",
                    tenant="acme",
                    binding="local",
                    verdict="unknown",
                    idempotency_key="k2",
                    created_at=inside.isoformat(),
                    payload={"effect": {}},
                ),
                ChangeEvent(
                    id=3,
                    unit_id="old",
                    tenant="acme",
                    binding="local",
                    verdict="kept",
                    idempotency_key="old",
                    created_at=before.isoformat(),
                    payload={"effect": {"capability": "compose.scale"}},
                ),
                ChangeEvent(
                    id=4,
                    unit_id="other",
                    tenant="beta",
                    binding="local",
                    verdict="kept",
                    idempotency_key="other",
                    created_at=inside.isoformat(),
                    payload={"effect": {"capability": "compose.scale"}},
                ),
            ]
        )
        session.add_all(
            [
                QuotaUsage(
                    id=1,
                    subject_kind="tenant",
                    subject_id=acme,
                    resource=llm_resource(model),
                    amount=120,
                    used_at=inside,
                ),
                QuotaUsage(
                    id=2,
                    subject_kind="tenant",
                    subject_id=acme,
                    resource="workflow.run",
                    amount=99,
                    used_at=inside,
                ),
                QuotaUsage(
                    id=3,
                    subject_kind="tenant",
                    subject_id=beta,
                    resource=llm_resource(model),
                    amount=999,
                    used_at=inside,
                ),
            ]
        )
        await session.commit()

    asyncio.run(seed())
    monkeypatch.setattr(
        "engine.billing.service.metrics.snapshot",
        lambda prefix: [
            Metric(name="gwei_llm_tokens_total", value=100, labels={"model": model}),
            Metric(name="gwei_llm_tokens_total", value=50, labels={"model": "model-b"}),
        ],
    )
    bill = asyncio.run(build_bill("acme", now.strftime("%Y-%m"), lambda: session))
    assert bill["totals"] == {"change_events": 2, "llm_events": 1, "llm_tokens": 120}
    assert [line["id"] for line in bill["lines"]] == ["change:1", "change:2", "llm:1"]
    assert bill["lines"][0]["evidence"]["unit_id"] == "u1"
    assert bill["lines"][2]["evidence"]["usage_id"] == 1
    reasons = " ".join(item["reason"] for item in bill["mismatches"])
    assert "缺少 effect.capability" in reasons
    assert "可能重启" in reasons
    values = {(item["resource"], item["expected"], item["actual"]) for item in bill["mismatches"]}
    assert (llm_resource(model), 100, 120) in values
    assert (llm_resource("model-b"), 50, 0) in values


def test_llm_metering_is_persistent_and_tenant_scoped(monkeypatch):
    session = _sessions()
    monkeypatch.setattr("engine.billing.metering.quota_store.async_session_factory", lambda: session)
    acme = uuid.uuid4()
    session.add(Tenant(id=acme, slug="acme", name="Acme"))

    async def run():
        await session.commit()
        assert await record_llm_tokens("acme", "model-a", 7)
        assert not await record_llm_tokens("missing", "model-a", 7)
        rows = (await session.execute(__import__("sqlalchemy").select(QuotaUsage))).scalars().all()
        assert len(rows) == 1
        assert rows[0].amount == 7
        assert rows[0].subject_id == acme

    asyncio.run(run())
    assert len(llm_resource("x" * 100)) <= 64


def test_real_llm_results_are_metered_with_call_tenant(monkeypatch):
    service = LLMService(api_key="test-key", model="model-a")
    service.enabled = True
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=[]))],
        usage=SimpleNamespace(total_tokens=7),
    )
    monkeypatch.setattr("engine.llm.client.acompletion", AsyncMock(return_value=response))
    meter = AsyncMock(return_value=True)
    monkeypatch.setattr("engine.billing.metering.record_llm_tokens", meter)

    async def run():
        token = use_llm_tenant("acme")
        try:
            await service.call("system", "user")
            await service.call_with_tools([], [])
        finally:
            reset_llm_tenant(token)

    asyncio.run(run())
    assert meter.await_count == 2
    meter.assert_any_await("acme", "model-a", 7)


def test_billing_api_returns_contract(monkeypatch):
    from engine.api.routes import billing as routes

    payload = {
        "tenant": "acme",
        "month": "2026-11",
        "lines": [
            {
                "id": "change:1",
                "kind": "change",
                "resource": "compose.scale",
                "quantity": 1,
                "unit": "effect",
                "occurred_at": "2026-11-02T00:00:00+00:00",
                "evidence": {"event_id": 1},
            }
        ],
        "mismatches": [],
        "totals": {"change_events": 1, "llm_events": 0, "llm_tokens": 0},
    }
    monkeypatch.setattr(routes, "build_bill", AsyncMock(return_value=payload))
    monkeypatch.setattr(routes, "require", lambda *args: None)
    monkeypatch.setattr(routes, "workspace_access", lambda _request: "acme")
    app = FastAPI()
    app.include_router(routes.router)
    response = TestClient(app).get("/api/billing/2026-11")
    assert response.status_code == 200, response.text
    assert response.json()["lines"][0]["evidence"]["event_id"] == 1


@pytest.mark.skipif(
    not __import__("os").environ.get("GWEI_TEST_DATABASE_URL"),
    reason="需要 GWEI_TEST_DATABASE_URL 指向可写的 Postgres",
)
@pytest.mark.asyncio
async def test_postgres_monthly_bill_uses_real_usage_and_ledger(monkeypatch):
    import os

    import sqlalchemy as sa
    from tests.test_integration.test_isolation_live import _ensure_schema

    fresh = await asyncio.to_thread(_ensure_schema)
    async_url = sa.engine.make_url(fresh).set(
        drivername="postgresql+asyncpg"
    ).render_as_string(hide_password=False)
    async_engine = create_async_engine(async_url)
    sessions = async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr("engine.billing.metering.quota_store.async_session_factory", sessions)
    now = datetime.now(timezone.utc)
    try:
        async with sessions() as session:
            session.add(Tenant(id=uuid.uuid4(), slug="acme", name="Acme"))
            session.add(
                ChangeEvent(
                    unit_id="real-u1",
                    tenant="acme",
                    binding="local",
                    verdict="kept",
                    idempotency_key="real-u1",
                    created_at=now.isoformat(),
                    payload={"effect": {"capability": "compose.scale"}},
                )
            )
            await session.commit()
        assert await record_llm_tokens("acme", "model-a", 11)
        bill = await build_bill("acme", now.strftime("%Y-%m"), sessions)
        assert bill["totals"] == {"change_events": 1, "llm_events": 1, "llm_tokens": 11}
        assert {line["kind"] for line in bill["lines"]} == {"change", "llm"}
        assert all(line["evidence"] for line in bill["lines"])
    finally:
        await async_engine.dispose()
        drop = sa.create_engine(
            sa.engine.make_url(os.environ["GWEI_TEST_DATABASE_URL"]).set(database="gwei_admin"),
            isolation_level="AUTOCOMMIT",
        )
        database = sa.engine.make_url(fresh).database
        try:
            with drop.connect() as conn:
                conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{database}"'))
        finally:
            drop.dispose()
