# tests/test_integration/test_local_distribution.py
"""本地发行:档位过滤、目录不可达,以及离线安装不依赖目录。"""

from __future__ import annotations

import textwrap
from pathlib import Path

from engine.plugin_manager.catalog import catalog_status
from engine.plugin_manager.registry import PluginRegistry
from engine.shared.config import config


def _manifest(root: Path, name: str, deployments: str) -> Path:
    """在临时目录造一个可导入的插件包(discover 按 `<目录>.plugin` 导入)。"""
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "plugin.yaml").write_text(
        textwrap.dedent(
            f"""
            name: {name}
            version: 1.0.0
            type: agent
            class_name: Something
            description: test
            capabilities: [test.{name}]
            """
        )
        + deployments,
        encoding="utf-8",
    )
    (folder / "__init__.py").write_text("", encoding="utf-8")
    (folder / "plugin.py").write_text("class Something:\n    pass\n", encoding="utf-8")
    return folder


def test_self_hosted_skips_saas_only_plugins_and_says_why(tmp_path, monkeypatch):
    monkeypatch.setattr(config.settings, "deployment_mode", "self-hosted", raising=False)
    _manifest(tmp_path, "billingpanel", "deployments: [saas]\n")
    _manifest(tmp_path, "scanagent", "deployments: [saas, self-hosted]\n")
    registry = PluginRegistry()
    monkeypatch.syspath_prepend(str(tmp_path))
    registry.discover(builtin_dir=tmp_path)

    names = {state.manifest.name for state in registry.states()}
    assert "billingpanel" in names
    assert "scanagent" in names

    billing = next(state for state in registry.states() if state.manifest.name == "billingpanel")
    assert billing.enabled is False
    assert billing.platform_available is False
    assert "saas" in billing.reason
    assert "self-hosted" in billing.reason

    scan = next(state for state in registry.states() if state.manifest.name == "scanagent")
    assert scan.enabled is True


def test_saas_mode_loads_the_same_plugin_that_self_hosted_skips(tmp_path, monkeypatch):
    monkeypatch.setattr(config.settings, "deployment_mode", "saas", raising=False)
    _manifest(tmp_path, "billingpanel", "deployments: [saas]\n")
    registry = PluginRegistry()
    monkeypatch.syspath_prepend(str(tmp_path))
    registry.discover(builtin_dir=tmp_path)
    state = next(item for item in registry.states() if item.manifest.name == "billingpanel")
    assert state.enabled is True


def test_plugins_without_a_deployment_declaration_load_everywhere(tmp_path, monkeypatch):
    monkeypatch.setattr(config.settings, "deployment_mode", "self-hosted", raising=False)
    _manifest(tmp_path, "plainagent", "")
    registry = PluginRegistry()
    monkeypatch.syspath_prepend(str(tmp_path))
    registry.discover(builtin_dir=tmp_path)
    assert registry.states()[0].enabled is True


def test_no_catalog_is_stated_as_such_not_as_an_error():
    status = catalog_status("")
    assert status["configured"] is False
    assert status["reachable"] is False
    assert "离线包" in status["reason"]


def test_unreachable_catalog_is_reported_without_raising():
    status = catalog_status("http://127.0.0.1:1/catalog.json", timeout_s=1.0)
    assert status["configured"] is True
    assert status["reachable"] is False
    assert "不可达" in status["reason"]
