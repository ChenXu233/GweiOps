# tests/test_integration/test_binding_constants.py
"""binding 常量、必需项与 blocked 账本。"""

from __future__ import annotations

import asyncio

import pytest

from engine.plugin_manager.base import PluginType
from engine.plugin_manager.manifest import BindingDecl, EffectDecl, Manifest, ManifestError
from engine.plugin_manager.registry import PluginRegistry


class _Provider:
    binding = "prod"
    tenant = ""

    def __init__(self):
        self.calls = []

    async def execute(self, task, args):
        self.calls.append((task, args))
        return {"handle": "one"}

    async def undo(self, task, args, handle):
        return {}

    async def window(self, effect, handle):
        from engine.change_unit.model import Window

        return Window(seconds=60)

    async def verify(self, effect, handle):
        return True, {}


class _Ledger:
    def __init__(self):
        self.rows = []

    async def append(self, unit):
        self.rows.append(unit.to_dict())

    async def latest(self, tenant="", limit=50):
        return list(reversed(self.rows))[:limit]

    async def find(self, idempotency_key):
        return next(
            (row for row in self.rows if row.get("idempotency_key") == idempotency_key),
            None,
        )


def _case(monkeypatch, args):
    provider = _Provider()
    manifest = Manifest(
        name="service-control",
        version="1.0.0",
        type=PluginType.ACTION,
        description="service",
        class_name="Provider",
        binding="prod",
        bindings={
            "prod": BindingDecl(
                constants={"project_dir": "/srv/app"}, required=("service",)
            )
        },
        capabilities=["service.restart"],
        effects={
            "service.restart": EffectDecl(
                capability="service.restart", execute_task="restart", undo_task="stop"
            )
        },
    )
    registry = PluginRegistry()
    registry.register(manifest, provider)
    ledger = _Ledger()

    from engine.shared.config import config
    from engine.workflows import pipeline

    monkeypatch.setattr(pipeline, "registry", registry)
    monkeypatch.setattr(pipeline, "create_ledger", lambda: ledger)
    monkeypatch.setattr(config.settings, "autonomous_capabilities", "")
    intent = {
        "version": 1,
        "summary": "restart",
        "evidence": [],
        "effects": [{"capability": "service.restart", "args": args}],
        "rationale": "test",
    }
    result = asyncio.run(
        pipeline._apply_effects_impl(intent, {"tenant_slug": "acme"}, "wf", binding="prod")
    )
    return result, ledger, provider


def test_missing_required_constant_is_a_blocked_unit_without_keyerror(monkeypatch):
    result, ledger, provider = _case(monkeypatch, {})
    assert result["applied"][0]["verdict"] == "blocked"
    assert "service" in result["applied"][0]["reason"]
    row = ledger.rows[0]
    assert row["verdict"] == "blocked"
    assert row["facts"]["missing_constants"] == ["service"]
    assert row["effect"]["args"]["project_dir"] == "/srv/app"
    assert provider.calls == []


def test_fixed_constants_override_intent_and_required_value_can_be_inferred(monkeypatch):
    result, ledger, _ = _case(
        monkeypatch, {"service": "api", "project_dir": "/tmp/not-the-target"}
    )
    row = ledger.rows[0]
    assert row["effect"]["args"] == {"service": "api", "project_dir": "/srv/app"}
    assert row["facts"].get("missing_constants") is None
    assert result["intent"]["summary"] == "restart"


def test_invalid_binding_declaration_is_rejected_at_load_time(tmp_path):
    path = tmp_path / "plugin.yaml"
    path.write_text(
        """name: invalid-binding
version: 1.0.0
type: action
description: invalid
class_name: Provider
bindings:
  prod:
    constants: []
    required: [service, service]
""",
        encoding="utf-8",
    )
    with pytest.raises(ManifestError, match="bindings"):
        Manifest.from_yaml(path)
