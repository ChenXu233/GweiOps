# engine/api/routes/mcp.py
"""MCP —— 出口的另一种写法。

沙箱里的 agent 用 HTTP 调出口;别人的 agent(Claude Code、Cursor、dsh)说的是 MCP。
两边要的是同一件事:这台机器能做什么、做一次会怎样。

所以这里不另开一套权限,也不另记一本账:`tools/list` 就是出口清单,`tools/call`
就是出口调用。谁在这里点一下,和沙箱里的 agent 点一下,过的是同一条闸门、落的是
同一行账。

**工具按密钥暴露**:`tools/list` 只列这把密钥够得着的工具,`tools/call` 也只放行
那些。密钥的权限集决定看得见什么,它自己的工具白名单再收窄一层。没配凭据的部署
不筛(单机自用);静态令牌按 read/operate 分,会话按角色算出来的权限分。

传输用 streamable HTTP(单端点、JSON-RPC 2.0):一个 URL 加一个令牌就能接上。不做
stdio 是因为身份与账本属于服务端——每个客户端各自起一个进程,账本就成了每个客户端的
私事,而不是这台机器的记录。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from engine.agent import ToolCall, run_tool, tool_specs
from engine.api.auth import actor_of, by_of, workspace_access
from engine.auth.keys import permission_for_tool, resource_allowed, tool_visible
from engine.change_unit import create_ledger
from engine.plugin_manager import registry
from engine.plugin_manager.bundle import CORE_VERSION
from engine.shared.config import config

router = APIRouter()
logger = logging.getLogger(__name__)

PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "gweiops", "version": CORE_VERSION}
INSTRUCTIONS = (
    "这是 GweiOps 的出口。tools/list 列出这台机器能做的事;"
    "tools/call 每调用一次都会走变更闸门:判定此刻能不能撤、执行、验证、记账。"
    "被拒绝时 reason 会写明原因,不要对同一个动作反复试。"
)


def _bindings_of(capability: str) -> tuple[str, ...]:
    """这个能力能在哪些资源上动手。清单说不出来就是空 —— 不拿资源拦人。"""
    probe = getattr(registry, "tool_bindings", None)
    if probe is None:
        return ()
    try:
        return tuple(probe(capability) or ())
    except Exception:  # noqa: BLE001 - 诊断不出资源不该让清单崩掉
        return ()


def _tools(actor: Any = None, binding: str = "") -> list[dict[str, Any]]:
    """出口清单翻译成 MCP 的工具清单,再按身份收窄。

    只有一份事实来源 —— `tool_specs`;按密钥暴露只是在这份清单上筛一遍,
    不另写一份清单。资源也一样:声明了资源白名单的凭据,只看得见够得着的目标
    上的工具(`binding` 非空时按那一个目标算)。
    """
    out: list[dict[str, Any]] = []
    for spec in tool_specs(registry):
        function = spec.get("function") or {}
        name = str(function.get("name") or "")
        if not name:
            continue
        reachable = _bindings_of(name)
        if not tool_visible(name, actor, lambda _n, r=reachable: r):
            continue
        if binding and reachable and binding not in reachable:
            continue
        out.append(
            {
                "name": name,
                "description": str(function.get("description") or name),
                "inputSchema": function.get("parameters")
                or {"type": "object", "properties": {}},
            }
        )
    return out


def _result(msg_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _text(payload: dict[str, Any], is_error: bool) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "isError": is_error,
    }


async def _call_tool(request: Request, name: str, arguments: Any) -> dict[str, Any]:
    """一次工具调用 = 一次出口调用。"""
    actor = actor_of(request)
    if not tool_visible(name, actor, _bindings_of):
        # 看不见的工具调不动:清单外的东西不该因为知道了名字就够得着
        need = permission_for_tool(name)
        return _text(
            {"ok": False, "reason": f"这把凭据没有 {need} 权限,调不动 {name}"}, True
        )

    args = dict(arguments or {})
    summary = str(args.pop("_summary", "") or "")
    incident_id = str(args.pop("_incident_id", "") or "")
    topic = str(args.pop("_topic", "") or "")
    binding = str(args.pop("_binding", "") or "") or config.settings.default_binding
    if not resource_allowed(binding, actor):
        # 不替它猜一个目标:绑错目标是配置错误,不是结论。但要说清楚该填什么。
        scoped = ", ".join(sorted(getattr(actor, "bindings", frozenset()) or frozenset()))
        reachable = _bindings_of(name)
        hint = (
            "带上 _binding: " + " 或 ".join(reachable)
            if reachable
            else "换一把资源覆盖到它的密钥"
        )
        return _text(
            {
                "ok": False,
                "reason": f"这把凭据只在 {scoped} 上有效,够不着 {binding};{hint}",
            },
            True,
        )
    # 工作区只从路径与凭据来:`_tenant` 这个工具参数以前能改查询范围,现在不收。
    args.pop("tenant", None)
    tenant = workspace_access(request) or ""

    is_effect = name in registry.declared_effects()
    # 只读身份调不动效果这一条已经由上面那次 tool_visible 判过(效果要 changes.execute,
    # 而它是写权限),不在这里再判一遍
    if not is_effect:
        # 只读能力自己不知道租户是谁:把身份上的租户交给它,查询范围才收得住。
        args["tenant"] = tenant

    result = await run_tool(
        ToolCall(name, args),
        registry=registry,
        ledger=create_ledger(),
        tenant=tenant,
        binding=binding,
        summary=summary,
        actor=by_of(request, ""),
        incident_id=incident_id,
        topic=topic,
    )
    return _text(result.to_dict(), not result.ok)


async def _handle(request: Request, message: Any) -> dict[str, Any] | None:
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(None, -32600, "不是 JSON-RPC 2.0 消息")

    method = str(message.get("method") or "")
    msg_id = message.get("id")
    params = message.get("params") or {}
    if not isinstance(params, dict):
        return _error(msg_id, -32602, "params 必须是对象")

    if method == "initialize":
        return _result(
            msg_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": INSTRUCTIONS,
            },
        )
    if method.startswith("notifications/"):
        return None
    if method == "ping":
        return _result(msg_id, {})
    if method == "tools/list":
        return _result(msg_id, {"tools": _tools(actor_of(request))})
    if method == "tools/call":
        name = str(params.get("name") or "")
        if not name:
            return _error(msg_id, -32602, "tools/call 缺 name")
        return _result(msg_id, await _call_tool(request, name, params.get("arguments")))

    return _error(msg_id, -32601, f"没有这个方法:{method}")


@router.post("/mcp")
async def mcp(request: Request):
    """单端点:请求是 JSON-RPC,响应也是(通知类消息返回 202)。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - 解析失败是客户端的事,不是 500
        return JSONResponse(_error(None, -32700, "请求体不是 JSON"), status_code=400)

    batch = isinstance(body, list)
    messages = body if batch else [body]
    replies: list[dict[str, Any]] = []
    for message in messages:
        reply = await _handle(request, message)
        if reply is not None:
            replies.append(reply)

    if not replies:
        return Response(status_code=202)
    return JSONResponse(replies if batch else replies[0])


@router.get("/mcp")
async def mcp_describe(request: Request) -> JSONResponse:
    """MCP 只有一条 POST 通道;GET 只用来告诉人"这里是什么"。"""
    actor = actor_of(request)
    return JSONResponse(
        {
            "transport": "streamable-http",
            "endpoint": "/mcp",
            "protocol_version": PROTOCOL_VERSION,
            "tools": [tool["name"] for tool in _tools(actor)],
            "resources": sorted(registry.resources()) if hasattr(registry, "resources") else [],
            "auth": "X-Gwei-Token",
            # 机器那侧的调用不带工作区段:令牌本来就写死一个租户
            "identity": {
                "name": actor.name if actor else "",
                "tenant": actor.tenant if actor else "",
                "permissions": sorted(actor.permissions) if actor else [],
                "resources": sorted(getattr(actor, "bindings", frozenset()) or frozenset())
                if actor
                else [],
            },
        },
        status_code=200,
    )


__all__ = ["router", "PROTOCOL_VERSION", "SERVER_INFO"]
