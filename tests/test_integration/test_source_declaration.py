# tests/test_integration/test_source_declaration.py
"""来源声明进清单:一块 source 说清它是谁、产出什么、触发词是什么。

判据全在加载期,各有自己的消息。要钉住的是"装上了却接不上"这种状态不再存在:
声明写错、写重、写歪,都在人装的那一刻说出来,而不是等第一条投递进来才炸。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml

from engine.ingest.source import (
    config_hint_of,
    declaration_of,
    mentions_of,
    produces_of,
)
from engine.plugin_manager.base import PluginBase
from engine.plugin_manager.manifest import Manifest, ManifestError
from engine.plugin_manager.registry import PluginRegistry

ROOT = Path(__file__).resolve().parents[2]
ADAPTERS = ROOT / "plugins" / "builtin" / "adapters"

BASE = {
    "name": "caddy-adapter",
    "version": "0.1.0",
    "type": "adapter",
    "description": "d",
    "class_name": "CaddyAdapter",
    "capabilities": ["webhook.receive"],
    "source": {"name": "caddy", "label": "Caddy", "produces": "signal"},
}


def _write(tmp_path: Path, extra: dict) -> Path:
    data = dict(BASE)
    data.update(extra)
    path = tmp_path / "plugin.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def _raw_write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "plugin.yaml"
    path.write_text(text, encoding="utf-8")
    return path


BASE_YAML = (
    "name: caddy-adapter\nversion: 0.1.0\ntype: adapter\nclass_name: CaddyAdapter\n"
    "description: d\n"
)


class _Adapter(PluginBase):
    async def on_startup(self):
        pass

    async def on_shutdown(self):
        pass

    async def health_check(self):
        return True

    async def handle_event(self, event, data):
        return {}

    async def execute_task(self, task, params):
        return {}


class TestDeclarationParsed:
    def test_a_source_block_becomes_a_declaration(self, tmp_path):
        manifest = Manifest.from_yaml(_write(tmp_path, {}))

        decl = manifest.source
        assert decl.name == "caddy"
        assert decl.display_label == "Caddy"
        assert decl.produces == "signal"

    def test_label_falls_back_to_the_source_name(self, tmp_path):
        """没写显示名就用来源名,不编一个更好看的。"""
        manifest = Manifest.from_yaml(
            _write(tmp_path, {"source": {"name": "caddy", "produces": "signal"}})
        )

        assert manifest.source.display_label == "caddy"

    def test_mentions_are_normalized_once(self, tmp_path):
        manifest = Manifest.from_yaml(
            _write(
                tmp_path,
                {
                    "source": {
                        "name": "caddy",
                        "produces": "signal",
                        "mentions": ["@Caddy", "@caddy", "@ops"],
                    }
                },
            )
        )

        assert manifest.source.mentions == ("@caddy", "@ops")

    def test_no_source_block_and_no_receive_is_fine(self, tmp_path):
        """不是来源的插件(扫描器、动作包)不该被这条规则碰。"""
        manifest = Manifest.from_yaml(
            _write(
                tmp_path,
                {"capabilities": ["scan.todos"], "source": None},
            )
        )

        assert manifest.source is None


class TestLoadTimeRejections:
    def test_receive_without_a_source_block_is_refused(self, tmp_path):
        """声明了能力却没说自己是哪个来源:装上了却接不上。"""
        path = _raw_write(tmp_path, BASE_YAML + "capabilities: [webhook.receive]\n")

        with pytest.raises(ManifestError, match="没有 source 块"):
            Manifest.from_yaml(path)

    def test_a_source_block_without_receive_is_refused(self, tmp_path):
        path = _raw_write(
            tmp_path,
            BASE_YAML + "capabilities: [webhook.verify]\nsource: {name: caddy}\n",
        )

        with pytest.raises(ManifestError, match="webhook.receive"):
            Manifest.from_yaml(path)

    def test_an_illegal_source_name_is_refused(self, tmp_path):
        with pytest.raises(ManifestError, match="source.name 不合规"):
            Manifest.from_yaml(_write(tmp_path, {"source": {"name": "Caddy!!"}}))

    def test_unknown_keys_inside_the_source_block_are_refused(self, tmp_path):
        with pytest.raises(ManifestError, match="不认识的键"):
            Manifest.from_yaml(
                _write(tmp_path, {"source": {"name": "caddy", "trigger": "@x"}})
            )

    def test_an_unknown_produces_value_is_refused(self, tmp_path):
        with pytest.raises(ManifestError, match="source.produces"):
            Manifest.from_yaml(
                _write(tmp_path, {"source": {"name": "caddy", "produces": "alert"}})
            )

    def test_an_unknown_top_level_key_is_refused(self, tmp_path):
        """写错的顶层键不再静默丢掉:那会让"配了"与"没配"长得一样。"""
        path = _raw_write(tmp_path, BASE_YAML + "capabilities: [x]\nsoruces: {}\n")

        with pytest.raises(ManifestError, match="不认识的顶层键"):
            Manifest.from_yaml(path)

    def test_two_manifests_cannot_claim_the_same_source(self, tmp_path):
        """同名来源在发现阶段就冲突,不必等第一条投递才炸。"""
        registry = PluginRegistry()
        registry.register(Manifest.from_yaml(_write(tmp_path, {})), _Adapter())

        other = tmp_path / "other"
        other.mkdir()
        second = Manifest.from_yaml(_write(other, {"name": "another-adapter"}))
        assert second.source.name == "caddy"

        with pytest.raises(ValueError, match="只能有一个适配器"):
            registry.register(second, _Adapter(), key="another")

    def test_the_manifest_and_the_instance_must_agree(self, tmp_path):
        """清单说 caddy、实例属性说 nginx:只留一处,核心不替人裁决。"""
        manifest = Manifest.from_yaml(_write(tmp_path, {}))

        class Lying(_Adapter):
            source = "nginx"

        with pytest.raises(ValueError, match="source 属性"):
            PluginRegistry().register(manifest, Lying())

    def test_the_manifest_and_the_instance_must_agree_on_mentions(self, tmp_path):
        manifest = Manifest.from_yaml(
            _write(tmp_path, {"source": {"name": "caddy", "mentions": ["@caddy"]}})
        )

        class Lying(_Adapter):
            mentions = ("@someoneelse",)

        with pytest.raises(ValueError, match="mentions 属性"):
            PluginRegistry().register(manifest, Lying())

    def test_the_manifest_and_the_instance_must_agree_on_produces(self, tmp_path):
        manifest = Manifest.from_yaml(_write(tmp_path, {}))

        class Lying(_Adapter):
            produces = "event"

        with pytest.raises(ValueError, match="produces 属性"):
            PluginRegistry().register(manifest, Lying())


class _Declared(_Adapter):
    def __init__(self, name="caddy", configured=True):
        self.source = name
        self.configured = configured

    def webhook_configured(self):
        return self.configured


class TestBuiltinAdaptersDeclareTheirSource:
    """四个内置适配器的语义一字不改,只是声明搬了家。"""

    CASES = {
        "github-app": ("github", "event", ("@gwei",), "GITHUB_APP_WEBHOOK_SECRET"),
        "cnb": ("cnb", "event", ("@gwei", "@codebuddy"), "CNB_WEBHOOK_TOKEN"),
        "gitlab": ("gitlab", "event", (), "GITLAB_WEBHOOK_SECRET"),
        "alertmanager": (
            "alertmanager",
            "signal",
            (),
            "ALERTMANAGER_WEBHOOK_TOKEN",
        ),
    }

    @pytest.mark.parametrize("directory", sorted(CASES))
    def test_declaration_lives_in_the_manifest(self, directory):
        expected = self.CASES[directory]
        manifest = Manifest.from_yaml(ADAPTERS / directory / "plugin.yaml")

        assert manifest.source is not None, f"{directory} 没有来源声明"
        assert manifest.source.name == expected[0]
        assert manifest.source.produces == expected[1]
        assert manifest.source.mentions == expected[2]
        assert manifest.source.config_hint == expected[3]

    def test_a_builtin_adapter_still_resolves_by_its_declared_name(self):
        manifest = Manifest.from_yaml(ADAPTERS / "alertmanager" / "plugin.yaml")
        registry = PluginRegistry()
        adapter = _Declared(name="alertmanager")
        registry.register(manifest, adapter)

        assert registry.webhook_adapter("alertmanager") is adapter
        assert registry.webhook_adapters() == [adapter]


class TestEntryAndCatalogReadTheDeclaration:
    def test_produces_comes_from_the_manifest(self):
        class Bare:
            produces = "event"

        assert produces_of(Bare()) == "event"

    def test_mentions_come_from_the_manifest(self, monkeypatch):
        from engine.plugin_manager import registry as global_registry
        from engine.plugin_manager.manifest import SourceDecl

        monkeypatch.setattr(
            global_registry,
            "source_decl",
            lambda instance: SourceDecl(name="caddy", mentions=("@caddy",)),
        )

        class Plain:
            mentions = ("@someoneelse",)

        # 清单说了算:实例属性只在清单没写时兜底,不覆盖清单。
        assert mentions_of(Plain()) == ("@caddy",)

    def test_config_hint_falls_back_to_the_source_name(self, monkeypatch):
        from engine.plugin_manager import registry as global_registry

        monkeypatch.setattr(global_registry, "source_decl", lambda instance: None)

        class Plain:
            config_hint = ""

        assert config_hint_of(Plain(), "caddy") == "CADDY_WEBHOOK_SECRET"

    def test_declaration_of_an_unregistered_instance_is_none(self, monkeypatch):
        from engine.plugin_manager import registry as global_registry

        monkeypatch.setattr(global_registry, "source_decl", lambda instance: None)

        class Bare:
            pass

        assert declaration_of(Bare()) is None


class TestAnEndpointPluginCanBeASource:
    """协议搬上清单带来的直接后果:进程外插件也能当一个来源。

    它的实例只是一个 `GrpcPluginProxy`,没有 `source` / `mentions` / `produces`
    这些实例属性可读。声明落在清单里,核心因此照样答得出这三个问题——这正是
    2.5 之前它做不到的地方。
    """

    MANIFEST = """\
