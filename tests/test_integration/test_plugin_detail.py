# tests/test_integration/test_plugin_detail.py
"""插件详情、健康测试、独立降级与资源绑定恢复。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from engine.api.routes import plugins as routes
from engine.api.routes.settings_scopes import ScopeDTO
from engine.plugin_manager import bindings
from engine.plugin_manager.base import PluginBase, PluginType
from engine.plugin_manager.manifest import Manifest
from engine.plugin_manager.registry import PluginRegistry, registry
from engine.shared.settings_store import JsonlSettingsStore


class _Plugin(PluginBase):
    def __init__(self):
        self.binding = "old"
        self.tenant = ""
        self.healthy = True

    async def on_startup(self): pass
    async def on_shutdown(self): pass
    async def health_check(self): return self.healthy
    async def handle_event(self, event, data): return {}
    async def execute_task(self, task, params): return {"task": task}


def _request():
    return SimpleNamespace(scope={"actor": None, "identity": None, "workspace": "acme"})


def _setup(monkeypatch, tmp_path):
    registry._reset()
    instance = _Plugin()
    manifest = Manifest(
        name="demo", version="1.0.0", type=PluginType.ACTION, description="demo",
        class_name="Plugin", capabilities=["demo.read"], binding="old",
    )
    registry.register(manifest, instance, source="builtin")
    monkeypatch.setattr(routes, "require", lambda *args, **kwargs: None)
    monkeypatch.setattr(routes, "require_deployment", lambda *args, **kwargs: None)
    monkeypatch.setattr(routes, "workspace_access", lambda _request: "acme")
    monkeypatch.setattr(routes, "by_of", lambda *_args: "tester")

    async def empty_lifecycle(_tenant): return []
    async def no_reconcile(*_args, **_kwargs): return None
    async def no_audit(*_args, **_kwargs): return None
    monkeypatch.setattr(routes.lifecycle, "load", empty_lifecycle)
    monkeypatch.setattr(routes.lifecycle, "reconcile", no_reconcile)
    monkeypatch.setattr(routes.audit, "record", no_audit)
    store = JsonlSettingsStore(tmp_path / "settings.json")
    monkeypatch.setattr(bindings, "create_settings_store", lambda: store)
    return instance


def _scopes():
    return [
        ScopeDTO(name="demo", fields=[], missing=[], owner="demo"),
        ScopeDTO(name="other", fields=[], missing=[], owner="other"),
    ]


def test_detail_health_binding_and_restore(monkeypatch, tmp_path):
    instance = _setup(monkeypatch, tmp_path)

    async def scopes(_request): return _scopes()
    async def entries(*, tenant="", limit=100):
        assert tenant == "acme"
        return [
            {"id": 1, "actor_name": "tester", "action": "plugin.bind", "target": "demo", "detail": {}, "created_at": "now"},
            {"id": 2, "actor_name": "tester", "action": "plugin.bind", "target": "other", "detail": {}, "created_at": "now"},
        ]
    monkeypatch.setattr(routes, "list_scopes", scopes)
    monkeypatch.setattr(routes.audit, "latest", entries)

    detail = asyncio.run(routes.plugin_detail("demo", _request()))
    assert detail.plugin.name == "demo"
    assert [scope["name"] for scope in detail.scopes] == ["demo"]
    assert detail.scopes[0]["owner"] == "demo"
    assert [row.target for row in detail.logs] == ["demo"]
    assert detail.releases

    healthy = asyncio.run(routes.test_plugin("demo", _request()))
    assert healthy.ok and healthy.checks[0].instance == "demo"
    instance.healthy = False
    unhealthy = asyncio.run(routes.test_plugin("demo", _request()))
    assert not unhealthy.ok and "false" in unhealthy.checks[0].error

    bound = asyncio.run(routes.bind_plugin("demo", routes.PluginBindingDTO(binding="prod"), _request()))
    assert bound.plugin.name == "demo"
    assert instance.binding == "prod"
    assert registry.resolve("demo.read", binding="prod") is instance
    with pytest.raises(LookupError):
        registry.resolve("demo.read", binding="old")

    instance.binding = "old"
    asyncio.run(bindings.apply(registry))
    assert instance.binding == "prod"


def test_binding_save_failure_restores_previous_target(monkeypatch, tmp_path):
    instance = _setup(monkeypatch, tmp_path)

    async def fail_save(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(routes.bindings, "save", fail_save)
    with pytest.raises(routes.HTTPException) as failure:
        asyncio.run(routes.bind_plugin("demo", routes.PluginBindingDTO(binding="prod"), _request()))
    assert failure.value.status_code == 503
    assert instance.binding == "old"


def test_configuration_and_audit_failures_do_not_hide_lifecycle(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path)

    async def broken_scopes(_request): raise RuntimeError("settings down")
    async def broken_audit(*, tenant="", limit=100): raise RuntimeError("audit down")
    monkeypatch.setattr(routes, "list_scopes", broken_scopes)
    monkeypatch.setattr(routes.audit, "latest", broken_audit)

    detail = asyncio.run(routes.plugin_detail("demo", _request()))
    assert detail.plugin.name == "demo"
    assert detail.plugin.lifecycle is not None
    assert "配置接口暂时不可用" in detail.configuration_error
    assert "审计接口暂时不可用" in detail.logs_error
    assert detail.scopes == [] and detail.logs == []


def test_binding_requires_a_running_instance(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path)
    with pytest.raises(LookupError):
        PluginRegistry().set_binding("missing", "prod")
    with pytest.raises(ValueError):
        registry.set_binding("demo", "../prod")
