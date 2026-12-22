# tests/test_integration/test_risk_policy_provider.py
"""风险策略提供者:规则表与冻结窗都只能收紧,写错的一条不许静默失效。"""

from __future__ import annotations

import asyncio
import importlib
from datetime import datetime, timezone

import pytest

from engine.change_unit.risk import BLOCK, EXECUTE, HUMAN, RiskContext, assess_risk
from engine.plugin_manager.registry import PluginRegistry

plugin_mod = importlib.import_module("plugins.builtin.agents.risk-policy.plugin")
config_mod = importlib.import_module("plugins.builtin.agents.risk-policy.config")


class FakeConfig:
    def __init__(self, rules: str = "", freeze_until: str = ""):
        self.rules_text = rules
        self.freeze_until = freeze_until

    def validate(self) -> list[str]:
        return []


def _plugin(rules: str = "", freeze_until: str = "", now: str = "2026-06-01T00:00:00+00:00"):
    clock = lambda: datetime.fromisoformat(now)  # noqa: E731
    return plugin_mod.RiskPolicyAgent(
        config=FakeConfig(rules=rules, freeze_until=freeze_until), clock=clock
    )


def _assess(plugin, capability="compose.scale", level="reversible", decision=EXECUTE):
    return plugin.assess({"capability": capability, "level": level, "decision": decision})


# -- 规则表 ---------------------------------------------------------------


def test_no_rules_changes_nothing():
    result = _assess(_plugin())
    assert result["level"] == "reversible"
    assert result["decision"] == EXECUTE
    assert "没有匹配" in result["reason"]


def test_a_matching_rule_can_raise_the_level_and_require_a_human():
    plugin = _plugin(
        """
        - match: "compose.*"
          level: high
          decision: human
          reason: 生产 compose 变更要人点
        """
    )
    result = _assess(plugin)
    assert result["level"] == "high"
    assert result["decision"] == HUMAN
    assert "生产 compose 变更要人点" in result["reason"]


def test_a_block_rule_wins_over_a_human_one():
    plugin = _plugin(
        """
        - match: "iam.*"
          decision: block
          reason: 身份权限的改动不走自动
        - match: "iam.*"
          decision: human
        """
    )
    result = _assess(plugin, capability="iam.grant", level="high", decision=HUMAN)
    assert result["decision"] == BLOCK


def test_a_rule_cannot_lower_what_the_core_already_decided():
    """插件说不出"这一步其实没关系":只能抬高等级,不能把 high 降回来。"""
    plugin = _plugin(
        """
        - match: "compose.*"
          level: read
          decision: execute
        """
    )
    result = _assess(plugin, level="high", decision=HUMAN)
    assert result["level"] == "high"
    assert result["decision"] == HUMAN


def test_a_high_level_rule_without_a_decision_still_requires_a_human():
    """写了 level: high 却忘了写 decision,不该因为"忘了写"就放行。"""
    plugin = _plugin(
        """
        - match: "deploy.*"
          level: high
          reason: 生产部署
        """
    )
    result = _assess(plugin, capability="deploy.production")
    assert result["level"] == "high"
    assert result["decision"] == HUMAN


def test_only_the_matching_capability_is_affected():
    plugin = _plugin(
        """
        - match: "deploy.*"
          decision: block
        """
    )
    assert _assess(plugin, capability="compose.scale")["decision"] == EXECUTE
    assert _assess(plugin, capability="deploy.production")["decision"] == BLOCK


# -- 冻结窗 ---------------------------------------------------------------


def test_a_freeze_blocks_everything_inside_the_window():
    plugin = _plugin(freeze_until="2026-12-31T23:59:59+00:00")
    result = _assess(plugin)
    assert result["decision"] == BLOCK
    assert result["level"] == "high"
    assert "冻结窗" in result["reason"]


def test_a_freeze_beats_a_rule_that_would_have_allowed_it():
    plugin = _plugin(
        """
        - match: "compose.*"
          level: read
          decision: execute
        """,
        freeze_until="2026-12-31T00:00:00+00:00",
    )
    assert _assess(plugin)["decision"] == BLOCK


def test_an_expired_freeze_is_over():
    plugin = _plugin(freeze_until="2026-01-01T00:00:00+00:00")
    assert _assess(plugin)["decision"] == EXECUTE


def test_a_freeze_without_a_timezone_is_read_as_utc():
    """两台机器时区不同时,同一个冻结窗不该有两种解释。"""
    plugin = _plugin(freeze_until="2027-01-01T00:00:00")
    assert _assess(plugin)["decision"] == BLOCK


# -- 写错的配置 -----------------------------------------------------------


