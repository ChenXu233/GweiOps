# tests/test_integration/test_risk_gate_in_runner.py
"""风险策略(规则表 + 冻结窗)在变更单元这条路上也要生效。

`assess_risk` 从前只有 AI Run 一个调用点:告警 / 发布 / 回评走的是
`apply → runner._run → policy.decide`,只看自动收敛名单、窗口与履历。
于是「冻结窗内一切停」只是 AI Run 的暂停键 —— 一旦点了 L1 授权,
冻结窗里的告警自动修复照样动手。

这里的判据是:同一条规则表与同一个冻结窗,在 runner 这条路上一模一样地拦。
"""

from __future__ import annotations

import asyncio
import importlib

import pytest

from engine.change_unit import (
    ChangeUnit,
    Effect,
    JsonlLedger,
    Policy,
    VERDICT_BLOCKED,
    VERDICT_KEPT,
    Window,
    apply,
    approve,
)

plugin_mod = importlib.import_module("plugins.builtin.agents.risk-policy.plugin")
config_mod = importlib.import_module("plugins.builtin.agents.risk-policy.config")


class FakeRiskConfig:
    def __init__(self, rules: str = "", freeze_until: str = ""):
        self.rules_text = rules
        self.freeze_until = freeze_until

    def validate(self) -> list[str]:
        return []


class RiskRegistry:
    """只有 risk.assess 的最小注册表:把真实的策略插件挂上去。"""

    def __init__(self, plugin):
        self.plugin = plugin
        self.manifest = type("M", (), {"name": "risk-policy", "version": "0.1.0"})()

    def resolve(self, capability, *, tenant="", binding=""):
        if capability != "risk.assess" or binding:
            raise LookupError(capability)
        return self.plugin

    def _manifest_for_instance(self, provider):
        return self.manifest

    async def run_capability(self, capability, params, **kwargs):
        return await self.plugin.execute_task("assess", params)


def _policy_plugin(rules: str = "", freeze_until: str = ""):
    from datetime import datetime

    clock = lambda: datetime.fromisoformat("2026-06-01T00:00:00+00:00")  # noqa: E731
    return plugin_mod.RiskPolicyAgent(
        config=FakeRiskConfig(rules=rules, freeze_until=freeze_until), clock=clock
    )


class FakeProvider:
    binding = "prod"
    tenant = ""

    def __init__(self):
        self.executed = 0

    async def window(self, effect, handle):
        return Window(unbounded=True, source="fake")

    async def execute(self, task, args):
        self.executed += 1
        return {"handle": "h-1"}

    async def undo(self, task, args, handle):
        return {}

    async def verify(self, effect, handle):
        return True, {}


def _unit(capability: str = "compose.scale", binding: str = "prod") -> ChangeUnit:
    return ChangeUnit(
        intent={"summary": "把 web 扩到 2 副本"},
        effect=Effect(
            task="scale",
            args={"service": "web"},
            undo_task="undo_scale",
            capability=capability,
        ),
        binding=binding,
    )


def _apply(unit, provider, registry, **kwargs):
    return asyncio.run(
        apply(
            unit,
            provider,
            kwargs.pop("ledger", None),
            policy=Policy(autonomous_capabilities=("*",)),
            registry=registry,
            **kwargs,
        )
    )


def test_a_freeze_window_blocks_a_change_unit_that_is_listed_as_autonomous():
    """名单里点了自动收敛也不够:冻结窗里一律不动。"""
    provider = FakeProvider()
    unit = _apply(
        _unit(),
        provider,
        RiskRegistry(_policy_plugin(freeze_until="2026-12-31T00:00:00+00:00")),
    )

    assert unit.verdict == VERDICT_BLOCKED
    assert "冻结窗" in unit.reason
    assert provider.executed == 0
    assert unit.facts["risk_assessment"]["decision"] == "block"


def test_a_matching_rule_can_require_a_human_on_this_path_too():
    """规则表里写了「这个能力要人」,告警自动修复那条路同样要停。"""
    provider = FakeProvider()
    unit = _apply(
        _unit("deploy.production"),
        provider,
        RiskRegistry(_policy_plugin('- match: "deploy.*"\n  decision: block\n  reason: 生产部署禁止自动\n')),
    )
    assert unit.verdict == VERDICT_BLOCKED
    assert "生产部署禁止自动" in unit.reason

    again = _apply(
        _unit("compose.release"),
        provider,
        RiskRegistry(_policy_plugin('- match: "compose.*"\n  decision: human\n  reason: compose 要人点\n')),
    )
    assert again.verdict == VERDICT_BLOCKED
    assert "要人" in again.reason or "人在场" in again.reason
    assert provider.executed == 0


def test_without_a_policy_provider_nothing_changes():
    """没装风险策略的部署照旧:不该因此多出一次阻断。"""
    provider = FakeProvider()
    unit = _apply(_unit(), provider, registry=None)
    assert unit.verdict == VERDICT_KEPT
    assert provider.executed == 1


def test_a_human_approval_only_clears_the_human_half_not_the_block(tmp_path):
    """人放行能越过「要人」,越不过冻结窗:block 是核心硬规则,不是要不要等人的判断。"""
    ledger = JsonlLedger(tmp_path / "units.jsonl")
    provider = FakeProvider()

    human_only = _apply(
        _unit(),
        provider,
        RiskRegistry(_policy_plugin('- match: "compose.*"\n  decision: human\n  reason: compose 要人点\n')),
        ledger=ledger,
    )
    assert human_only.verdict == VERDICT_BLOCKED
    kept = asyncio.run(
        approve(
            human_only,
            provider,
            ledger,
            by="值班人",
            registry=RiskRegistry(
                _policy_plugin('- match: "compose.*"\n  decision: human\n  reason: compose 要人点\n')
            ),
        )
    )
    assert kept.verdict == VERDICT_KEPT

    frozen = _apply(
        _unit(),
        provider,
        RiskRegistry(_policy_plugin(freeze_until="2026-12-31T00:00:00+00:00")),
    )
    assert frozen.verdict == VERDICT_BLOCKED
    again = asyncio.run(
        approve(
            frozen,
            provider,
            ledger,
            by="值班人",
            registry=RiskRegistry(_policy_plugin(freeze_until="2026-12-31T00:00:00+00:00")),
        )
    )
    assert again.verdict == VERDICT_BLOCKED
    assert "冻结窗" in again.reason
