# engine/workflows/definition.py
"""声明式 WorkflowDefinition、固定版本实例与可恢复游标。"""

from __future__ import annotations

import asyncio
import json
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from packaging.version import InvalidVersion, Version

from engine.agent.tools import ToolCall, ToolResult, run_tool
from engine.change_unit import create_ledger
from engine.plugin_manager.manifest import Manifest
from engine.shared.settings_store import create_settings_store

RUN_SCOPE = "workflow-runs"
DELIVERY_SCOPE = "workflow-deliveries"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class WorkflowError(ValueError):
    pass


@dataclass(frozen=True)
class WorkflowStep:
    id: str
    capability: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class WorkflowDefinition:
    id: str
    version: str
    triggers: tuple[str, ...]
    steps: tuple[WorkflowStep, ...]
    tenant: str = ""
    binding: str = ""
    priority: int = 0
    plugin: str = ""
    plugin_version: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["triggers"] = list(self.triggers)
        data["steps"] = [asdict(step) for step in self.steps]
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "WorkflowDefinition":
        data = dict(raw)
        data["triggers"] = tuple(data.get("triggers") or ())
        data["steps"] = tuple(WorkflowStep(**step) for step in data.get("steps") or ())
        return cls(**data)


def parse_definitions(manifest: Manifest) -> list[WorkflowDefinition]:
    raw = manifest.workflows
    if not raw:
        return []
    if not isinstance(raw, dict):
        raise WorkflowError(f"{manifest.name}: workflows 必须是映射")
    definitions = []
    for workflow_id, spec in raw.items():
        if not isinstance(spec, dict):
            raise WorkflowError(f"{manifest.name}: workflow {workflow_id} 必须是映射")
        version = str(spec.get("version") or manifest.version)
        try:
            Version(version)
        except InvalidVersion as exc:
            raise WorkflowError(f"{manifest.name}: workflow {workflow_id} 版本非法") from exc
        triggers = spec.get("triggers") or []
        steps = spec.get("steps") or []
        if not isinstance(triggers, list) or not all(isinstance(item, str) and item for item in triggers):
            raise WorkflowError(f"{manifest.name}: workflow {workflow_id} triggers 必须是非空字符串列表")
        if not triggers or not isinstance(steps, list) or not steps:
            raise WorkflowError(f"{manifest.name}: workflow {workflow_id} 至少一个 trigger 和 step")
        parsed_steps = []
        seen = set()
        for index, item in enumerate(steps):
            if not isinstance(item, dict):
                raise WorkflowError(f"{manifest.name}: workflow {workflow_id} step 必须是映射")
            step_id = str(item.get("id") or f"step-{index + 1}")
            capability = str(item.get("capability") or "").strip()
            args = item.get("args") or {}
            if not capability or step_id in seen or not isinstance(args, dict):
                raise WorkflowError(f"{manifest.name}: workflow {workflow_id} step 声明非法")
            seen.add(step_id)
            parsed_steps.append(WorkflowStep(step_id, capability, dict(args)))
        definitions.append(
            WorkflowDefinition(
                id=str(workflow_id),
                version=version,
                triggers=tuple(triggers),
                steps=tuple(parsed_steps),
                tenant=str(spec.get("tenant") or manifest.tenant or ""),
                binding=str(spec.get("binding") or manifest.binding or ""),
                priority=int(spec.get("priority") or 0),
                plugin=manifest.name,
                plugin_version=manifest.version,
            )
        )
    return definitions


def select_definition(
    definitions: list[WorkflowDefinition], event: str, tenant: str, binding: str
) -> WorkflowDefinition | None:
    candidates = [
        definition
        for definition in definitions
        if event in definition.triggers
        and (not definition.tenant or definition.tenant == tenant)
        and (not definition.binding or definition.binding == binding)
    ]
    if not candidates:
        return None
    best_version = max(Version(definition.version) for definition in candidates)
    candidates = [item for item in candidates if Version(item.version) == best_version]
    best_priority = max(item.priority for item in candidates)
    candidates = [item for item in candidates if item.priority == best_priority]
    if len(candidates) != 1:
        raise WorkflowError(
            f"事件 {event} 在同版本同优先级有多个 WorkflowDefinition,拒绝按插件名猜"
        )
    return candidates[0]


@dataclass
class WorkflowRun:
    id: str
    tenant: str
    binding: str
    delivery: str
    payload: dict[str, Any]
    definition: WorkflowDefinition
    status: str = "planned"
    context: dict[str, Any] = field(default_factory=dict)
    current_step: int = 0
    unit_ids: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)

    def event(self, kind: str, detail: dict[str, Any] | None = None) -> None:
        self.events.append({"at": _now(), "kind": kind, "detail": dict(detail or {})})
        self.updated_at = _now()

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["definition"] = self.definition.to_dict()
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "WorkflowRun":
        data = dict(raw)
        data["definition"] = WorkflowDefinition.from_dict(data["definition"])
        return cls(**data)


