# tests/test_integration/test_capability_resolution.py
"""能力解析:按 (租户, 目标) 精确选择提供者,不跨目标回退。"""

from __future__ import annotations

import asyncio

import pytest

from engine.plugin_manager.base import PluginBase, PluginType
from engine.plugin_manager.manifest import Manifest
from engine.plugin_manager.registry import PluginRegistry


class FakePlugin(PluginBase):
    def __init__(self, tag: str, tenant: str = "", binding: str = "") -> None:
        self.tag = tag
        self.tenant = tenant
        self.binding = binding


    async def on_startup(self) -> None:
        pass

    async def on_shutdown(self) -> None:
        pass

    async def health_check(self) -> bool:
        return True

    async def handle_event(self, event, data):
        return {}

    async def execute_task(self, task, params):
        return {"tag": self.tag, "task": task}


def _manifest(name: str, capability: str, task: str, priority: int = 0) -> Manifest:
    return Manifest(
        name=name,
        version="1.0.0",
        type=PluginType.AGENT,
        description="fake",
        class_name="FakePlugin",
        capabilities=[capability],
        tasks={capability: task},
        capabilities_priority={capability: priority},
    )


def _registry_with_two_targets() -> PluginRegistry:
    reg = PluginRegistry()
    reg.register(
        _manifest("compose-a", "compose.scale", "scale_a", priority=1),
        FakePlugin("a", tenant="tenant-a", binding="target-a"),
    )
    reg.register(
        _manifest("compose-b", "compose.scale", "scale_b", priority=9),
        FakePlugin("b", tenant="tenant-b", binding="target-b"),
    )
    reg.register(
        _manifest("control", "issue.read", "read_issue"),
        FakePlugin("control"),
    )
    return reg


def test_resolve_prefers_exact_target_over_priority():
    reg = _registry_with_two_targets()
    provider = reg.resolve("compose.scale", tenant="tenant-a", binding="target-a")
    assert provider.tag == "a"  # 优先级低,但目标对


def test_resolve_never_falls_back_to_another_target():
    reg = _registry_with_two_targets()
    with pytest.raises(LookupError, match="没有服务"):
        reg.resolve("compose.scale", tenant="tenant-c", binding="target-c")


def test_control_plane_capability_resolves_with_empty_target():
    reg = _registry_with_two_targets()
    provider = reg.resolve("issue.read", tenant="", binding="")
    assert provider.tag == "control"


def test_run_capability_routes_to_target_and_uses_its_task_name():
    reg = _registry_with_two_targets()
    result = asyncio.run(
        reg.run_capability("compose.scale", {}, tenant="tenant-b", binding="target-b")
    )
    assert result == {"tag": "b", "task": "scale_b"}


def test_run_capability_without_target_has_nobody_to_call():
    """不给 (租户, 目标) 就是不指定谁干活:两个提供者都只服务各自的目标,一个都不该被选中。

    这里不按优先级挑一个:挑中的那个会拿别人的账去动别人的环境。
    """
    reg = _registry_with_two_targets()
    with pytest.raises(LookupError, match="没有服务"):
        asyncio.run(reg.run_capability("compose.scale", {}))


def test_capability_bindings_lists_all_providers():
    reg = _registry_with_two_targets()
    rows = reg.capability_bindings("compose.scale")
    assert {(name, tenant, binding) for name, tenant, binding, _ in rows} == {
        ("compose-a", "tenant-a", "target-a"),
        ("compose-b", "tenant-b", "target-b"),
    }


def test_one_manifest_can_serve_multiple_tenants():
    reg = PluginRegistry()
    manifest = _manifest("compose", "compose.scale", "scale")
    reg.register(
        manifest, FakePlugin("a", tenant="t-a", binding="b-a"), key="compose@t-a/b-a"
    )
    reg.register(
        manifest, FakePlugin("b", tenant="t-b", binding="b-b"), key="compose@t-b/b-b"
    )
    assert reg.resolve("compose.scale", tenant="t-a", binding="b-a").tag == "a"
    assert reg.resolve("compose.scale", tenant="t-b", binding="b-b").tag == "b"
    assert set(reg.names()) == {"compose@t-a/b-a", "compose@t-b/b-b"}


def test_same_name_with_different_manifest_is_rejected():
    reg = PluginRegistry()
    reg.register(_manifest("compose", "compose.scale", "scale"), FakePlugin("a"))
    with pytest.raises(ValueError, match="different manifest"):
        reg.register(_manifest("compose", "compose.scale", "other"), FakePlugin("b"))


def test_duplicate_instance_key_is_rejected():
    reg = PluginRegistry()
    reg.register(_manifest("compose", "compose.scale", "scale"), FakePlugin("a"), key="k")
    with pytest.raises(ValueError, match="Duplicate plugin instance key"):
        reg.register(_manifest("compose", "compose.scale", "scale"), FakePlugin("b"), key="k")


