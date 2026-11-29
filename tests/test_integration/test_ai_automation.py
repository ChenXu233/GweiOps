# tests/test_integration/test_ai_automation.py
"""「做一次」与「以后自动执行」的分界:另一份记录、另一条权限、另一行事件。

判据都在这里:提议不放权、批准不越权、AI 批不了自己提的那份、`block` 与 `high`
不被覆盖、额度用完回到等人、目标对不上的不替它放行。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from engine.agent import console
from engine.ai import automation as domain
from engine.ai.automation import (
    AutomationStore,
    apply_automation,
    approve,
    pause,
    propose,
    revoke,
    validate_capabilities,
)
from engine.ai.runs import AIRunStore, create_run, execute_run
from engine.change_unit.risk import BLOCK, EXECUTE, HUMAN, RiskAssessment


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
    """一份够用的替身:声明两个改世界的能力,清单里再挂一个只读能力。"""

    def __init__(self):
        self.provider = object()
        self.calls = []
        self._manifests = {
            "ops": SimpleNamespace(name="ops", version="1.0.0", capabilities=["changes.read"])
        }

    def resolve(self, capability, *, tenant="", binding=""):
        if capability in ("compose.scale", "comment.create", "changes.read"):
            return self.provider
        raise LookupError(capability)

    def _manifest_for_instance(self, provider):
        return self._manifests["ops"]

    def declared_effects(self):
        return {
            "compose.scale": {"args": ["service", "replicas"]},
            "comment.create": {"args": ["repo", "issue_number", "body"]},
        }

    def names(self):
        return list(self._manifests)

    def manifest(self, name):
        return self._manifests[name]

    def tool_bindings(self):
        return {}

    async def run_capability(self, capability, params, **kwargs):
        self.calls.append((capability, params))
        return {"ok": True}


def _assessment(decision: str, level: str = "reversible") -> RiskAssessment:
    return RiskAssessment(level=level, decision=decision, reason="测试给的结论", sources=[])


# ---------------------------------------------------------------------------
# 提议:写下来不等于放权
# ---------------------------------------------------------------------------


def test_a_proposal_is_not_a_permission():
    item = propose(
        tenant="acme",
        capabilities=["compose.scale"],
        reason="无状态服务掉副本时先补回来",
        binding="prod",
        proposed_by="值班人",
    )
    assert item.status == domain.STATUS_PROPOSED
    assert item.approved_by == ""
    assert item.remaining() == item.max_actions
    # 提议本身没有放行能力:查覆盖时只看已批准的
    assert item.status != domain.STATUS_ACTIVE


def test_high_risk_names_never_enter_the_automatic_list():
    for name in ("compose.delete", "service.deploy", "iam.grant", "change.approve"):
        with pytest.raises(ValueError):
            validate_capabilities([name])
    with pytest.raises(ValueError):
        validate_capabilities(["automation.approve"])
    with pytest.raises(ValueError):
        validate_capabilities([])


def test_a_reason_is_required():
    with pytest.raises(ValueError):
        propose(tenant="acme", capabilities=["compose.scale"], reason="  ")


def test_budget_and_window_are_bounded():
    with pytest.raises(ValueError):
        propose(tenant="acme", capabilities=["compose.scale"], reason="x", max_actions=0)
    with pytest.raises(ValueError):
        propose(tenant="acme", capabilities=["compose.scale"], reason="x", max_actions=10_000)
    with pytest.raises(ValueError):
        propose(tenant="acme", capabilities=["compose.scale"], reason="x", window_hours=0)


# ---------------------------------------------------------------------------
# 批准:不能超过批准者自己,也不能放给装不上的能力
# ---------------------------------------------------------------------------


def test_approving_cannot_grant_more_than_the_approver_holds():
    item = propose(tenant="acme", capabilities=["compose.scale"], reason="x")
    actor = SimpleNamespace(
        permissions=frozenset({"automation.manage"}), scope="operate", static=False
    )
    with pytest.raises(ValueError) as exc:
        approve(item, actor=actor, registry=Registry(), approver="值班人")
    assert "权限不足" in str(exc.value)
    assert item.status == domain.STATUS_PROPOSED


def test_approving_a_capability_this_deployment_does_not_have_fails():
    item = propose(tenant="acme", capabilities=["service.restart"], reason="x")
    actor = SimpleNamespace(
        permissions=frozenset({"changes.execute", "automation.manage"}),
        scope="operate",
        static=False,
    )
    with pytest.raises(ValueError) as exc:
        approve(item, actor=actor, registry=Registry(), approver="值班人")
    assert "没有声明" in str(exc.value)


def test_an_approved_automation_records_who_and_what():
    item = propose(tenant="acme", capabilities=["compose.scale"], reason="补副本", binding="prod")
    actor = SimpleNamespace(
        permissions=frozenset({"changes.execute", "automation.manage"}),
        scope="operate",
        static=False,
    )
    approved = approve(item, actor=actor, registry=Registry(), approver="值班人")
    assert approved.status == domain.STATUS_ACTIVE
    assert approved.approved_by == "值班人"
    assert [event["kind"] for event in approved.events] == [
        "automation.proposed",
        "automation.approved",
    ]


def test_revoking_is_final_and_pausing_is_not():
    item = propose(tenant="acme", capabilities=["compose.scale"], reason="x", binding="prod")
    actor = SimpleNamespace(
        permissions=frozenset({"changes.execute"}), scope="operate", static=False
    )
    approve(item, actor=actor, registry=Registry(), approver="值班人")
    pause(item, approver="值班人")
    assert item.status == domain.STATUS_PAUSED
    approve(item, actor=actor, registry=Registry(), approver="值班人")
    assert item.status == domain.STATUS_ACTIVE
    revoke(item, approver="值班人")
    with pytest.raises(ValueError):
        approve(item, actor=actor, registry=Registry(), approver="值班人")


# ---------------------------------------------------------------------------
# 覆盖:只把 human 改 execute,block 与 high 不动
# ---------------------------------------------------------------------------


def test_automation_relaxes_human_but_never_block():
    item = propose(tenant="acme", capabilities=["compose.scale"], reason="x", binding="prod")
    actor = SimpleNamespace(permissions=frozenset({"changes.execute"}), scope="operate", static=False)
    approve(item, actor=actor, registry=Registry(), approver="值班人")

    relaxed = apply_automation(_assessment(HUMAN), item)
    assert relaxed.decision == EXECUTE
    assert relaxed.sources[-1]["origin"] == "automation"
    assert relaxed.sources[-1]["automation"] == item.id

    assert apply_automation(_assessment(BLOCK, level="unknown"), item).decision == BLOCK


def test_high_risk_still_waits_for_a_human():
    item = propose(tenant="acme", capabilities=["compose.scale"], reason="x", binding="prod")
    actor = SimpleNamespace(permissions=frozenset({"changes.execute"}), scope="operate", static=False)
    approve(item, actor=actor, registry=Registry(), approver="值班人")
    assert apply_automation(_assessment(HUMAN, level="high"), item).decision == HUMAN


def test_a_covering_automation_must_match_the_binding():
    item = propose(tenant="acme", capabilities=["compose.scale"], reason="x", binding="prod")
    actor = SimpleNamespace(permissions=frozenset({"changes.execute"}), scope="operate", static=False)
    approve(item, actor=actor, registry=Registry(), approver="值班人")
    store = AutomationStore(MemoryStore())
    asyncio.run(store.save(item))

    assert asyncio.run(store.cover("acme", "compose.scale", "prod")) is not None
    # 目标对不上就不替它放行:批在 prod 上的东西不管 staging
    assert asyncio.run(store.cover("acme", "compose.scale", "staging")) is None
    # 另一个工作区看不见
    assert asyncio.run(store.cover("beta", "compose.scale", "prod")) is None


def test_a_spent_budget_returns_to_waiting_for_a_human():
    item = propose(
        tenant="acme",
        capabilities=["compose.scale"],
        reason="x",
        binding="prod",
        max_actions=1,
    )
    actor = SimpleNamespace(permissions=frozenset({"changes.execute"}), scope="operate", static=False)
    approve(item, actor=actor, registry=Registry(), approver="值班人")
    store = AutomationStore(MemoryStore())
    asyncio.run(store.save(item))

    first = asyncio.run(store.cover("acme", "compose.scale", "prod"))
    asyncio.run(store.spend(first))
    assert first.remaining() == 0
    assert asyncio.run(store.cover("acme", "compose.scale", "prod")) is None


# ---------------------------------------------------------------------------
# 与 AI Run 接上:走的是同一套风险链
# ---------------------------------------------------------------------------


class Role:
    def __init__(self):
        self.name = "值班人"
        self.permissions = frozenset({"changes.read", "changes.execute"})
        self.bindings = frozenset()
        self.static = False
        self.tools = frozenset()
        self.tenant = "acme"
        self.scope = "operate"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    console.reset()
    domain.reset_store()

    async def no_record(*args, **kwargs):
        return None

    monkeypatch.setattr("engine.ai.runs.record", no_record)
    monkeypatch.setattr("engine.agent.console.record", no_record)


def _fake_tool(monkeypatch):
    """出口那一层在这组用例里不测:换成记账的替身,只看风险链与额度。"""
    calls = []

    async def call_tool(session, registry, name, args, actor=None):
        calls.append((name, dict(args)))
        return {"ok": True, "verdict": "kept"}

    monkeypatch.setattr("engine.ai.runs.call_tool", call_tool)
    return calls


def _run(registry, store, binding="prod"):
    return asyncio.run(
        create_run(
            actor=Role(),
            tenant="acme",
            goal="把副本调回 4",
            raw_steps=[
                {"id": "scale", "capability": "compose.scale", "args": {"service": "web"}, "risk": "reversible"}
            ],
            store=store,
            registry=registry,
            binding=binding,
            permissions=["changes.read", "changes.execute"],
            session_storage=False,
        )
    )


def _automations(**kwargs):
    store = AutomationStore(MemoryStore())
    item = propose(tenant="acme", capabilities=["compose.scale"], reason="补副本", **kwargs)
    actor = SimpleNamespace(permissions=frozenset({"changes.execute"}), scope="operate", static=False)
    approve(item, actor=actor, registry=Registry(), approver="值班人")
    asyncio.run(store.save(item))
    return store, item


def test_without_automation_the_checkpoint_still_waits(monkeypatch):
    async def human(*args, **kwargs):
        return _assessment(HUMAN)

    monkeypatch.setattr("engine.change_unit.risk.assess_risk", human)
    registry = Registry()
    run = _run(registry, AIRunStore(MemoryStore()))
    finished = asyncio.run(
        execute_run(run, actor=Role(), store=AIRunStore(MemoryStore()), registry=registry)
    )
    assert finished.status == "waiting_human"
    assert finished.pending_step == "scale"


def test_an_approved_automation_runs_it_and_says_who_allowed_it(monkeypatch):
    async def human(*args, **kwargs):
        return _assessment(HUMAN)

    monkeypatch.setattr("engine.change_unit.risk.assess_risk", human)
    calls = _fake_tool(monkeypatch)
    registry = Registry()
    store = AIRunStore(MemoryStore())
    run = _run(registry, store, binding="prod")
    automations, item = _automations(binding="prod")

    finished = asyncio.run(
        execute_run(
            run, actor=Role(), store=store, registry=registry, automations=automations
        )
    )
    assert calls == [("compose.scale", {"service": "web"})]
    assert finished.status == "completed"
    assert finished.steps[0].status == "done"
    assert finished.steps[0].risk_assessment["sources"][-1]["automation"] == item.id
    started = [event for event in finished.events if event["kind"] == "step.started"][-1]
    assert started["detail"]["automation"] == item.id
    # 额度落在存储里的那一份上:`cover` 读出来的是一份副本
    spent = asyncio.run(automations.get("acme", item.id))
    assert spent is not None and spent.used == 1


def test_a_block_is_not_relaxed_by_an_automation(monkeypatch):
    async def blocked(*args, **kwargs):
        return _assessment(BLOCK, level="unknown")

    monkeypatch.setattr("engine.change_unit.risk.assess_risk", blocked)
    calls = _fake_tool(monkeypatch)
    registry = Registry()
    store = AIRunStore(MemoryStore())
    run = _run(registry, store, binding="prod")
    automations, item = _automations(binding="prod")

    finished = asyncio.run(
        execute_run(run, actor=Role(), store=store, registry=registry, automations=automations)
    )
    assert calls == []
    assert finished.status == "failed"
    # 没放行就不扣额度
    untouched = asyncio.run(automations.get("acme", item.id))
    assert untouched is not None and untouched.used == 0


def test_a_budget_that_cannot_be_recorded_returns_to_waiting(monkeypatch):
    """记不下来的放行不放行:额度是这份授权的上限,上限没了就回到等人。"""

    async def human(*args, **kwargs):
        return _assessment(HUMAN)

    monkeypatch.setattr("engine.change_unit.risk.assess_risk", human)
    _fake_tool(monkeypatch)
    registry = Registry()
    store = AIRunStore(MemoryStore())
    run = _run(registry, store, binding="prod")
    automations, _item = _automations(binding="prod")

    async def broken_spend(_automation):
        raise RuntimeError("库读不到")

    monkeypatch.setattr(automations, "spend", broken_spend)
    finished = asyncio.run(
        execute_run(run, actor=Role(), store=store, registry=registry, automations=automations)
    )
    assert finished.status == "waiting_human"
    assert finished.pending_step == "scale"
    assert any(event["kind"] == "automation.unavailable" for event in finished.events)