class WorkflowRunStore:
    def __init__(self, store: Any = None):
        self.store = store or create_settings_store()

    async def save(self, run: WorkflowRun) -> None:
        await self.store.put(
            RUN_SCOPE,
            {run.id: json.dumps(run.to_dict(), ensure_ascii=False, sort_keys=True)},
            by="workflow",
            tenant=run.tenant,
        )

    async def get(self, tenant: str, run_id: str) -> WorkflowRun | None:
        data = await self.store.load()
        raw = (data.get(tenant) or {}).get(RUN_SCOPE, {}).get(run_id)
        return WorkflowRun.from_dict(json.loads(raw)) if raw else None

    async def list(self, tenant: str) -> list[WorkflowRun]:
        data = await self.store.load()
        rows = (data.get(tenant) or {}).get(RUN_SCOPE, {})
        return sorted(
            [WorkflowRun.from_dict(json.loads(raw)) for raw in rows.values()],
            key=lambda run: run.created_at,
            reverse=True,
        )

    async def delivery(self, tenant: str, delivery: str) -> str:
        data = await self.store.load()
        return str((data.get(tenant) or {}).get(DELIVERY_SCOPE, {}).get(delivery) or "")

    async def save_delivery(self, tenant: str, delivery: str, run_id: str) -> None:
        await self.store.put(
            DELIVERY_SCOPE, {delivery: run_id}, by="workflow", tenant=tenant
        )


class WorkflowRuntime:
    def __init__(self, registry: Any, store: WorkflowRunStore | None = None, executor: Any = None):
        self.registry = registry
        self.store = store or WorkflowRunStore()
        self.executor = executor
        self._locks: dict[str, asyncio.Lock] = {}

    def definitions(self, tenant: str = "") -> list[WorkflowDefinition]:
        out = []
        for state in self.registry.states(tenant=tenant):
            if state.enabled:
                out.extend(parse_definitions(state.manifest))
        return out

    async def dispatch(
        self, event: str, payload: dict[str, Any], *, tenant: str, binding: str, delivery: str
    ) -> tuple[WorkflowRun | None, bool]:
        lock = self._locks.setdefault(f"{tenant}:{delivery}", asyncio.Lock())
        async with lock:
            existing = await self.store.delivery(tenant, delivery)
            if existing:
                return await self.store.get(tenant, existing), False
            definition = select_definition(self.definitions(tenant), event, tenant, binding)
            if definition is None:
                return None, False
            run = WorkflowRun(
                id=secrets.token_urlsafe(12),
                tenant=tenant,
                binding=binding,
                delivery=delivery,
                payload=dict(payload),
                definition=definition,
            )
            run.event(
                "workflow.created",
                {
                    "definition": definition.id,
                    "version": definition.version,
                    "plugin": definition.plugin,
                    "plugin_version": definition.plugin_version,
                },
            )
            await self.store.save(run)
            await self.store.save_delivery(tenant, delivery, run.id)
        await self.execute(run)
        return run, True

    async def _execute_step(self, run: WorkflowRun, step: WorkflowStep, index: int) -> ToolResult:
        params = {**run.payload, **step.args, "workflow_context": dict(run.context)}
        if self.executor is not None:
            return await self.executor(run, step, index, params)
        return await run_tool(
            ToolCall(step.capability, params),
            registry=self.registry,
            ledger=create_ledger(),
            tenant=run.tenant,
            binding=run.binding,
            idem_base=f"workflow:{run.id}",
            index=index,
            summary=f"Workflow {run.definition.id}@{run.definition.version}:{step.id}",
            actor="workflow",
        )

    async def execute(self, run: WorkflowRun) -> WorkflowRun:
        if run.status in ("completed", "failed"):
            return run
        run.status = "running"
        run.event("workflow.started", {"resume_from": run.current_step})
        await self.store.save(run)
        for index in range(run.current_step, len(run.definition.steps)):
            step = run.definition.steps[index]
            run.current_step = index
            run.event("step.started", {"step": step.id, "capability": step.capability})
            await self.store.save(run)
            try:
                result = await self._execute_step(run, step, index)
            except Exception as exc:  # noqa: BLE001 - 失败落状态;进程崩溃由持久化游标恢复
                run.status = "failed"
                run.event("step.failed", {"step": step.id, "error": f"{type(exc).__name__}: {exc}"})
                await self.store.save(run)
                return run
            unit_id = str(result.data.get("unit_id") or "")
            if unit_id and unit_id not in run.unit_ids:
                run.unit_ids.append(unit_id)
            run.context[step.id] = dict(result.data)
            run.event(
                "step.finished",
                {
                    "step": step.id,
                    "ok": result.ok,
                    "verdict": result.verdict,
                    "reason": result.reason,
                    "unit_id": unit_id,
                },
            )
            if not result.ok:
                run.status = "waiting_human" if result.verdict in ("blocked", "unknown") else "failed"
                await self.store.save(run)
                return run
            run.current_step = index + 1
            await self.store.save(run)
        run.status = "completed"
        run.event("workflow.completed", {"unit_ids": run.unit_ids})
        await self.store.save(run)
        return run

    async def resume(self, tenant: str, run_id: str) -> WorkflowRun | None:
        run = await self.store.get(tenant, run_id)
        if run is None:
            return None
        return await self.execute(run)


__all__ = [
    "WorkflowDefinition",
    "WorkflowError",
    "WorkflowRun",
    "WorkflowRunStore",
    "WorkflowRuntime",
    "WorkflowStep",
    "parse_definitions",
    "select_definition",
]
