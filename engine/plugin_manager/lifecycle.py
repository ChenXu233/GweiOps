# engine/plugin_manager/lifecycle.py
"""插件生命周期对象:实例、工作区与资源绑定三层各有自己的事实。"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

from engine.shared.settings_store import create_settings_store

logger = logging.getLogger(__name__)
SCOPE = "plugin.lifecycle"
KINDS = ("release", "installation", "activation", "grant", "binding", "runtime")
WORKSPACE_KINDS = frozenset({"grant", "binding"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _key(kind: str, plugin: str, resource: str = "") -> str:
    suffix = f":{resource}" if kind == "binding" and resource else ""
    return f"{kind}:{plugin}{suffix}"


def _object(
    kind: str,
    plugin: str,
    state: str,
    *,
    workspace: str = "",
    resource: str = "",
    attributes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    scope = "resource" if kind == "binding" and workspace else "workspace" if workspace else "instance"
    return {
        "kind": kind,
        "plugin": plugin,
        "scope": scope,
        "workspace": workspace,
        "resource": resource,
        "state": state,
        "attributes": dict(attributes or {}),
        "updated_at": _now(),
    }


def _storage_tenant(obj: dict[str, Any]) -> str:
    return str(obj["workspace"]) if obj["kind"] in WORKSPACE_KINDS else ""


async def _write_many(objects: list[dict[str, Any]], *, by: str = "system") -> None:
    if not objects:
        return
    from engine.db.engine import reset_tenant, use_tenant

    grouped: dict[str, dict[str, str]] = {}
    for obj in objects:
        tenant = _storage_tenant(obj)
        key = _key(str(obj["kind"]), str(obj["plugin"]), str(obj.get("resource") or ""))
        grouped.setdefault(tenant, {})[key] = json.dumps(
            obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
    token = use_tenant("*")
    try:
        store = create_settings_store()
        for tenant, values in grouped.items():
            await store.put(SCOPE, values, by=by, tenant=tenant)
    finally:
        reset_tenant(token)


async def save(
    kind: str,
    plugin: str,
    state: str,
    *,
    workspace: str = "",
    resource: str = "",
    attributes: dict[str, Any] | None = None,
    by: str = "system",
) -> dict[str, Any]:
    """持久化一个对象;资源绑定必须同时带工作区与目标名。"""
    if kind not in KINDS:
        raise ValueError(f"未知生命周期对象:{kind}")
    if kind == "binding" and (not workspace or not resource):
        raise ValueError("binding 必须同时声明 workspace 与 resource")
    if kind not in WORKSPACE_KINDS and (workspace or resource):
        raise ValueError(f"{kind} 是实例级对象,不能声明 workspace/resource")
    obj = _object(
        kind, plugin, state, workspace=workspace, resource=resource, attributes=attributes
    )
    await _write_many([obj], by=by)
    return obj


async def load(workspace: str = "") -> list[dict[str, Any]] | None:
    """只读当前工作区与实例级对象;存储不可用时返回 None,不伪装成空。"""
    from engine.db.engine import reset_tenant, use_tenant

    token = use_tenant("*")
    try:
        stored = await create_settings_store().load()
    except Exception:  # noqa: BLE001 - 调用方使用实时状态并标明未持久化
        logger.warning("读不到插件生命周期对象", exc_info=True)
        return None
    finally:
        reset_tenant(token)

    out: list[dict[str, Any]] = []
    for tenant in ("", workspace):
        values = stored.get(tenant, {}).get(SCOPE, {})
        for raw in values.values():
            try:
                obj = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if not isinstance(obj, dict) or obj.get("kind") not in KINDS:
                continue
            if obj.get("workspace") not in ("", workspace):
                continue
            out.append(obj)
    return out


def _digest(manifest) -> str:
    raw = json.dumps(asdict(manifest), ensure_ascii=False, sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _identity(state) -> str:
    return state.release or state.manifest.name


def live_bindings(state, plugin_registry) -> list[dict[str, Any]]:
    """注册实例声明的 binding;目标只从实例/清单读,不由核心猜。"""
    out: list[dict[str, Any]] = []
    for key in state.instances:
        instance = plugin_registry.get(key)
        workspace = str(
            getattr(instance, "tenant", "") or state.manifest.tenant or ""
        )
        resource = str(
            getattr(instance, "binding", "") or state.manifest.binding or ""
        )
        if not workspace and not resource:
            continue
        out.append(
            _object(
                "binding",
                _identity(state),
                "bound",
                workspace=workspace,
                resource=resource,
                attributes={"instance": key},
            )
        )
    return out


def _runtime_object(state) -> dict[str, Any]:
    status = "error" if state.error else "ready" if state.enabled else "inactive"
    return _object(
        "runtime",
        _identity(state),
        status,
        attributes={
            "error": state.error,
            "reason": state.reason,
            "instances": list(state.instances),
            "activation_id": state.activation_id,
            "activation_ids": list(state.activation_ids),
        },
    )


async def reconcile(plugin_registry, *, by: str = "system") -> None:
    """启动、重扫与启停后落一份事实快照;不在 GET 请求里补写。"""
    from engine.plugin_manager import tenancy

    objects: list[dict[str, Any]] = []
    for state in plugin_registry.states():
        name = _identity(state)
        objects.extend(
            [
                _object(
                    "release",
                    name,
                    "published",
                    attributes={"version": state.manifest.version, "digest": _digest(state.manifest)},
                ),
                _object("installation", name, "installed"),
                _object(
                    "activation",
                    name,
                    "active" if state.platform_available else "inactive",
                    attributes={
                        "reason": state.reason,
                        "activation_id": state.activation_id,
                        "activation_ids": list(state.activation_ids),
                    },
                ),
                _runtime_object(state),
            ]
        )
        objects.extend(live_bindings(state, plugin_registry))
    for row in await tenancy.all_rows():
        objects.append(
            _object(
                "grant",
                row.plugin,
                "granted" if row.enabled else "revoked",
                workspace=row.tenant,
                attributes={"updated_by": row.updated_by, "decision_updated_at": row.updated_at},
            )
        )
    await _write_many(objects, by=by)


def _stored(
    objects: list[dict[str, Any]] | None, kind: str, name: str, workspace: str | None = None
) -> dict[str, Any] | None:
    if objects is None:
        return None
    matches = [
        obj for obj in objects if obj.get("kind") == kind and obj.get("plugin") == name
    ]
    if workspace is not None:
        exact = next((obj for obj in matches if obj.get("workspace") == workspace), None)
        if exact is not None:
            return exact
    return matches[0] if matches else None


def _fallback(kind: str, name: str, state: str, workspace: str = "", attributes=None):
    obj = _object(kind, name, state, workspace=workspace, attributes=attributes)
    obj["updated_at"] = ""
    obj["attributes"]["persisted"] = False
    return obj


def snapshot(
    state,
    workspace: str,
    objects: list[dict[str, Any]] | None,
    plugin_registry,
) -> dict[str, Any]:
    """持久化对象 + 当前注册表/配置 = 卡片与详情共用的只读状态。"""
    from engine.shared.config import config

    name = _identity(state)
    release = _stored(objects, "release", name)
    installation = _stored(objects, "installation", name)
    activation = _stored(objects, "activation", name)
    grant = _stored(objects, "grant", name, workspace)
    runtime = _stored(objects, "runtime", name)
    persisted = objects is not None

    if release is None:
        release = _fallback(
            "release", name, "published",
            attributes={"version": state.manifest.version, "digest": _digest(state.manifest)},
        )
    if installation is None:
        installation = _fallback("installation", name, "installed" if not persisted else "missing")
    installation = {**installation, "attributes": dict(installation.get("attributes") or {})}
    missing: list[str] = []
    for scope in config.list_scopes():
        if scope.owner == state.manifest.name:
            missing.extend(f"{scope.name}.{key}" for key in config.validate_scope(scope.name, workspace))
    installation["attributes"]["configured"] = not missing
    installation["attributes"]["missing"] = missing

    if activation is None:
        activation = _fallback("activation", name, "active" if state.platform_available else "inactive")
    activation = {
        **activation,
        "state": "active" if state.platform_available else "inactive",
        "attributes": {**(activation.get("attributes") or {}), "reason": state.reason},
    }
    if grant is None:
        grant = _fallback("grant", name, "granted" if state.tenant_enabled else "revoked", workspace)
    grant = {**grant, "state": "granted" if state.tenant_enabled else "revoked"}

    recorded_runtime_state = str(runtime.get("state") or "") if runtime else ""
    live_runtime = _runtime_object(state)
    if runtime is None:
        runtime = live_runtime
    else:
        runtime = {
            **runtime,
            "state": live_runtime["state"],
            "attributes": live_runtime["attributes"],
        }

    bindings = {
        (str(obj.get("workspace") or ""), str(obj.get("resource") or "")): obj
        for obj in objects or []
        if obj.get("kind") == "binding" and obj.get("plugin") == name
    }
    for obj in live_bindings(state, plugin_registry):
        bindings[(obj["workspace"], obj["resource"])] = obj

    blocking: list[str] = []
    if installation["state"] != "installed":
        blocking.append("插件尚未安装")
    if missing:
        blocking.append("缺少配置:" + ", ".join(missing))
    if not state.platform_available:
        blocking.append("等待实例管理员提供插件")
    if not state.tenant_enabled:
        blocking.append("当前工作区未授权")
    if any(obj.get("state") != "bound" for obj in bindings.values()):
        blocking.append("资源目标尚未绑定")
    if state.error:
        blocking.append(state.error)

    if installation["state"] != "installed":
        status, next_action = "not_installed", "安装插件"
    elif missing:
        status, next_action = "needs_configuration", "补齐必需配置"
    elif not state.platform_available:
        status, next_action = "degraded", "等待实例管理员启用"
    elif not state.tenant_enabled:
        status, next_action = "needs_grant", "授权当前工作区"
    elif any(obj.get("state") != "bound" for obj in bindings.values()):
        status, next_action = "needs_binding", "选择资源目标"
    elif state.error:
        status, next_action = "error", "查看运行错误"
    elif recorded_runtime_state == "degraded":
        status, next_action = "degraded", "查看降级原因"
    elif live_runtime["state"] != "ready":
        status, next_action = "degraded", "检查运行时"
    else:
        status, next_action = "available", ""
    return {
        "release": release,
        "installation": installation,
        "activation": activation,
        "grant": grant,
        "bindings": sorted(bindings.values(), key=lambda obj: (obj["workspace"], obj["resource"])),
        "runtime": runtime,
        "status": status,
        "blocking_issues": blocking,
        "next_action": next_action,
    }


__all__ = ["KINDS", "SCOPE", "live_bindings", "load", "reconcile", "save", "snapshot"]
