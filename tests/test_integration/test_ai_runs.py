# tests/test_integration/test_ai_runs.py
"""AI Run 的计划、控制、权限交集与证据。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from engine.agent import console
from engine.ai import runs as domain
from engine.ai.runs import AIRunStore, control_run, create_run, execute_run, generate_plan


class Role:
    def __init__(self, permissions=frozenset({"changes.read"}), bindings=frozenset()):
        self.name = "值班人"
        self.permissions = frozenset(permissions)
        self.bindings = frozenset(bindings)
        self.static = False
        self.tools = frozenset()
        self.tenant = "acme"
        self.scope = "operate"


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
        self.provider = object()
        self.manifest = SimpleNamespace(name="reader", version="1.2.3")
        self.calls = []

    def resolve(self, capability, *, tenant="", binding=""):
        if capability in ("changes.read", "changes.approve", "ai.plan"):
            return self.provider
        raise LookupError(capability)

    def _manifest_for_instance(self, provider):
        return self.manifest

    def declared_effects(self):
        return {}

    def tool_bindings(self):
        return {}

    async def run_capability(self, capability, params, **kwargs):
        self.calls.append((capability, params))
        if capability == "ai.plan":
            return {
                "steps": [
                    {"id": "inspect", "capability": "changes.read", "risk": "read"},
                    {"id": "production", "capability": "changes.approve", "risk": "high"},
                ],
                "model": "planner-1",
                "usage": {"input_tokens": 42, "output_tokens": 9},
            }
        if capability == "changes.read":
            return {"items": []}
        raise AssertionError(f"high-risk step must not execute: {capability}")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    console.reset()
    async def no_record(*args, **kwargs):
        return None
    monkeypatch.setattr("engine.ai.runs.record", no_record)
    monkeypatch.setattr("engine.agent.console.record", no_record)


async def _create(registry, store, raw_steps=None):
    return await create_run(
        actor=Role(),
        tenant="acme",
        goal="inspect and propose",
        raw_steps=raw_steps,
        store=store,
        registry=registry,
        permissions=["changes.read"],
        session_storage=False,
    )


def test_ai_generates_plan_and_high_risk_never_executes():
    registry, memory = Registry(), MemoryStore()
    store = AIRunStore(memory)
    run = asyncio.run(_create(registry, store))
    assert run.model == "planner-1"
    assert run.usage["input_tokens"] == 42
    assert run.permissions == ["changes.read"]
    assert run.steps[0].plugin_version == "1.2.3"

    finished = asyncio.run(execute_run(run, actor=Role(), store=store, registry=registry))
    assert finished.status == "waiting_human"
    assert finished.steps[0].status == "done"
    assert finished.steps[1].status == "awaiting_human"
    assert [name for name, _ in registry.calls] == ["ai.plan", "changes.read"]
    evidence = finished.events[-1]
    assert evidence["kind"] == "step.risk_checkpoint"
    assert finished.steps[1].risk_assessment["decision"] == "human"
    assert finished.steps[1].risk_assessment["retry"] == "never"
    assert any(event["kind"] == "step.finished" for event in finished.events)
    assert finished.usage["tool_calls"] == 1
    assert asyncio.run(store.get("beta", run.id)) is None


def test_pause_resume_stop_and_permission_recheck_are_recorded():
    registry, memory = Registry(), MemoryStore()
    store = AIRunStore(memory)
    steps = [{"id": "inspect", "capability": "changes.read", "risk": "read"}]
    run = asyncio.run(_create(registry, store, steps))
    paused = asyncio.run(control_run(run, "pause", store))
    assert paused.status == "paused"
    with pytest.raises(ValueError):
        asyncio.run(execute_run(paused, actor=Role(), store=store, registry=registry))
    resumed = asyncio.run(control_run(paused, "resume", store))
    completed = asyncio.run(execute_run(resumed, actor=Role(), store=store, registry=registry))
    assert completed.status == "completed"
    assert {"run.pause", "run.resume", "run.completed"} <= {
        event["kind"] for event in completed.events
    }

    second = asyncio.run(_create(registry, store, steps))
    denied = asyncio.run(
        execute_run(second, actor=Role(permissions=frozenset()), store=store, registry=registry)
    )
    assert denied.status == "failed"
    assert denied.steps[0].result["ok"] is False
    stopped = asyncio.run(control_run(second, "stop", store))
    assert stopped.status == "stopped"
    with pytest.raises(ValueError):
        asyncio.run(control_run(stopped, "resume", store))


def test_ai_run_api_executes_and_keeps_owner_boundary(monkeypatch):
    from engine.api.routes import ai_runs as routes
    from engine.api.schemas import AIRunCreateDTO, AIStepCreateDTO
    from engine.ai import runs as domain

    memory = MemoryStore()
    store = AIRunStore(memory)
    registry = Registry()
    monkeypatch.setattr(routes, "runs", store)
    monkeypatch.setattr(routes, "registry", registry)
    monkeypatch.setattr(routes, "workspace_access", lambda _request: "acme")
    monkeypatch.setattr(routes, "actor_of", lambda _request: Role())
    monkeypatch.setattr(routes, "require", lambda *args: None)
    original = domain.create_run

    async def without_db(**kwargs):
        kwargs["session_storage"] = False
        return await original(**kwargs)

    monkeypatch.setattr(routes, "create_run", without_db)
    body = AIRunCreateDTO(
        goal="inspect",
        steps=[AIStepCreateDTO(id="read", capability="changes.read", risk="read")],
        permissions=["changes.read"],
    )
    created = asyncio.run(routes.create(body, object()))
    assert created.status == "planned"
    assert created.permissions == ["changes.read"]
    executed = asyncio.run(routes.execute(created.id, object()))
    assert executed.status == "completed"
    assert executed.steps[0].plugin == "reader"
    assert executed.events[-1].kind == "run.completed"

    monkeypatch.setattr(
        routes, "actor_of", lambda _request: Role()
    )
    other = Role()
    other.name = "另一个人"
    monkeypatch.setattr(routes, "actor_of", lambda _request: other)
    with pytest.raises(Exception) as caught:
        asyncio.run(routes.get_run(created.id, object()))
    assert getattr(caught.value, "status_code", None) == 403


def test_pause_arriving_during_a_tool_prevents_the_next_step(monkeypatch):
    registry, memory = Registry(), MemoryStore()
    store = AIRunStore(memory)
    steps = [
        {"id": "one", "capability": "changes.read", "risk": "read"},
        {"id": "two", "capability": "changes.read", "risk": "read"},
    ]
    run = asyncio.run(_create(registry, store, steps))
    calls = []

    async def pausing_call(*args, **kwargs):
        calls.append(args[2])
        if len(calls) == 1:
            await control_run(run, "pause", store)
        return {"ok": True, "data": {"items": []}}

    monkeypatch.setattr("engine.ai.runs.call_tool", pausing_call)
    paused = asyncio.run(execute_run(run, actor=Role(), store=store, registry=registry))
    assert paused.status == "paused"
    assert paused.steps[0].status == "done"
    assert paused.steps[1].status == "pending"
    assert calls == ["changes.read"]


def test_required_resource_policy_blocks_before_any_write(monkeypatch):
    class RestartRegistry(Registry):
        def resolve(self, capability, *, tenant="", binding=""):
            if capability == "service.restart":
                return self.provider
            return super().resolve(capability, tenant=tenant, binding=binding)

        def effect_decl(self, capability, **kwargs):
            return self.provider, SimpleNamespace(
                undo_task="undo", window_read="window", verify=({"query": "q", "expect": "ok"},)
            )

        async def run_capability(self, capability, params, **kwargs):
            if capability == "service.restart":
                self.calls.append((capability, params))
                return {"ok": True}
            return await super().run_capability(capability, params, **kwargs)

    registry, memory = RestartRegistry(), MemoryStore()
    store = AIRunStore(memory)
    steps = [{"id": "restart", "capability": "service.restart", "risk": "reversible"}]
    run = asyncio.run(_create(registry, store, steps))

    async def required_policy(step, tenant):
        return {"required_risk_plugin": "mandatory-policy"}, True, ""

    monkeypatch.setattr("engine.ai.runs._resource_policy", required_policy)
    blocked = asyncio.run(execute_run(run, actor=Role(), store=store, registry=registry))
    assert blocked.status == "failed"
    assert blocked.steps[0].status == "failed"
    assert blocked.steps[0].risk_assessment["decision"] == "block"
    assert registry.calls == []


def test_unknown_downstream_result_waits_without_retry(monkeypatch):
    registry, memory = Registry(), MemoryStore()
    store = AIRunStore(memory)
    steps = [{"id": "inspect", "capability": "changes.read", "risk": "read"}]
    run = asyncio.run(_create(registry, store, steps))
    calls = []

    async def unknown(*args, **kwargs):
        calls.append(args[2])
        return {"ok": False, "verdict": "unknown", "reason": "timeout after send"}

    monkeypatch.setattr("engine.ai.runs.call_tool", unknown)
    result = asyncio.run(execute_run(run, actor=Role(), store=store, registry=registry))
    assert result.status == "waiting_human"
    assert result.steps[0].status == "awaiting_human"
    assert result.steps[0].risk_assessment["retry"] == "never"
    assert calls == ["changes.read"]


def test_missing_ai_planner_fails_instead_of_fabricating_a_plan():
    class Empty(Registry):
        async def run_capability(self, capability, params, **kwargs):
            raise LookupError("ai.plan unavailable")

    with pytest.raises(LookupError):
        asyncio.run(generate_plan("goal", tenant="acme", binding="", registry=Empty()))


def test_checkpoint_approval_is_once_and_rechecks_permissions(monkeypatch):
    """等人的那一步:批准这一次,权限在批准那一刻重新求交。"""
    registry, memory = Registry(), MemoryStore()
    store = AIRunStore(memory)
    steps = [
        {"id": "inspect", "capability": "changes.read", "risk": "read"},
        {"id": "production", "capability": "changes.approve", "risk": "high"},
    ]
    run = asyncio.run(_create(registry, store, steps))
    waiting = asyncio.run(execute_run(run, actor=Role(), store=store, registry=registry))
    assert waiting.status == "waiting_human"
    assert waiting.pending_step == "production"

    # 没有等人的 Run 不能放行
    other = asyncio.run(_create(registry, store, [{"id": "read", "capability": "changes.read", "risk": "read"}]))
    with pytest.raises(ValueError):
        asyncio.run(
            domain.approve_checkpoint(
                other, store=store, actor=Role(), session_allows_fn=lambda *a: True
            )
        )

    # 权限交集不满足:不能放行 —— 批准即授权,旧权限不能延长到执行
    with pytest.raises(ValueError) as caught:
        asyncio.run(
            domain.approve_checkpoint(
                waiting, store=store, actor=Role(permissions=frozenset()), session_allows_fn=lambda *a: False
            )
        )
    assert "权限不足" in str(caught.value)

    approved = asyncio.run(
        domain.approve_checkpoint(
            waiting, store=store, actor=Role(), session_allows_fn=lambda *a: True
        )
    )
    assert approved.status == "planned"
    assert approved.pending_step == ""
    assert approved.steps[1].result["approved_by"] == "值班人"
    assert any(event["kind"] == "step.approved" for event in approved.events)
    # 放行后重新执行:风险评估照走,high 依旧等人 —— 批准一次不变成永久
    again = asyncio.run(execute_run(approved, actor=Role(), store=store, registry=registry))
    assert again.status == "waiting_human"
    assert again.steps[1].status == "awaiting_human"


def test_plan_revision_replaces_pending_steps_and_keeps_done(monkeypatch):
    """计划实质变化:未执行步骤整段替换,已完成保留;等待状态解除。"""
    registry, memory = Registry(), MemoryStore()
    store = AIRunStore(memory)
    steps = [
        {"id": "inspect", "capability": "changes.read", "risk": "read"},
        {"id": "production", "capability": "changes.approve", "risk": "high"},
    ]
    run = asyncio.run(_create(registry, store, steps))
    waiting = asyncio.run(execute_run(run, actor=Role(), store=store, registry=registry))
    assert waiting.status == "waiting_human"

    revised = asyncio.run(
        domain.revise_plan(
            waiting,
            [{"id": "read-more", "capability": "changes.read", "risk": "read"}],
            store=store,
            registry=registry,
        )
    )
    assert revised.status == "planned"
    assert revised.pending_step == ""
    assert [step.id for step in revised.steps] == ["inspect", "read-more"]
    assert revised.steps[0].status == "done"
    assert any(event["kind"] == "plan.revised" for event in revised.events)

    finished = asyncio.run(execute_run(revised, actor=Role(), store=store, registry=registry))
    assert finished.status == "completed"

    # 已结束的 Run 不能修订
    with pytest.raises(ValueError):
        asyncio.run(
            domain.revise_plan(
                finished,
                [{"id": "x", "capability": "changes.read", "risk": "read"}],
                store=store,
                registry=registry,
            )
        )


def test_checkpoint_approval_api_wires_permissions(monkeypatch):
    """API:批准走 changes.approve 权限;计划修订走 422 报形状问题。"""
    from engine.api.routes import ai_runs as routes
    from engine.api.schemas import AIStepCreateDTO
    from engine.ai import runs as domain

    memory = MemoryStore()
    store = AIRunStore(memory)
    registry = Registry()
    monkeypatch.setattr(routes, "runs", store)
    monkeypatch.setattr(routes, "registry", registry)
    monkeypatch.setattr(routes, "workspace_access", lambda _request: "acme")
    monkeypatch.setattr(routes, "actor_of", lambda _request: Role())
    monkeypatch.setattr(routes, "require", lambda *args: None)

    steps = [
        {"id": "inspect", "capability": "changes.read", "risk": "read"},
        {"id": "production", "capability": "changes.approve", "risk": "high"},
    ]
    run = asyncio.run(
        create_run(
            actor=Role(permissions=frozenset({"changes.read", "changes.approve"})),
            tenant="acme",
            goal="inspect and propose",
            raw_steps=steps,
            store=store,
            registry=registry,
            permissions=["changes.read", "changes.approve"],
            session_storage=False,
        )
    )
    waiting = asyncio.run(routes.execute(run.id, object()))
    assert waiting.status == "waiting_human"

    # 批准人自己也要持着那份权限:批准即授权,没有权限的人批不了
    approver = Role(permissions=frozenset({"changes.read", "changes.approve"}))
    monkeypatch.setattr(routes, "actor_of", lambda _request: approver)
    approved = asyncio.run(routes.approve(run.id, object()))
    assert approved.status == "planned"

    from fastapi import HTTPException

    with pytest.raises(HTTPException) as caught:
        asyncio.run(
            routes.revise(
                run.id,
                object(),
                routes.AIRunPlanDTO(
                    steps=[AIStepCreateDTO(capability="no-such-capability", risk="read")]
                ),
            )
        )
    # 未知能力被 parse_steps 的风险判据拦住(read 只能给 .read)
    assert caught.value.status_code == 422
