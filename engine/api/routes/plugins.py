# engine/api/routes/plugins.py
"""插件清单、租户授权与部署启停 API。

- `GET /api/plugins` 列发现到的全部清单,分别给部署可用性与本租户授权;
- `POST /api/plugins/{name}/enable|disable` 只改本租户授权,不碰共享运行时;
- `POST /api/instance/plugins/{name}/enable|disable` 由部署维护身份启停共享运行时;
- `GET /api/plugins/widgets` 只取部署可用且本租户已授权插件声明的卡片。

两层决定都持久化,重启后分别恢复。
"""

import asyncio
import logging
import mimetypes
from pathlib import PurePosixPath

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from packaging.version import Version

from engine.api.auth import (
    by_of,
    identity_of,
    require,
    require_deployment,
    workspace_access,
)
from engine.api.schemas import (
    BundleInstallDTO,
    BundlePlanDTO,
    MetricDTO,
    PluginBindingDTO,
    PluginDetailDTO,
    PluginDTO,
    PluginHealthCheckDTO,
    PluginLogDTO,
    PluginTestResultDTO,
    PluginLifecycleDTO,
    PluginWidgetDTO,
)
from engine.auth import audit
from engine.plugin_manager import bindings, enablement, lifecycle, tenancy
from engine.plugin_manager.bundle import BundleError
from engine.plugin_manager.registry import registry
from engine.api.routes.settings_scopes import list_scopes
from engine.shared.metrics import metrics

router = APIRouter()
logger = logging.getLogger(__name__)


def _requested_tenant(request: Request) -> str:
    """这次调用代表哪个租户。令牌声明的租户优先;两者冲突是越权,不是覆盖。"""
    return workspace_access(request) or ""


async def _plugin_dto(state, tenant: str, objects=None) -> PluginDTO:
    manifest = state.manifest
    if objects is None:
        objects = await lifecycle.load(tenant)
    lifecycle_model = lifecycle.snapshot(state, tenant, objects, registry)
    return PluginDTO(
        name=manifest.name,
        version=manifest.version,
        type=manifest.type.value,
        description=manifest.description,
        capabilities=manifest.capabilities,
        widgets=[w.to_dict() for w in manifest.ui_widgets],
        pages=[p.to_dict() for p in manifest.ui_pages],
        enabled=state.enabled,
        platform_available=state.platform_available,
        tenant_enabled=state.tenant_enabled,
        instances=state.instances,
        reason=state.reason,
        error=state.error,
        lifecycle=lifecycle_model,
        release=state.release or f"{manifest.name}@{manifest.version}",
        activation_id=state.activation_id,
    )


def _state_of(name: str, tenant: str = ""):
    for state in registry.states(tenant=tenant):
        if state.manifest.name == name:
            return state
    return None


@router.get("/api/plugins/catalog")
async def plugin_catalog(request: Request) -> dict:
    """远程目录的状态。离线档没有目录不是故障;不可达也不影响离线安装。"""
    require(request, "plugins.read")
    from engine.plugin_manager.catalog import catalog_status
    from engine.shared.config import config

    status = catalog_status(getattr(config.settings, "catalog_url", "") or "")
    return {**status, "install_source": "offline" if not status["reachable"] else "catalog+offline"}

@router.get("/api/plugins")
async def list_plugins(request: Request) -> list[PluginDTO]:
    """发现到的全部清单,含未启用的。

    两层决定分开给:`platform_available` 是部署级,`tenant_enabled` 是调用者所在
    租户的选择。前端一个开关只能表达一件事,所以这点必须由接口说清楚。
    """
    require(request, "plugins.read")
    tenant = _requested_tenant(request)
    objects = await lifecycle.load(tenant)
    return [
        await _plugin_dto(state, tenant, objects)
        for state in registry.states(tenant=tenant)
    ]


