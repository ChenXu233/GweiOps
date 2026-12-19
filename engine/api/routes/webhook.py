# engine/api/routes/webhook.py
"""Webhook 入口 —— 各来源的投递归一化后入队。

核心只负责:按来源找适配器 → 验签 → 取归一化事件 → 解析唯一接入工作区 → 去重入队。
GitHub / GitLab / CNB 的字段名、事件名与签名方式都留在各自适配器里,
工作流只认 `engine/ingest/events.py` 那一种说法。

新增一个来源 = 加一个声明 `webhook.receive` 的适配器插件,这里不加分支。
"这条评论算不算叫我"也归适配器声明(`mentions`),核心不认识 `@gwei` 这个名字。
"""

import hashlib
import logging
import re

from fastapi import APIRouter, HTTPException, Request

from engine.db import connecting
from engine.ingest.events import header_value
from engine.plugin_manager import registry
from engine.ingest.source import (
    config_hint_of,
    mentions_prompt,
    parse_signals_of,
    parse_webhook_of,
    produces_of,
    source_adapter,
    verify_webhook_of,
    webhook_configured_of,
    wire_adapter,
)
from engine.shared.cache import WEBHOOK_DEDUP_TTL_S, dedup_once
from engine.shared.config import config
from engine.workflows.pipeline import (
    alert_triage_workflow,
    fix_suggestion_workflow,
    issue_triage_workflow,
)
from engine.workflows.queue import enqueue_workflow
from engine.workflows.definition import WorkflowError, WorkflowRuntime
from engine.workflows.release import release_workflow

router = APIRouter()
workflow_runtime = WorkflowRuntime(registry)
logger = logging.getLogger(__name__)

# 一条投递最多多大。GitHub 的上限是 25 MB(推送),这里给到 32 MB:正常投递
# 远不到这个数,而不设上限时任何人(POST /webhook/* 在验签前就进内存)都能
# 用一条请求把进程的内存吃掉。
MAX_BODY_BYTES = 32 * 1024 * 1024


async def _read_body(request: Request) -> bytes:
    """读请求体,超过上限就 413,不把它整个读进内存再说。"""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"投递体超过上限({MAX_BODY_BYTES} 字节)",
        )
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"投递体超过上限({MAX_BODY_BYTES} 字节)",
        )
    return body


def _payload_from_event(event: dict, tenant_slug: str) -> dict:
    """归一化事件与已解析的接入工作区 → 工作流入参。"""
    repo = event["repo"]
    number = event["number"]
    return {
        "tenant_slug": tenant_slug,
        "repo_full_name": repo,
        "topic": f"{repo}#{number}",
        "source": event.get("kind", ""),
        # 适配器来源:回评这类效果要按它选提供者,不能都算到 GitHub 头上。
        "source_adapter": event.get("source", ""),
        "is_pull": bool(event.get("is_pull")),
        "repo_github_id": event.get("repo_id"),
        "issue_github_id": event.get("change_id"),
        "issue_number": number,
        "title": event.get("title", ""),
        "body": event.get("body", ""),
        "action": event.get("action", ""),
        "base_ref": event.get("base_ref", ""),
        "head_ref": event.get("head_ref", ""),
        "merge_sha": event.get("merge_sha", ""),
        "url": event.get("url", ""),
    }


def _delivery_id(headers: dict, body: bytes) -> str:
    """投递身份:优先用来源给的,没给就用内容哈希。

    没给唯一 ID 的来源(GitLab/CNB 的某些投递)如果用随机数,重试会被当成
    新投递再跑一场;内容哈希让同一条投递在重试时落在同一个工作流上。
    """
    for name in ("X-GitHub-Delivery", "X-Gitlab-Event-UUID", "X-Request-Id"):
        value = header_value(headers, name)
        if value:
            return value
    return hashlib.sha256(body).hexdigest()[:16]


async def _configured(adapter, source: str) -> bool | None:
    """对面配齐了没有。`None` = 问不到。

    问不到与没配是两件事,得分开说:前者人该去查插件进程,后者该去填密钥。
    两种都回 503,但说明要说出下一步该动哪里。进程内适配器抛异常仍按"没配"
    处理——它的进程就是核心自己,没有"没起来"这一种可能。
    """
    try:
        return await webhook_configured_of(adapter)
    except Exception as exc:  # noqa: BLE001 - 答不上就是现在收不了投递
        logger.info("webhook adapter %s 答不上配置状态:%s", source, exc)
        return None if wire_adapter(adapter) is not None else False


