# tests/test_integration/test_workflow_definitions.py
"""声明式工作流的替换、固定版本恢复与投递去重。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from engine.agent.tools import ToolResult
from engine.plugin_manager.base import PluginType
from engine.plugin_manager.manifest import Manifest
from engine.workflows.definition import (
    WorkflowError,
    WorkflowRunStore,
    WorkflowRuntime,
    parse_definitions,
    select_definition,
)


class MemoryStore:
    def __init__(self):
        self.data = {}

    async def load(self):
        return self.data

    async def put(self, scope, values, by="", tenant=""):
        bucket = self.data.setdefault(tenant, {}).setdefault(scope, {})
        bucket.update(values)
        return bucket


def manifest(name, version, *, tenant="", binding="", priority=0):
    return Manifest(
        name=name,
        version="1.0.0",
        type=PluginType.AGENT,
        description="workflow",
        class_name="Workflow",
        tenant=tenant,
        binding=binding,
        workflows={
            "github-issue": {
                "version": version,
                "triggers": ["issue.triage"],
                "priority": priority,
                "steps": [
                    {"id": "triage", "capability": "issue.llm_analysis"},
                    {"id": "reply", "capability": "issue.reply"},
                ],
            }
        },
    )


class Registry:
    def __init__(self, manifests):
        self.manifests = manifests

    def states(self, tenant=""):
        return [SimpleNamespace(enabled=True, manifest=item) for item in self.manifests]


def test_different_plugin_name_replaces_issue_workflow_and_scope_is_exact():
    official = manifest("official", "1.0.0")
    replacement = manifest("completely-different", "2.0.0")
    selected = select_definition(
        parse_definitions(official) + parse_definitions(replacement),
        "issue.triage",
        "acme",
        "github",
    )
    assert selected.plugin == "completely-different"
    assert selected.version == "2.0.0"

    other_tenant = manifest("other", "9.0.0", tenant="beta")
    scoped = select_definition(
        parse_definitions(official) + parse_definitions(other_tenant),
        "issue.triage",
        "acme",
        "github",
    )
    assert scoped.plugin == "official"
    with pytest.raises(WorkflowError):
        select_definition(
            parse_definitions(official) + parse_definitions(manifest("tie", "1.0.0")),
            "issue.triage",
            "acme",
            "github",
        )


class Crash(BaseException):
    pass


def test_old_instance_recovers_with_snapshot_and_continuous_ledger():
    memory = MemoryStore()
    official = manifest("official", "1.0.0")
    calls = []

    async def crashing_executor(run, step, index, params):
        calls.append((run.definition.plugin, run.definition.version, step.id))
        if step.id == "reply":
            raise Crash()
        return ToolResult(True, data={"unit_id": "unit-1"})

    runtime = WorkflowRuntime(
        Registry([official]), WorkflowRunStore(memory), executor=crashing_executor
    )
    with pytest.raises(Crash):
        asyncio.run(
            runtime.dispatch(
                "issue.triage",
                {"issue": 1},
                tenant="acme",
                binding="github",
                delivery="delivery-1",
            )
        )
    stored = asyncio.run(runtime.store.get("acme", "delivery-1"))
    assert stored is None
    runs = asyncio.run(runtime.store.list("acme"))
    assert runs[0].current_step == 1
    assert runs[0].unit_ids == ["unit-1"]

    replacement = manifest("new-package", "2.0.0")

    async def recovered_executor(run, step, index, params):
        calls.append((run.definition.plugin, run.definition.version, step.id))
        assert run.definition.plugin == "official"
        assert run.definition.version == "1.0.0"
        return ToolResult(True, data={"unit_id": "unit-2"})

    recovered_runtime = WorkflowRuntime(
        Registry([replacement]), WorkflowRunStore(memory), executor=recovered_executor
    )
    recovered = asyncio.run(recovered_runtime.resume("acme", runs[0].id))
    assert recovered.status == "completed"
    assert recovered.definition.version == "1.0.0"
    assert recovered.unit_ids == ["unit-1", "unit-2"]
    assert calls == [("official", "1.0.0", "triage"), ("official", "1.0.0", "reply"), ("official", "1.0.0", "reply")]

    duplicate, handled = asyncio.run(
        recovered_runtime.dispatch(
            "issue.triage",
            {"issue": 1},
            tenant="acme",
            binding="github",
            delivery="delivery-1",
        )
    )
    assert handled is False
    assert duplicate.id == recovered.id
    assert len(calls) == 3


def test_workflow_definition_api_uses_current_workspace(monkeypatch):
    from engine.api.routes import workflows as routes

    runtime = WorkflowRuntime(
        Registry([manifest("official", "1.0.0")]),
        WorkflowRunStore(MemoryStore()),
        executor=lambda *args: None,
    )
    monkeypatch.setattr(routes, "runtime", runtime)
    monkeypatch.setattr(routes, "workspace_access", lambda _request: "acme")
    monkeypatch.setattr(routes, "require", lambda *args: None)
    result = asyncio.run(routes.definitions(object()))
    assert result.total == 1
    assert result.items[0].id == "github-issue"
    assert result.items[0].steps[0].capability == "issue.llm_analysis"
    assert asyncio.run(routes.runs(object())).total == 0


def test_webhook_reports_definition_version_without_static_plugin_names(monkeypatch):
    from engine.api.routes import webhook

    run = SimpleNamespace(
        id="run-1",
        status="completed",
        definition=SimpleNamespace(id="github-issue", version="2.0.0"),
    )

    class Runtime:
        def definitions(self, tenant):
            return [object()]

        async def dispatch(self, *args, **kwargs):
            return run, True

    monkeypatch.setattr(webhook, "workflow_runtime", Runtime())
    result = asyncio.run(
        webhook._declarative_first(
            "opened", {"tenant_slug": "acme", "source_adapter": "github"}, "d-1"
        )
    )
    assert result["status"] == "completed"
    assert result["definition"] == "github-issue"
    assert result["definition_version"] == "2.0.0"
