# tests/test_integration/test_risk_assessment.py
"""RiskAssessment 的来源、保守回退与只收紧合并。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from engine.change_unit.risk import BLOCK, EXECUTE, HUMAN, RiskContext, assess_risk


class Registry:
    def __init__(self, result=None, error=None, available=True, name="policy"):
        self.result = result or {"level": "read", "decision": EXECUTE}
        self.error = error
        self.available = available
        self.manifest = SimpleNamespace(name=name, version="2.0.0")
        self.calls = 0

    def resolve(self, capability, **kwargs):
        if not self.available:
            raise LookupError("risk.assess unavailable")
        return object()

    def _manifest_for_instance(self, provider):
        return self.manifest

    async def run_capability(self, capability, params, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


def assess(context, registry):
    return asyncio.run(assess_risk(context, registry))


def test_read_and_unknown_core_facts_are_deterministic():
    read = assess(
        RiskContext(capability="changes.read", declared_risk="read"), Registry(available=False)
    )
    assert read.decision == EXECUTE
    assert read.level == "read"
    assert [source["origin"] for source in read.sources] == ["core", "plugin", "heuristic"]

    for field in (
        "target_known", "undo_known", "verify_known", "execution_state_known", "downstream_result_known"
    ):
        context = RiskContext(capability="deploy.production", **{field: False})
        result = assess(context, Registry())
        assert result.decision == BLOCK
        assert result.retry == "never"
        assert result.sources[0]["origin"] == "core"
        assert field.replace("_known", "") in result.reason


def test_required_policy_failure_blocks_and_optional_failure_falls_back():
    required = assess(
        RiskContext(
            capability="service.restart",
            resource_policy={"required_risk_plugin": "mandatory-policy"},
        ),
        Registry(available=False),
    )
    assert required.decision == BLOCK
    assert required.allow_write is False
    assert required.sources[-1]["origin"] == "fallback"

    optional = assess(
        RiskContext(capability="service.restart"),
        Registry(error=RuntimeError("policy crashed")),
    )
    assert optional.decision == HUMAN
    assert optional.level == "unknown"
    assert optional.sources[-1]["origin"] == "fallback"


def test_plugin_can_tighten_but_never_loosen_and_bundle_ceiling_wins():
    tightened = assess(
        RiskContext(capability="service.restart"),
        Registry(result={"level": "high", "decision": HUMAN, "reason": "production window"}),
    )
    assert tightened.level == "high"
    assert tightened.decision == HUMAN
    plugin = next(source for source in tightened.sources if source["origin"] == "plugin")
    assert plugin["version"] == "2.0.0"

    loosen_attempt = assess(
        RiskContext(capability="deploy.production", declared_risk="high"),
        Registry(result={"level": "read", "decision": EXECUTE}),
    )
    assert loosen_attempt.level == "high"
    assert loosen_attempt.decision == HUMAN

    bundle = assess(
        RiskContext(capability="service.restart", bundle_ceiling="propose"),
        Registry(result={"level": "read", "decision": EXECUTE}),
    )
    assert bundle.decision == HUMAN
    assert any(source["origin"] == "bundle" for source in bundle.sources)


def test_unclassifiable_action_uses_conservative_fallback_without_retry():
    result = assess(
        RiskContext(capability="mystery.action", declared_risk="unknown"),
        Registry(available=False),
    )
    assert result.decision == HUMAN
    assert result.retry == "never"
    assert result.allow_write is False
    assert result.sources[-1]["origin"] == "fallback"