def test_shared_provider_serves_any_tenant():
    reg = PluginRegistry()
    reg.register(
        _manifest("shared", "issue.read", "read"),
        FakePlugin("shared", tenant="", binding="target-x"),
    )
    assert reg.resolve("issue.read", tenant="tenant-z", binding="target-x").tag == "shared"


def test_exact_tenant_wins_over_shared():
    reg = PluginRegistry()
    reg.register(
        _manifest("shared", "issue.read", "read", priority=99),
        FakePlugin("shared", tenant="", binding="b"),
    )
    reg.register(
        _manifest("exact", "issue.read", "read", priority=1),
        FakePlugin("exact", tenant="t", binding="b"),
    )
    assert reg.resolve("issue.read", tenant="t", binding="b").tag == "exact"


def test_get_by_manifest_name_when_unique():
    reg = PluginRegistry()
    reg.register(_manifest("compose", "compose.scale", "scale"), FakePlugin("a"))
    assert reg.get("compose").tag == "a"


# ---------------------------------------------------------------------------
# 解析不到时的话要说得清"是谁把路堵了"
# ---------------------------------------------------------------------------


def _registry_with_declared_but_unloaded(tmp_path, monkeypatch) -> PluginRegistry:
    """sensor-agent 发现到了、但这个部署没提供它 —— 与真机上"感知未执行"同一个形状。"""
    plugin_dir = tmp_path / "sensor"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.yaml").write_text(
        "\n".join(
            [
                "name: sensor-agent",
                "version: 2.0.0",
                "type: agent",
                "description: 感知",
                "class_name: FakePlugin",
                "capabilities:",
                "- issue.llm_analysis",
                "tasks:",
                "  issue.llm_analysis: analyze",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PLUGINS_ENABLED", "unrelated-plugin")
    reg = PluginRegistry()
    reg.discover(builtin_dir=tmp_path)
    return reg


def _registry_with_skipped(tmp_path) -> PluginRegistry:
    """清单声明了只能在别的部署档跑 —— 装不上要说得出为什么,而不是凭空消失。"""
    plugin_dir = tmp_path / "cloud-only"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.yaml").write_text(
        "\n".join(
            [
                "name: cloud-sensor",
                "version: 2.0.0",
                "type: agent",
                "description: 只给 saas",
                "class_name: FakePlugin",
                "deployments: [saas]",
                "capabilities:",
                "- issue.llm_analysis",
                "tasks:",
                "  issue.llm_analysis: analyze",
            ]
        ),
        encoding="utf-8",
    )
    reg = PluginRegistry()
    reg.discover(builtin_dir=tmp_path)
    return reg


def test_missing_capability_names_the_plugin_the_deployment_hid(tmp_path, monkeypatch):
    """档位不符的插件也要点名:它确实声明了这个能力,只是装在这里跑不了。"""
    from engine.shared.config import config

    monkeypatch.setattr(config.settings, "deployment_mode", "selfhost")
    reg = _registry_with_skipped(tmp_path)
    with pytest.raises(LookupError) as exc:
        reg.resolve("issue.llm_analysis", tenant="acme")
    message = str(exc.value)
    assert "这个部署里没有提供者" in message
    assert "cloud-sensor" in message
    assert "saas" in message


def test_missing_capability_names_the_whitelist_that_hid_the_plugin(tmp_path, monkeypatch):
    """部署级关着时,报的是这个部署没提供谁、为什么,而不是一句 available=[]。"""
    reg = _registry_with_declared_but_unloaded(tmp_path, monkeypatch)
    with pytest.raises(LookupError) as exc:
        reg.resolve("issue.llm_analysis", tenant="acme")
    message = str(exc.value)
    assert "这个部署里没有提供者" in message
    assert "sensor-agent" in message
    assert "PLUGINS_ENABLED" in message


def test_missing_capability_names_the_tenant_that_switched_it_off():
    reg = PluginRegistry()
    reg.register(_manifest("sensor-agent", "issue.llm_analysis", "analyze"), FakePlugin("s"))
    reg.set_tenant_decisions("acme", {"sensor-agent": False})
    with pytest.raises(LookupError, match="在租户 'acme' 上被关掉了:sensor-agent"):
        reg.resolve("issue.llm_analysis", tenant="acme")
    assert reg.resolve("issue.llm_analysis", tenant="other").tag == "s"


def test_missing_capability_points_at_the_target_that_does_not_match():
    reg = PluginRegistry()
    reg.register(
        _manifest("compose", "compose.scale", "scale"),
        FakePlugin("a", tenant="tenant-a", binding="target-a"),
    )
    with pytest.raises(LookupError) as exc:
        reg.resolve("compose.scale", tenant="tenant-a", binding="target-b")
    message = str(exc.value)
    assert "binding='target-b'" in message
    assert "compose" in message


def test_capability_nobody_declares_keeps_the_plain_answer():
    """没人声明这个能力时不要编一个提供者出来 —— 空列表就是事实。"""
    reg = _registry_with_two_targets()
    with pytest.raises(LookupError, match="available"):
        reg.resolve("nobody.claims.this")
