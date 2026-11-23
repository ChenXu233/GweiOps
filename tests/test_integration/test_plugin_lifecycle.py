# tests/test_integration/test_plugin_lifecycle.py
"""六类生命周期对象持久化、作用域隔离与卡片状态。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace

from engine.plugin_manager import lifecycle, tenancy
from engine.plugin_manager.base import PluginBase
from engine.plugin_manager.manifest import Manifest
from engine.plugin_manager.registry import PluginRegistry
from engine.shared.settings_store import JsonlSettingsStore


class _Plugin(PluginBase):
    tenant = ""
    binding = ""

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


def _registry(tmp_path, monkeypatch):
    path = tmp_path / "plugin.yaml"
    path.write_text(
        """name: acme-lifecycle
version: 1.0.0
type: action
description: lifecycle
class_name: Plugin
capabilities: [demo.read]
""",
        encoding="utf-8",
    )
    registry = PluginRegistry()
    registry.register(Manifest.from_yaml(path), _Plugin())
    store = JsonlSettingsStore(tmp_path / "lifecycle.json")
    monkeypatch.setattr(lifecycle, "create_settings_store", lambda: store)
    return registry, store


def test_objects_persist_with_instance_workspace_and_resource_scopes(tmp_path, monkeypatch):
    registry, store = _registry(tmp_path, monkeypatch)
    registry.set_tenant_decisions("beta", {"acme-lifecycle": False})

    async def grants():
        return [
            tenancy.TenancyRow(tenant="acme", plugin="acme-lifecycle", enabled=True),
            tenancy.TenancyRow(tenant="beta", plugin="acme-lifecycle", enabled=False),
        ]

    monkeypatch.setattr(tenancy, "all_rows", grants)
    asyncio.run(lifecycle.reconcile(registry))
    asyncio.run(
        lifecycle.save(
            "binding", "acme-lifecycle", "unbound", workspace="acme", resource="server-1"
        )
    )

    raw = asyncio.run(store.load())
    assert "release:acme-lifecycle" in raw[""][lifecycle.SCOPE]
    assert "grant:acme-lifecycle" in raw["acme"][lifecycle.SCOPE]
    assert "binding:acme-lifecycle:server-1" in raw["acme"][lifecycle.SCOPE]

    acme_objects = asyncio.run(lifecycle.load("acme"))
    beta_objects = asyncio.run(lifecycle.load("beta"))
    acme_grants = [obj for obj in acme_objects if obj["kind"] == "grant"]
    beta_grants = [obj for obj in beta_objects if obj["kind"] == "grant"]
    assert acme_grants[0]["workspace"] == "acme"
    assert beta_grants[0]["workspace"] == "beta"
    assert all(obj.get("workspace") != "acme" for obj in beta_objects)

    acme_state = registry.states(tenant="acme")[0]
    acme = lifecycle.snapshot(acme_state, "acme", acme_objects, registry)
    assert acme["status"] == "needs_binding"
    assert acme["release"]["scope"] == "instance"
    assert acme["grant"]["scope"] == "workspace"
    assert acme["bindings"][0]["scope"] == "resource"

    asyncio.run(
        lifecycle.save(
            "binding", "acme-lifecycle", "bound", workspace="acme", resource="server-1"
        )
    )
    acme = lifecycle.snapshot(
        acme_state, "acme", asyncio.run(lifecycle.load("acme")), registry
    )
    assert acme["status"] == "available"
    assert acme["release"]["attributes"]["digest"].startswith("sha256:")

    beta_state = registry.states(tenant="beta")[0]
    beta = lifecycle.snapshot(beta_state, "beta", beta_objects, registry)
    assert beta["status"] == "needs_grant"


def test_cards_distinguish_install_configuration_activation_binding_and_runtime(tmp_path, monkeypatch):
    registry, _store = _registry(tmp_path, monkeypatch)
    state = registry.states(tenant="acme")[0]
    objects = asyncio.run(lifecycle.load("acme"))
    assert lifecycle.snapshot(state, "acme", objects, registry)["status"] == "not_installed"

    from engine.shared.config import config

    scope = SimpleNamespace(owner="acme-lifecycle", name="demo")
    monkeypatch.setattr(config, "list_scopes", lambda: [scope])
    monkeypatch.setattr(config, "validate_scope", lambda _name, _tenant: ["TOKEN"])
    assert lifecycle.snapshot(state, "acme", None, registry)["status"] == "needs_configuration"
    monkeypatch.setattr(config, "validate_scope", lambda _name, _tenant: [])

    offline = replace(state, platform_available=False, enabled=False)
    assert lifecycle.snapshot(offline, "acme", None, registry)["status"] == "degraded"
    broken = replace(state, error="startup failed")
    assert lifecycle.snapshot(broken, "acme", None, registry)["status"] == "error"


def test_lifecycle_read_api_uses_the_same_snapshot(tmp_path, monkeypatch):
    registry, _store = _registry(tmp_path, monkeypatch)
    monkeypatch.setattr(tenancy, "all_rows", lambda: asyncio.sleep(0, result=[]))
    asyncio.run(lifecycle.reconcile(registry))

    from engine.api.routes import plugins as routes

    monkeypatch.setattr(routes, "registry", registry)
    monkeypatch.setattr(routes, "require", lambda *args, **kwargs: None)
    monkeypatch.setattr(routes, "workspace_access", lambda _request: "acme")
    result = asyncio.run(routes.plugin_lifecycle("acme-lifecycle", object()))
    assert result.status == "available"
    assert result.release is not None
    assert result.installation is not None
    assert result.activation is not None
    assert result.grant is not None
    assert result.runtime is not None