@router.get("/api/plugins/{name}/detail")
async def plugin_detail(name: str, request: Request) -> PluginDetailDTO:
    """一个详情的独立降级:配置或审计故障不吞掉基本生命周期。"""
    require(request, "plugins.read")
    tenant = _requested_tenant(request)
    _require_discovered(name)
    state = _state_of(name, tenant)
    plugin = await _plugin_dto(state, tenant)
    scopes = []
    configuration_error = ""
    try:
        declared = await list_scopes(request)
        scopes = [scope.model_dump() for scope in declared if scope.owner == name]
    except HTTPException as exc:
        configuration_error = f"配置读取不可用({exc.status_code}):{exc.detail}"
    except Exception:  # noqa: BLE001 - 配置子系统不拖垮详情
        logger.warning("插件 %s 的配置详情读取失败", name, exc_info=True)
        configuration_error = "配置接口暂时不可用,插件生命周期仍可查看"
    logs = []
    logs_error = ""
    try:
        require(request, "audit.read")
        entries = await audit.latest(tenant=tenant, limit=100)
        logs = [
            PluginLogDTO(**entry)
            for entry in entries
            if entry.get("target") == name
        ]
    except HTTPException as exc:
        logs_error = f"日志读取不可用({exc.status_code}):{exc.detail}"
    except Exception:  # noqa: BLE001 - 审计子系统不拖垮详情
        logger.warning("插件 %s 的审计详情读取失败", name, exc_info=True)
        logs_error = "审计接口暂时不可用,插件生命周期仍可查看"
    bundle = None
    bundle_error = ""
    if state.manifest.type.value == "bundle":
        try:
            bundle = BundlePlanDTO(**registry.releases.plan(state.release))
        except Exception as exc:  # noqa: BLE001 - Bundle 展示独立降级
            bundle_error = str(exc)
    releases = sorted(
        (
            release
            for release, record in registry.releases.records.items()
            if record.manifest.name == name
        ),
        key=lambda release: Version(registry.releases.records[release].manifest.version),
        reverse=True,
    )
    return PluginDetailDTO(
        plugin=plugin,
        scopes=scopes,
        configuration_error=configuration_error,
        logs=logs,
        logs_error=logs_error,
        bundle=bundle,
        bundle_error=bundle_error,
        releases=releases or [state.release],
    )


@router.post("/api/plugins/{name}/test")
async def test_plugin(name: str, request: Request) -> PluginTestResultDTO:
    require(request, "plugins.write")
    tenant = _requested_tenant(request)
    _require_discovered(name)
    state = _state_of(name, tenant)
    checks = []
    for key in state.instances:
        instance = registry.get(key)
        if instance is None:
            checks.append(PluginHealthCheckDTO(instance=key, ok=False, error="实例不存在"))
            continue
        try:
            healthy = await asyncio.wait_for(instance.health_check(), timeout=5.0)
            checks.append(PluginHealthCheckDTO(instance=key, ok=bool(healthy), error="" if healthy else "health_check 返回 false"))
        except Exception as exc:  # noqa: BLE001 - 当前实例失败如实返回
            checks.append(PluginHealthCheckDTO(instance=key, ok=False, error=str(exc)[:240]))
    result = PluginTestResultDTO(ok=bool(checks) and all(check.ok for check in checks), checks=checks)
    await audit.record(
        "plugin.test",
        identity=identity_of(request),
        target=name,
        detail={"ok": result.ok, "checks": [check.model_dump() for check in checks]},
    )
    return result


@router.put("/api/plugins/{name}/binding")
async def bind_plugin(name: str, body: PluginBindingDTO, request: Request) -> PluginDetailDTO:
    require_deployment(request, "plugins.deployment.write")
    _require_discovered(name)
    previous = {
        key: getattr(registry.get(key), "binding", "")
        for state in registry.states()
        if state.manifest.name == name
        for key in state.instances
    }
    if not previous:
        raise HTTPException(status_code=409, detail=f"{name} 没有可绑定的运行实例")
    try:
        registry.set_binding(name, body.binding)
        await bindings.save(name, body.binding, by=by_of(request, ""))
    except Exception as exc:  # noqa: BLE001 - 持久化失败恢复原目标
        for key, binding in previous.items():
            instance = registry.get(key)
            if instance is not None:
                instance.binding = binding
        raise HTTPException(status_code=503, detail="资源绑定保存失败,已恢复原目标") from exc
    await lifecycle.reconcile(registry, by=by_of(request, ""))
    await audit.record(
        "plugin.bind",
        identity=identity_of(request),
        target=name,
        detail={"binding": body.binding},
    )
    return await plugin_detail(name, request)


@router.get("/api/plugins/bundles")
async def list_bundles(request: Request) -> list[BundlePlanDTO]:
    """只列根能力包;子插件通过同一棵树展开。"""
    require(request, "plugins.read")
    return [BundlePlanDTO(**plan) for plan in registry.releases.plans()]


@router.post("/api/plugins/bundles/install")
async def install_bundle(body: BundleInstallDTO, request: Request) -> BundlePlanDTO:
    """全图校验成功后安装并激活;任何声明错误都在副作用前拒绝。"""
    require_deployment(request, "plugins.deployment.write")
    try:
        plan = registry.releases.install(body.release)
    except BundleError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": exc.code, "release": exc.release, "message": str(exc)},
        ) from exc
    await lifecycle.reconcile(registry, by=by_of(request, ""))
    return BundlePlanDTO(**plan)