async def _handle_source_event(source: str, request: Request) -> dict:
    """一个来源的 Webhook:验签、归一化、去重、入队。"""
    try:
        adapter = source_adapter(source)
    except LookupError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    # 人可能刚在页面上填完密钥:启动时读的是快照,再读一次,不用重启。
    configured = await _configured(adapter, source)
    if not configured:
        try:
            await adapter.on_startup()
        except Exception:  # noqa: BLE001 - 还是配不全就按"没配"拒收,不在这里炸
            logger.info("webhook adapter %s still unconfigured after reload", source)
        configured = await _configured(adapter, source)

    # 插件进程挂了 = 这个来源挂了。与"没装适配器"同一口径回 503,并点名来源:
    # 两种情况人能做的事不同,但"现在收不了投递"这件事是一样的。
    if configured is None:
        raise HTTPException(
            status_code=503,
            detail=f"{source} 的适配器此刻答不上配置状态:插件进程可能没起来,这个来源现在收不了投递",
        )

    # 没配密钥就是不设防:这个端点会起工作流(容器、模型、PR),不能默认敞开。
    if not configured:
        hint = config_hint_of(adapter, source)
        raise HTTPException(
            status_code=503,
            detail=f"未配置 {hint},拒绝接收 {source} webhook 投递:这个端点会起工作流,不能默认敞开",
        )

    body = await _read_body(request)
    headers = dict(request.headers)
    try:
        verified, reason = await verify_webhook_of(adapter, headers, body)
    except Exception as exc:  # noqa: BLE001 - 问不到对面就收不了投递,不能当成"验过了"
        raise HTTPException(
            status_code=503,
            detail=f"{source} 的适配器此刻答不上验签:{exc}",
        ) from exc
    if not verified:
        raise HTTPException(status_code=401, detail=reason or "Invalid webhook signature")

    # 适配器可以产出信号,而不是"issue/comment/merge"那种事件:告警类来源走这条路,
    # 和 GitHub 类来源共用同一个入口、同一套验签与去重。
    if produces_of(adapter) == "signal":
        return await _enqueue_signals(source, adapter, headers, body)

    try:
        event = await parse_webhook_of(adapter, headers, body)
    except LookupError as exc:
        raise HTTPException(status_code=501, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - 解析失败是 400,不是 500
        raise HTTPException(status_code=400, detail=f"{source} 投递解析失败: {exc}") from exc
    if event is None:
        return {"status": "ignored", "message": "Unsupported or filtered event"}

    if event.get("kind") == "ping":
        return {"status": "ok", "message": "pong"}

    # 先由仓库真实身份解析唯一接入方,再构造载荷、去重和入队。
    # 未接入、归属歧义或查询失败都关闭这条路径,绝不回落到默认工作区。
    route = await _route_delivery(str(event.get("source") or ""), str(event.get("repo") or ""))
    if route is None:
        return {
            "status": "unconnected",
            "message": (
                f"{source} 的 {event.get('repo', '')} 还没接入可唯一确定的工作区,"
                "请在仓库页检查接入;本次未起工作流"
            ),
        }
    tenant_slug, normalized_source, normalized_repo = route
    event = {**event, "source": normalized_source, "repo": normalized_repo}
    payload = _payload_from_event(event, tenant_slug)
    delivery = _delivery_id(headers, body)

    # 投递去重(键带租户段):来源会重试投递,防止重复触发工作流
    if not await dedup_once(
        f"gwei:{payload['tenant_slug']}:webhook-dedup:{delivery}",
        WEBHOOK_DEDUP_TTL_S,
    ):
        return {"status": "duplicate", "workflow_id": f"gwei-dedup-{delivery}"}

    kind = event.get("kind")
    if kind == "comment" and not mentions_prompt(adapter, payload["body"]):
        # 触发词是这个来源自己的事:CNB 上人叫 @CodeBuddy,GitHub 上叫 @gwei。
        return {"status": "ignored", "message": f"{source} 上的评论没叫平台"}
    declarative = await _declarative_first(kind, payload, delivery)
    if declarative is not None:
        return declarative
    if kind == "merge":
        return await _enqueue_workflow("gwei-release", release_workflow, delivery, payload)
    if kind == "comment":
        return await _enqueue_workflow("gwei-fix", fix_suggestion_workflow, delivery, payload)
    return await _enqueue_workflow("gwei-triage", issue_triage_workflow, delivery, payload)


async def _declarative_first(kind: str, payload: dict, delivery: str) -> dict | None:
    tenant = str(payload.get("tenant_slug") or "")
    try:
        if not workflow_runtime.definitions(tenant):
            return None
        event = {"merge": "issue.merge", "comment": "issue.comment"}.get(
            str(kind or ""), "issue.triage"
        )
        run, handled = await workflow_runtime.dispatch(
            event,
            payload,
            tenant=tenant,
            binding=str(payload.get("source_adapter") or ""),
            delivery=delivery,
        )
    except WorkflowError as exc:
        return {"status": "failed", "message": str(exc)}
    if run is None:
        return None
    return {
        "status": run.status if handled else "duplicate",
        "workflow_id": run.id,
        "definition": run.definition.id,
        "definition_version": run.definition.version,
    }


async def _route_delivery(source: str, full_name: str) -> tuple[str, str, str] | None:
    """返回 (工作区, 来源, 仓库全名);没有唯一接入方时失败关闭。"""
    from engine.projects.connect import ConnectError, connected_tenant_slugs, normalize

    try:
        source, full_name = normalize(source, full_name)
    except ConnectError:
        logger.warning("投递的仓库身份无效,拒绝路由:source=%r repo=%r", source, full_name)
        return None
    try:
        # 这里尚不知道工作区,只能显式跨租户查接入关系;RLS 只认明确的 "*".
        async with connecting("*") as session:
            tenants = await connected_tenant_slugs(session, source, full_name)
    except Exception:  # noqa: BLE001 - 查询失败不能替陌生人选择默认工作区
        logger.warning("查询仓库接入方失败,按未接入处理", exc_info=True)
        return None
    if len(tenants) != 1:
        if len(tenants) > 1:
            logger.error(
                "仓库接入归属不唯一,拒绝路由:source=%s repo=%s tenants=%s",
                source,
                full_name,
                tenants,
            )
        return None
    return tenants[0], source, full_name


async def _enqueue_workflow(prefix: str, workflow, delivery_id: str, payload: dict) -> dict:
    """入队,并为这次投递留一行日志。入队的规矩本身在 engine/workflows/queue.py。"""
    queued = await enqueue_workflow(prefix, workflow, delivery_id, payload)
    workflow_id = queued["workflow_id"]
    subject = (
        f"{payload['repo_full_name']}#{payload['issue_number']}"
        if payload.get("repo_full_name")
        else (payload.get("signal") or {}).get("subject", "-")
    )
    logger.info(
        "Enqueued workflow %s (tenant=%s %s)", workflow_id, payload["tenant_slug"], subject
    )
    return queued


async def _enqueue_signals(source: str, adapter, headers: dict, body: bytes) -> dict:
    """一次投递里的若干条信号:各自去重、各自入队,一条重复不拖累其余。"""
    try:
        signals = await parse_signals_of(adapter, headers, body)
    except LookupError as exc:
        raise HTTPException(status_code=501, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - 解析失败是 400,不是 500
        raise HTTPException(
            status_code=400, detail=f"{source} 投递解析失败: {exc}"
        ) from exc

    tenant = config.settings.default_tenant_slug
    queued: list[dict] = []
    for signal in signals or []:
        if not isinstance(signal, dict) or not signal.get("title"):
            continue
        # 同一个 fingerprint 再次 firing 是另一次发作,所以去重键带上 occurrence。
        delivery = _safe_id(
            str(signal.get("ref") or signal.get("subject") or ""),
            str(signal.get("occurrence") or ""),
        )
        if not await dedup_once(f"gwei:{tenant}:signal-dedup:{delivery}", WEBHOOK_DEDUP_TTL_S):
            continue
        queued.append(
            await _enqueue_workflow(
                "gwei-alert",
                alert_triage_workflow,
                delivery,
                {"tenant_slug": tenant, "signal": signal},
            )
        )

    if not queued:
        return {
            "status": "duplicate" if signals else "ignored",
            "message": "这次投递里的信号都处理过了" if signals else "没有需要处理的信号",
        }
    return {"status": "queued", "count": len(queued), "workflows": queued}


@router.post("/webhook/{source}")
async def source_webhook(source: str, request: Request):
    """任何来源的投递。

    核心这里不认识 GitHub、GitLab、CNB、Alertmanager、Caddy、云雀中的任何一个:
    它按 `source` 找声明了 `webhook.receive` 的适配器,由适配器验签并翻译。
    接一个新的来源 = 装一个适配器插件,这里不加分支、不加一家专用的入口。
    """
    return await _handle_source_event(source, request)


def _safe_id(*parts: str) -> str:
    """工作流 id 只留安全字符:告警标题可能带空格和中文。"""
    raw = "-".join(part for part in parts if part)
    return re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("-") or "alert"