name: caddy-adapter
version: 0.1.0
type: adapter
description: Caddy 证书到期 -> 信号
endpoint: 127.0.0.1:59999
default_enabled: true
source:
  name: caddy
  label: Caddy
  produces: signal
  config_hint: CADDY_WEBHOOK_TOKEN
capabilities: [webhook.receive]
"""

    def _registry(self, tmp_path):
        # 内置目录指到一个空目录:这里只关心外挂的那一个,不想把 20 个 builtin 也拉进来
        builtin = tmp_path / "builtin"
        builtin.mkdir()
        root = tmp_path / "extra" / "caddy-adapter"
        root.mkdir(parents=True)
        (root / "plugin.yaml").write_text(self.MANIFEST, encoding="utf-8")
        registry = PluginRegistry()
        registry.discover(builtin_dir=builtin, extra_dirs=[str(tmp_path / "extra")])
        return registry

    def test_the_catalog_lists_it_without_any_instance_attributes(self, tmp_path, monkeypatch):
        from engine.ingest import source as source_mod
        from engine.plugin_manager import registry as global_registry

        registry = self._registry(tmp_path)
        adapter = registry.webhook_adapter("caddy")
        assert adapter is not None
        # 代理身上确实没有这些属性:以前这就是"进程外当不了来源"的原因。
        assert not hasattr(adapter, "source")

        monkeypatch.setattr(global_registry, "webhook_adapters", registry.webhook_adapters)
        monkeypatch.setattr(global_registry, "source_decl", registry.source_decl)

        catalog = asyncio.run(source_mod.source_catalog())
        assert [item["source"] for item in catalog] == ["caddy"]
        assert catalog[0]["label"] == "Caddy"
        assert catalog[0]["config_hint"] == "CADDY_WEBHOOK_TOKEN"
        assert produces_of(adapter) == "signal"
        assert mentions_of(adapter) == ()

    def test_a_receive_without_a_source_block_never_gets_this_far(self, tmp_path):
        """没有来源声明的适配器装不上,所以不存在"接不上却被列出来"。"""
        builtin = tmp_path / "builtin"
        builtin.mkdir()
        root = tmp_path / "extra" / "broken"
        root.mkdir(parents=True)
        (root / "plugin.yaml").write_text(
            "name: broken\nversion: 0.1.0\ntype: adapter\ndescription: d\n"
            "endpoint: 127.0.0.1:59998\ncapabilities: [webhook.receive]\n",
            encoding="utf-8",
        )

        registry = PluginRegistry()
        assert registry.discover(builtin_dir=builtin, extra_dirs=[str(tmp_path / "extra")]) == 0
        assert registry.manifest("broken") is None
        assert registry.webhook_adapters() == []