@router.get("/api/plugins/{name}/lifecycle")
async def plugin_lifecycle(name: str, request: Request) -> PluginLifecycleDTO:
    """卡片与详情共用的六类对象;只读,不在请求中补写快照。"""

    require(request, "plugins.read")
    tenant = _requested_tenant(request)
    _require_discovered(name)
    state = _state_of(name, tenant)
    objects = await lifecycle.load(tenant)
    return PluginLifecycleDTO(**lifecycle.snapshot(state, tenant, objects, registry))


@router.get("/api/plugins/widgets")
async def list_widgets(
    request: Request, slot: str = Query("issue-board.bento")
) -> list[PluginWidgetDTO]:
    require(request, "plugins.read")
    tenant = _requested_tenant(request)
    widgets: list[dict] = []
    for state in registry.states(tenant=tenant):
        if not state.enabled:
            continue
        for w in state.manifest.ui_widgets:
            if w.slot != slot:
                continue
            entry = w.to_dict()
            entry["plugin"] = state.manifest.name
            # 实时值:metric 条目声明 metric.name 时以收集器当前值填充
            for metric in entry.get("metrics", []):
                ref = metric.get("metric")
                if isinstance(ref, dict) and ref.get("name"):
                    metric["value"] = metrics.sum_metric(
                        ref["name"], ref.get("labels")
                    )
            widgets.append(entry)
    # 多张卡片的只读取数并发执行;一个 1 秒超时不会逐张累加卡住整页。
    await asyncio.gather(*(_read_widget_source(entry, tenant) for entry in widgets))
    return [PluginWidgetDTO(**entry) for entry in widgets]


SOURCE_TIMEOUT_S = 1.0


async def _read_widget_source(entry: dict, tenant: str) -> None:
    """用一次只读能力刷新声明值;失败退回声明并明确标记过期。"""
    source = entry.get("source")
    if not source:
        return
    capability = str(source.get("capability") or "")
    args = source.get("args") or {}
    entry["source_state"] = "fresh"
    entry["source_message"] = ""
    entry["stale"] = False
    if not capability.endswith(".read") or not isinstance(args, dict):
        entry.update(source_state="error", source_message="取数失败", stale=True)
        return
    try:
        result = await asyncio.wait_for(
            registry.run_capability(
                capability, args, tenant=tenant, binding=""
            ),
            timeout=SOURCE_TIMEOUT_S,
        )
        if not isinstance(result, dict):
            raise TypeError("widget source 必须返回对象")
        recognized = False
        if isinstance(result.get("metrics"), list):
            entry["metrics"] = result["metrics"]
            recognized = True
        if isinstance(result.get("items"), list):
            entry["items"] = result["items"]
            recognized = True
        if "value" in result and entry.get("metrics"):
            entry["metrics"][0]["value"] = result["value"]
            recognized = True
        if not recognized:
            raise ValueError("widget source 没有返回 metrics/items/value")
    except asyncio.TimeoutError:
        entry.update(source_state="timeout", source_message="暂时取不到", stale=True)
        metrics.increment(
            "plugin_widget_source_timeouts_total", {"plugin": str(entry.get("plugin") or "")}
        )
    except LookupError:
        entry.update(source_state="unavailable", source_message="暂时取不到", stale=True)
        metrics.increment(
            "plugin_widget_source_errors_total",
            {"plugin": str(entry.get("plugin") or ""), "kind": "unavailable"},
        )
    except Exception:  # noqa: BLE001 - 只降级当前卡片
        entry.update(source_state="error", source_message="取数失败", stale=True)
        metrics.increment(
            "plugin_widget_source_errors_total",
            {"plugin": str(entry.get("plugin") or ""), "kind": "provider"},
        )


@router.get("/api/metrics")
async def list_metrics(prefix: str = Query("")) -> list[MetricDTO]:
    """指标快照(最新值序列),供插件页面经桥只读拉取。"""
    rows = metrics.snapshot(prefix=prefix or None)
    return [
        MetricDTO(name=m.name, labels=m.labels, value=m.value)
        for m in sorted(rows, key=lambda m: m.name)
    ]


@router.post("/api/plugins/{name}/enable")
async def enable_plugin(name: str, request: Request) -> PluginDTO:
    """给当前租户授权一个部署已提供的插件。

    两层:平台没提供它就是 409(租户开不了平台关掉的东西);平台提供了,开的
    是这个租户的选择(`plugin_tenancy`),不写全局。
    """
    require(request, "plugins.write")
    tenant = _requested_tenant(request)
    _require_platform_offers(name)

    await _remember_tenant(name, True, tenant, by_of(request, ""))
    return await _plugin_dto(_state_of(name, tenant), tenant)


@router.post("/api/plugins/{name}/disable")
async def disable_plugin(name: str, request: Request) -> PluginDTO:
    require(request, "plugins.write")
    tenant = _requested_tenant(request)
    _require_discovered(name)
    await _remember_tenant(name, False, tenant, by_of(request, ""))
    return await _plugin_dto(_state_of(name, tenant), tenant)


