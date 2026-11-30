# tests/test_integration/test_saas_bundle.py
"""9.22:SaaS 根 Bundle 与经营子插件。

经营面属于托管实例,不属于核心。这条测试守两件事:

1. 五个经营子插件都在,且**默认不加载**——自建实例装上引擎不该自动多出计费;
2. 核心代码里没有价格、支付、套餐的分支——这些只可能出现在插件里,不在核心。
"""

from __future__ import annotations

from pathlib import Path

from engine.plugin_manager.base import PluginBase, PluginType
from engine.plugin_manager.bundle import manifest_digest
from engine.plugin_manager.manifest import BundleChild, Manifest
from engine.plugin_manager.registry import PluginRegistry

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


# ---------------------------------------------------------------------------
# 根 Bundle:装齐与"必需子插件缺失"
# ---------------------------------------------------------------------------

CORE = ">=0.1.0 <0.2.0"


class _Leaf(PluginBase):
    def __init__(self, version):
        self.version = version
        self.tenant = ""
        self.binding = ""

    async def on_startup(self):
        pass

    async def on_shutdown(self):
        pass

    async def health_check(self):
        return True

    async def handle_event(self, event, data):
        return {}

    async def execute_task(self, task, params):
        return {"version": self.version, "task": task}


def _leaf_manifest(name, capability):
    return Manifest(
        name=name,
        version="1.0.0",
        type=PluginType.ACTION,
        description="saas child",
        api_version=3,
        class_name="Leaf",
        requires_core=CORE,
        capabilities=[capability],
        tasks={capability: capability.replace(".", "_")},
    )


def _saas_bundle(children):
    return Manifest(
        name="saas",
        version="1.0.0",
        type=PluginType.BUNDLE,
        description="saas",
        api_version=3,
        requires_core=CORE,
        children=tuple(children),
    )


def _ref(manifest, child_id, required=True):
    return BundleChild(
        id=child_id,
        release=manifest.release,
        digest=manifest_digest(manifest),
        required=required,
    )


def test_saas_bundle_reports_error_when_a_required_child_is_missing():
    """必需子插件掉了要变成明确的 error —— 不能看起来一切正常。"""
    registry = PluginRegistry()
    leaves = [_leaf_manifest(name, capability) for name, capability in CHILDREN.items()]
    root = _saas_bundle([_ref(leaf, leaf.name) for leaf in leaves])
    for manifest in (*leaves, root):
        registry.register(manifest, _Leaf("1.0.0"))

    installed = registry.releases.install(root.release, tenant="acme")
    assert installed["root"]["state"] == "available"

    registry.releases.records[leaves[2].release].error = "billing offline"
    shown = registry.releases.display(root.release)["root"]
    assert shown["state"] == "error"
    assert "必需子插件" in shown["error"]


def test_saas_bundle_degrades_when_only_an_optional_child_is_missing():
    """可选的掉了是降级,不是失败 —— 经营面可以少一块,核心照常跑。"""
    registry = PluginRegistry()
    leaves = [_leaf_manifest(name, capability) for name, capability in CHILDREN.items()]
    root = _saas_bundle([_ref(leaf, leaf.name, required=index < 2) for index, leaf in enumerate(leaves)])
    for manifest in (*leaves, root):
        registry.register(manifest, _Leaf("1.0.0"))
    registry.releases.install(root.release, tenant="acme")

    registry.releases.records[leaves[-1].release].error = "ops console offline"
    shown = registry.releases.display(root.release)["root"]
    assert shown["state"] == "degraded"
    assert "可选子插件" in shown["error"]


def test_generated_bundle_matches_its_children():
    """根 Bundle 的 digest 必须与子插件当下的清单一致。

    这条是防"改了子插件忘了重跑生成脚本":摘要对不上时,bundle 装出来是错的,
    但看上去一切正常。
    """
    bundle = Manifest.from_yaml(SAAS / "bundle.yaml")
    assert bundle.type == PluginType.BUNDLE
    assert len(bundle.children) == len(CHILDREN)
    for child in bundle.children:
        directory = child.id.removeprefix("saas-")
        manifest = Manifest.from_yaml(SAAS / directory / "plugin.yaml")
        assert child.release == manifest.release
        assert child.digest == manifest_digest(manifest)
