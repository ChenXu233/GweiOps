# engine/api/routes/settings_scopes.py
"""插件声明的配置项 —— 要填什么、填了没有、哪些能看见。

**回显是字段自己的事**,不是接口一刀切:每个字段声明 `expose`(never / masked / always)
与 `read_scope`(read / operate)。没声明的默认 never——没写的就不出去。

值存在业务库,改了就生效,重启不丢。

改完配置会**推给插件**:进程外插件读不到核心的环境变量与库,值只能由核心送过去。
推失败不让这次写入失败(值已经存下了),但会如实写在错误里——插件手里是旧配置,
这件事不能悄悄过去。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, ValidationError

from engine.api.auth import actor_of, by_of, identity_of, require, workspace_access
from engine.shared.config import config, mask_value
from engine.shared.settings_store import create_settings_store

router = APIRouter()
logger = logging.getLogger(__name__)


class ScopeFieldDTO(BaseModel):
    """一个配置项。value 只在它自己允许回显、且调用方够得着的时候才出现。"""

    name: str
    required: bool = False
    expose: str = "never"
    read_scope: str = "read"
    set: bool = False
    value: str | None = None
    # 这个字段该填什么,给人看的一句话(来自模型字段的 description)
    description: str = ""
    # 值带换行(私钥):页面用多行输入,不然粘贴时换行会被吃掉
    multiline: bool = False


class ScopeDTO(BaseModel):
    name: str
    prefix: str = ""
    fields: list[ScopeFieldDTO]
    missing: list[str]
    owner: str = "system"


class ScopeValuesDTO(BaseModel):
    """要写进去的一组键值。字段名由声明决定,这里不预设。"""

    model_config = ConfigDict(extra="allow")

    values: dict[str, str] = {}


def _shown(spec, raw: str | None, caller_scope: str) -> str | None:
    """这个字段现在该不该把值给出去。"""
    if raw in (None, ""):
        return None
    if spec.expose == "never":
        return None
    if spec.read_scope == "operate" and caller_scope != "operate":
        return None
    return mask_value(str(raw)) if spec.expose == "masked" else str(raw)


@router.get("/api/settings/scopes")
async def list_scopes(request: Request) -> list[ScopeDTO]:
    require(request, "settings.read")
    actor = actor_of(request)
    caller_scope = actor.scope if actor else "operate"
    tenant = workspace_access(request) or ""
    out: list[ScopeDTO] = []
    for scope in config.list_scopes():
        values = config.get_scope_config(scope.name, tenant)
        fields = []
        for spec in config.field_specs(scope.name, tenant):
            raw = values.get(spec.name)
            fields.append(
                ScopeFieldDTO(
                    name=spec.name,
                    required=spec.required,
                    expose=spec.expose,
                    read_scope=spec.read_scope,
                    # 空串、None、0 都算"还没填":installation_id 这类整数字段默认就是 0,
                    # 用 not in (None, "") 会把默认值说成"已设置",页面上留空就成了陷阱
                    set=bool(raw),
                    multiline=spec.multiline,
                    value=_shown(spec, raw, caller_scope),
                    description=spec.description,
                )
            )
        out.append(
            ScopeDTO(
                name=scope.name,
                prefix=scope.prefix,
                fields=fields,
                missing=config.validate_scope(scope.name, tenant),
                owner=scope.owner,
            )
        )
    return out


# 校验失败时给人看的话:字段名 + 应该怎么填。pydantic 的英文原文留给日志,不甩给用户。
_REASON_TEXT = {
    "string_pattern_mismatch": "格式不对",
    "string_too_short": "太短了",
    "string_too_long": "太长了",
    "string_type": "需要是文本",
    "int_parsing": "需要是整数",
    "int_type": "需要是整数",
    "int_from_float": "需要是整数",
    "float_parsing": "需要是数字",
    "float_type": "需要是数字",
    "bool_parsing": "需要是 true 或 false",
    "literal_error": "只能填给定选项",
    "url_parsing": "不是合法网址",
    "missing": "必填",
}

# 这几类错误直接拿字段说明当答案,比"格式不对"有用得多。
_HINT_FIRST = {"string_pattern_mismatch", "url_parsing", "literal_error"}


def _explain(exc: ValidationError, scope_name: str, tenant: str) -> str:
    hints = {spec.name: spec.description for spec in config.field_specs(scope_name, tenant)}
    parts: list[str] = []
    for err in exc.errors():
        loc = [str(x) for x in (err.get("loc") or []) if x != "__root__"]
        field = ".".join(loc) or "配置"
        hint = hints.get(field, "")
        kind = str(err.get("type") or "")
        if kind in _HINT_FIRST and hint:
            reason = hint
        else:
            reason = _REASON_TEXT.get(kind) or "填的值不合法"
            if hint:
                reason = f"{reason}（{hint}）"
        parts.append(f"{field}：{reason}")
    return "；".join(parts) or "配置不合法"


@router.put("/api/settings/scopes/{scope_name}")
async def put_scope(scope_name: str, body: ScopeValuesDTO, request: Request) -> dict:
    require(request, "settings.write")
    if config.get_scope(scope_name) is None:
        raise HTTPException(status_code=404, detail=f"没有配置 scope: {scope_name}")
    values = {str(key): str(value) for key, value in body.values.items()}
    if not values:
        raise HTTPException(status_code=400, detail="没有要写入的值")

    tenant = workspace_access(request) or ""
    try:
        config.validate_values(scope_name, values, tenant)
    except ValidationError as exc:
        logger.info("settings scope %s rejected: %s", scope_name, exc)
        raise HTTPException(
            status_code=422, detail=_explain(exc, scope_name, tenant)
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    stored = await create_settings_store().put(
        scope_name, values, by=by_of(request, ""), tenant=tenant
    )
    merged = config.all_stored()
    merged.setdefault(tenant, {})[scope_name] = stored
    config.apply_stored(merged)

    from engine.auth import audit

    identity = identity_of(request)
    await audit.record(
        "settings.write",
        identity=identity,
        target=scope_name,
        # 只记键名,不记值:配的是密钥,审计不该把它抄一遍
        detail={"keys": sorted(stored), "tenant": tenant},
        ip=request.client.host if request.client else "",
    )

    return {
        "scope": scope_name,
        "set": sorted(stored),
        "missing": config.validate_scope(scope_name, tenant),
        "push_error": await _push_to_plugins(scope_name),
    }


async def _push_to_plugins(scope_name: str) -> str:
    """把改完的值推给声明了该 scope 的插件。返回失败说明(空 = 都推到了)。

    只推相关的插件:改一项配置不该让所有插件的连接都抖一下。插件没实现
    `configure` 就什么都不做——它自己读得到配置表。
    """
    from engine.plugin_manager.registry import registry

    try:
        failures = await registry.push_config(scope_name)
    except Exception as e:  # noqa: BLE001 - 值已经存下了,推失败只是它还没生效
        logger.warning("配置 %s 没推给插件: %s", scope_name, e, exc_info=True)
        return f"没推给插件:{e}"
    if not failures:
        return ""
    return ";".join(f"{name}: {reason}" for name, reason in sorted(failures.items()))


@router.delete("/api/settings/scopes/{scope_name}/{key}")
async def delete_value(scope_name: str, key: str, request: Request) -> dict:
    """删掉一个键。删掉的是租户覆盖值,读的时候落回公共值——不是落空。"""
    require(request, "settings.write")
    if config.get_scope(scope_name) is None:
        raise HTTPException(status_code=404, detail=f"没有配置 scope: {scope_name}")
    tenant = workspace_access(request) or ""

    removed = await create_settings_store().delete(scope_name, key, tenant=tenant)
    if not removed:
        raise HTTPException(
            status_code=404,
            detail=f"{scope_name} 上没有键: {key}"
            + (f"(租户 {tenant})" if tenant else "(公共)"),
        )
    config.forget(scope_name, key, tenant)

    return {
        "scope": scope_name,
        "removed": key,
        "set": sorted(config.stored(scope_name, tenant)),
        "missing": config.validate_scope(scope_name, tenant),
        # 删掉一个键也要推:远端把"键不存在"与"键未改"分得开,前提是全量下发
        "push_error": await _push_to_plugins(scope_name),
    }