@router.post("/api/instance/plugins/{name}/enable")
async def enable_deployment_plugin(name: str, request: Request) -> PluginDTO:
    """启用整个部署共享的运行时;不影响任何租户的授权决定。"""
    return await _set_deployment_plugin(name, True, request)


@router.post("/api/instance/plugins/{name}/disable")
async def disable_deployment_plugin(name: str, request: Request) -> PluginDTO:
    """停用整个部署共享的运行时;各租户授权原样保留。"""
    return await _set_deployment_plugin(name, False, request)


async def _set_deployment_plugin(name: str, enabled: bool, request: Request) -> PluginDTO:
    require_deployment(request, "plugins.deployment.write")
    _require_discovered(name)
    previous = registry.decisions()
    registry.set_decision(name, enabled)
    try:
        await enablement.save_decision(name, enabled, by=by_of(request, ""))
    except Exception as e:  # noqa: BLE001 - 没持久化就不能声称操作完成
        registry.set_decisions(previous)
        logger.warning("部署级插件启停决定没存下来(%s=%s)", name, enabled, exc_info=True)
        raise HTTPException(status_code=503, detail="部署级启停决定保存失败,运行时已保持原状") from e
    try:
        if enabled:
            await registry.enable(name)
        else:
            await registry.disable(name)
    except Exception as e:  # noqa: BLE001 - 状态接口会保留启动错误
        logger.error("部署级插件 %s 启停失败: %s", name, e, exc_info=True)
        raise HTTPException(status_code=500, detail=f"{name} 运行时启停失败:{e}") from e
    await lifecycle.reconcile(registry, by=by_of(request, ""))
    return await _plugin_dto(_state_of(name), "")


@router.post("/api/plugins/rescan")
async def rescan_plugins(request: Request) -> dict:
    """重扫插件目录:新出现的按决定启用,磁盘上没了的停用,已在跑且没变的不动。"""
    require_deployment(request, "plugins.deployment.write")
    outcome = registry.rescan()
    from engine.plugin_manager import bindings

    await bindings.apply(registry)
    # 重扫之后把新出现且该启用的实例启动起来
    for name in outcome["added"]:
        state = _state_of(name)
        if state is not None and state.enabled:
            await registry.enable(name)
    await lifecycle.reconcile(registry, by=by_of(request, ""))
    return outcome


def _require_discovered(name: str) -> None:
    if _state_of(name) is None:
        raise HTTPException(status_code=404, detail=f"没有发现插件:{name}")


def _require_platform_offers(name: str) -> None:
    """平台没提供这个插件时,租户点开它是配置错误,不是权限问题——409 说清楚。"""
    for state in registry.states():
        if state.manifest.name == name:
            if not state.platform_available:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"{name} 在这个部署里没有提供({state.reason});"
                        "租户只能在自己拿得到的插件里选,打开平台关掉的插件要改部署配置"
                    ),
                )
            return
    raise HTTPException(status_code=404, detail=f"没有发现插件:{name}")


async def _remember_tenant(name: str, enabled: bool, tenant: str, by: str) -> None:
    """先持久化租户授权,再让本次请求在进程里生效。"""
    try:
        await tenancy.save(tenant, name, enabled, by=by)
    except Exception as e:  # noqa: BLE001 - 没存下来就不能返回一个重启后失效的成功
        logger.warning("租户 %s 的插件授权没存下来(%s=%s)", tenant, name, enabled, exc_info=True)
        raise HTTPException(status_code=503, detail="租户插件授权保存失败,共享运行时未改变") from e
    registry.set_tenant_decisions(tenant, {name: enabled})
    await lifecycle.save(
        "grant", name, "granted" if enabled else "revoked", workspace=tenant, by=by
    )


@router.get("/api/plugins/{name}/ui/{file_path:path}")
async def plugin_ui_asset(name: str, file_path: str, request: Request) -> FileResponse:
    """服务插件自带 UI 资产;resolve 后必须仍位于插件 ui 目录内,越界与缺失一律 404。"""
    require(request, "plugins.read")
    plugin_dir = registry.plugin_dir(name)
    manifest = registry.manifest(name)
    if plugin_dir is None or manifest is None or not manifest.ui_pages:
        raise HTTPException(status_code=404, detail="Plugin UI not found")

    ui_root = (plugin_dir / "ui").resolve()
    # PurePosixPath 防止 Windows 盘符/反斜杠形态的路径逃逸
    candidate = (ui_root / PurePosixPath(file_path)).resolve()
    if not candidate.is_relative_to(ui_root):
        raise HTTPException(status_code=404, detail="Plugin UI not found")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Plugin UI not found")

    media_type = mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
    return FileResponse(candidate, media_type=media_type)
