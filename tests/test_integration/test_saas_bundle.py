# tests/test_integration/test_saas_bundle.py
"""9.22:SaaS 根 Bundle 与经营子插件。

经营面属于托管实例,不属于核心。这条测试守两件事:

1. 五个经营子插件都在,且**默认不加载**——自建实例装上引擎不该自动多出计费;
2. 核心代码里没有价格、支付、套餐的分支——这些只可能出现在插件里,不在核心。
"""

from __future__ import annotations

from pathlib import Path

from engine.plugin_manager.manifest import Manifest

SAAS = Path(__file__).resolve().parents[2] / "plugins/builtin/saas"

CHILDREN = {
    "onboarding": "onboarding.start",
    "plans": "entitlement.check",
    "billing": "billing.record",
    "catalog": "catalog.list",
    "ops": "ops.console",
}


def test_each_operator_plugin_exists_and_is_opt_in():
    for directory, capability in CHILDREN.items():
        manifest = Manifest.from_yaml(SAAS / directory / "plugin.yaml")
        assert capability in manifest.capabilities
        # 自建实例不该自动长出经营面:装上引擎 ≠ 开了账单。
        assert manifest.default_enabled is False


def _core_sources() -> str:
    """核心自己的源码。虚拟环境与缓存不算——那里面的第三方包当然会提到支付。"""
    root = Path(__file__).resolve().parents[2] / "engine"
    parts = []
    for path in root.rglob("*.py"):
        if ".venv" in path.parts or "__pycache__" in path.parts:
            continue
        parts.append(path.read_text(encoding="utf-8"))
    return "\n".join(parts)


def test_capability_names_do_not_leak_into_core_capabilities():
    """经营能力是插件声明的;核心代码里不该出现它们。"""
    text = _core_sources()
    for capability in CHILDREN.values():
        assert capability not in text, f"核心代码里出现了经营能力 {capability}"


def test_core_has_no_money_branches():
    """核心不处理钱:没有价格、支付、订阅的分支。"""
    text = _core_sources().lower()
    for word in ("stripe", "payment_intent", "price_cents", "subscription_status"):
        assert word not in text, f"核心代码里出现了 {word}"
