# tests/test_integration/test_plugin_name_independence.py
"""提供者、来源与信号都不依赖官方插件名。"""

from __future__ import annotations

import asyncio
import textwrap
import uuid
from types import SimpleNamespace

from engine.agent.provider import build_agent
from engine.plugin_manager.base import PluginBase
from engine.plugin_manager.manifest import Manifest
from engine.plugin_manager.registry import PluginRegistry


class _Replacement(PluginBase):
    def __init__(self):
        self.tenant = ""
        self.binding = ""

    async def on_startup(self):
        pass

    async def on_shutdown(self):
        pass

    async def health_check(self):
        return True

    async def handle_event(self, event, data):
        return {"status": "replacement", "labels": ["custom"], "reply": "replacement"}

    async def execute_task(self, task, params):
        if task == "generate":
            return {"patches": [{"file_path": "replacement.py", "content": "pass"}]}
        return {"task": task}

    def build(self, **kwargs):
        return {"provider": "replacement", "kwargs": kwargs}


def _registry_with_replacement(tmp_path) -> tuple[PluginRegistry, _Replacement]:
    path = tmp_path / "plugin.yaml"
    path.write_text(
        textwrap.dedent(
            """
            name: acme-capabilities
            version: 1.0.0
            type: action
            description: replacement
            class_name: Replacement
            capabilities:
              - issue.llm_analysis
              - patch.generate
              - console.chat
            tasks:
              issue.llm_analysis: analyze
              patch.generate: generate
              console.chat: chat
            """
        ).strip(),
        encoding="utf-8",
    )
    registry = PluginRegistry()
    instance = _Replacement()
    registry.register(Manifest.from_yaml(path), instance)
    return registry, instance


def test_sensor_fixer_and_console_are_replaced_by_capability_not_name(tmp_path, monkeypatch):
    registry, instance = _registry_with_replacement(tmp_path)
    from engine.shared import runtime

    monkeypatch.setattr(runtime, "_registry", lambda: registry)
    assert runtime.get_sensor(tenant="acme") is instance
    assert runtime.get_fixer(tenant="acme") is instance

    from engine.workflows.pipeline import _analyze_via_sensor

    analyzed = asyncio.run(
        _analyze_via_sensor(
            {"tenant_slug": "acme", "title": "替换", "body": "不需要官方插件名"}
        )
    )
    assert analyzed["status"] == "replacement"
    patches = asyncio.run(registry.run_capability("patch.generate", {}, tenant="acme"))
    assert patches["patches"][0]["file_path"] == "replacement.py"
    agent = build_agent(session=object(), registry=registry)
    assert agent["provider"] == "replacement"


def test_issue_signal_keeps_its_actual_source():
    from engine.workflows.pipeline import signal_from_payload

    signal = signal_from_payload(
        {
            "source_adapter": "cnb",
            "repo_full_name": "acme/api",
            "issue_number": 7,
            "title": "来源",
            "body": "不转换成 GitHub",
            "source": "issue",
        }
    )
    assert signal["source"] == "cnb"
    assert signal["subject"] == "acme/api#7"


class _SourceAdapter:
    def __init__(self):
        self.source = "gitea"
        self.source_label = "Gitea"
        self.config_hint = "GITEA_WEBHOOK_SECRET"
        self.configured = False

    def webhook_configured(self):
        return self.configured


class _ScalarSession:
    def __init__(self):
        self._answers = iter([0, 0, "acme", 0, 0])

    async def scalar(self, _statement):
        return next(self._answers)


def test_a_new_source_flows_into_connection_api_and_onboarding(monkeypatch):
    from engine.api.routes import repos as repo_routes
    from engine.plugin_manager import registry
    from engine.projects.connect import known_source_catalog, known_sources
    from engine.projects.onboarding import onboarding_status

    adapter = _SourceAdapter()
    monkeypatch.setattr(registry, "webhook_adapters", lambda: [adapter])
    monkeypatch.setattr(repo_routes, "require", lambda *args, **kwargs: None)

    catalog = asyncio.run(known_source_catalog())
    assert asyncio.run(known_sources()) == ["gitea"]
    assert catalog == [
        {
            "source": "gitea",
            "label": "Gitea",
            "configured": False,
            "config_hint": "GITEA_WEBHOOK_SECRET",
        }
    ]
    listed = asyncio.run(repo_routes.list_sources(object()))
    assert [(item.source, item.label) for item in listed] == [("gitea", "Gitea")]

    pending = asyncio.run(
        onboarding_status(_ScalarSession(), uuid.uuid4(), settings=SimpleNamespace())
    )
    source_step = next(step for step in pending["steps"] if step["key"] == "source")
    assert source_step["done"] is False
    assert "Gitea" in source_step["next"]
    assert "GITEA_WEBHOOK_SECRET" in source_step["next"]

    adapter.configured = True
    ready = asyncio.run(
        onboarding_status(_ScalarSession(), uuid.uuid4(), settings=SimpleNamespace())
    )
    source_step = next(step for step in ready["steps"] if step["key"] == "source")
    assert source_step["done"] is True
    assert source_step["detail"] == "Gitea"
