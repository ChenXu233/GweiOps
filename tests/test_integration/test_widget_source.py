# tests/test_integration/test_widget_source.py
"""卡片 source 只读回调与失败降级。"""

from __future__ import annotations

import asyncio

import pytest

from engine.plugin_manager.base import PluginBase, PluginType
from engine.plugin_manager.manifest import Manifest, ManifestError, UiWidget
from engine.plugin_manager.registry import PluginRegistry


class _Provider(PluginBase):
    def __init__(self, result=None, delay=0):
        self.result = result or {}
        self.delay = delay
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
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.result


def _registry(provider):
    manifest = Manifest(
        name="widget-source",
        version="1.0.0",
        type=PluginType.ACTION,
        description="widget",
        class_name="Provider",
        capabilities=["widget.read"],
        ui_widgets=[
            UiWidget(
                slot="issue-board.bento",
                title="实时卡片",
                metrics=[{"label": "实时", "value": 7}],
                source={"capability": "widget.read", "args": {}},
            )
        ],
    )
    registry = PluginRegistry()
    registry.register(manifest, provider)
    return registry


def _read(monkeypatch, registry):
    from engine.api.routes import plugins as routes

    monkeypatch.setattr(routes, "registry", registry)
    monkeypatch.setattr(routes, "require", lambda *args, **kwargs: None)
    monkeypatch.setattr(routes, "workspace_access", lambda _request: "acme")
    return asyncio.run(routes.list_widgets(object(), slot="issue-board.bento"))


def test_widget_reads_its_own_capability(monkeypatch):
    registry = _registry(_Provider({"value": 42}))
    result = _read(monkeypatch, registry)[0]
    assert result.metrics[0].value == 42
    assert result.source_state == "fresh"
    assert result.stale is False


def test_widget_timeout_keeps_declared_value_and_marks_stale(monkeypatch):
    registry = _registry(_Provider({"value": 99}, delay=1))
    from engine.api.routes import plugins as routes

    monkeypatch.setattr(routes, "SOURCE_TIMEOUT_S", 0.01)
    result = _read(monkeypatch, registry)[0]
    assert result.metrics[0].value == 7
    assert result.source_state == "timeout"
    assert result.source_message == "暂时取不到"
    assert result.stale is True


def test_widget_source_rejects_non_read_or_foreign_capability(tmp_path):
    for capability, declared in (("widget.write", "widget.write"), ("widget.read", "other.read")):
        path = tmp_path / f"{capability}-{declared}.yaml"
        path.write_text(
            f"""name: invalid-widget
version: 1.0.0
type: action
description: invalid
class_name: Provider
capabilities: [{declared}]
ui:
  widgets:
    - slot: issue-board.bento
      kind: metric
      title: invalid
      source:
        capability: {capability}
        args: {{}}
""",
            encoding="utf-8",
        )
        with pytest.raises(ManifestError):
            Manifest.from_yaml(path)