@pytest.mark.parametrize(
    "rules,word",
    [
        ("- match: compose.*\n  levl: high\n", "levl"),
        ("- match: compose.*\n  level: slightly\n", "slightly"),
        ("- match: compose.*\n  decision: maybe\n", "maybe"),
        ("- level: high\n", "match"),
        ("- match: compose.*\n", "什么也不做"),
        ("compose: high\n", "列表"),
    ],
)
def test_a_broken_rule_is_named_instead_of_silently_dropped(rules, word):
    """一条读不出来的规则等于"这条规矩不存在",而它明明写在配置里。"""
    with pytest.raises(ValueError) as exc:
        config_mod.parse_rules(rules)
    assert word in str(exc.value)


def test_a_broken_rule_makes_health_false():
    plugin = _plugin("- match: compose.*\n  level: slightly\n")
    assert asyncio.run(plugin.health_check()) is False


# -- 接进核心的那条链 -----------------------------------------------------


class Registry:
    """最小可用的注册表:把真实的策略插件挂上去,别的格子留空。"""

    def __init__(self, plugin, name="risk-policy", version="0.1.0"):
        self.plugin = plugin
        self.manifest = type(
            "M", (), {"name": name, "version": version}
        )()

    def resolve(self, capability, *, tenant="", binding=""):
        if capability != "risk.assess":
            raise LookupError(capability)
        if binding:
            raise LookupError(f"没有服务 binding={binding!r} 的实例")
        return self.plugin

    def _manifest_for_instance(self, provider):
        return self.manifest

    async def run_capability(self, capability, params, **kwargs):
        return await self.plugin.execute_task("assess", params)


def _assess_in_core(plugin, **kwargs):
    context = RiskContext(
        capability=kwargs.pop("capability", "compose.scale"),
        declared_risk=kwargs.pop("declared_risk", "reversible"),
        tenant="acme",
        **kwargs,
    )
    return asyncio.run(assess_risk(context, Registry(plugin)))


def test_the_core_consults_a_deployment_wide_policy_even_for_a_targeted_step():
    """策略是整个部署一份,不是某个仓库一份:step 带着目标,策略照样要生效。"""
    result = _assess_in_core(
        _plugin('- match: "compose.*"\n  decision: human\n  reason: 要人点\n'),
        binding="prod",
    )
    assert result.decision == HUMAN
    plugin_source = next(s for s in result.sources if s["origin"] == "plugin")
    assert plugin_source["plugin"] == "risk-policy"
    assert plugin_source["version"] == "0.1.0"


def test_a_frozen_window_reaches_the_core_decision_as_a_block():
    result = _assess_in_core(_plugin(freeze_until="2027-01-01T00:00:00+00:00"), binding="prod")
    assert result.decision == BLOCK
    assert result.allow_write is False


def test_a_target_specific_policy_still_wins_over_the_shared_one():
    """按目标挂的那一份更严时,它说了算 —— 共享位是退路,不是捷径。"""
    strict = _plugin('- match: "compose.*"\n  decision: block\n  reason: 这台机器冻结\n')
    shared = _plugin()

    class Both(Registry):
        def resolve(self, capability, *, tenant="", binding=""):
            if capability != "risk.assess":
                raise LookupError(capability)
            if binding == "prod":
                return strict
            if binding == "":
                return shared
            raise LookupError(binding)

        async def run_capability(self, capability, params, *, binding="", **kwargs):
            target = strict if binding == "prod" else shared
            return await target.execute_task("assess", params)

    context = RiskContext(capability="compose.scale", declared_risk="reversible", tenant="acme", binding="prod")
    result = asyncio.run(assess_risk(context, Both(shared)))
    assert result.decision == BLOCK
    assert "这台机器冻结" in result.reason


def test_a_broken_policy_does_not_silently_let_a_write_through():
    """可选插件崩了 → 转人工,不是放行。这是核心那条回退,策略包不该绕过它。"""
    class Broken(Registry):
        async def run_capability(self, capability, params, **kwargs):
            raise RuntimeError("policy crashed")

    context = RiskContext(capability="compose.scale", declared_risk="reversible", tenant="acme", binding="prod")
    result = asyncio.run(assess_risk(context, Broken(_plugin())))
    assert result.decision == HUMAN
    assert result.allow_write is False


# -- 运行期改配置 ---------------------------------------------------------


def test_a_config_push_replaces_the_rules_without_restart():
    """设置页改完规则表,核心把值推下来:下一条判定就按新规则走。"""
    plugin = _plugin()
    assert _assess(plugin, capability="deploy.production")["decision"] == EXECUTE

    plugin.configure(
        "risk-policy",
        {
            "rules": '- match: "deploy.*"\n  decision: block\n  reason: 冻结发布\n',
            "freeze_until": "",
        },
        [],
    )

    assert _assess(plugin, capability="deploy.production")["decision"] == BLOCK


def test_a_config_push_for_another_scope_is_ignored():
    plugin = _plugin('- match: "compose.*"\n  decision: human\n')
    plugin.configure("other-scope", {"rules": "", "freeze_until": ""}, [])
    assert _assess(plugin, capability="compose.scale")["decision"] == HUMAN
