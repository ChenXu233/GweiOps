# engine/workflows/pipeline.py
"""GweiOps 工作流管道 — DBOS 持久化执行。

两个入口工作流：
- issue_triage_workflow:  issues opened/edited → Sensor 感知分析 → 落库 → 回评
- fix_suggestion_workflow: 有人叫平台的评论 → 落库 → Fixer 补丁建议 → 格式化 → 回评

约定：
- 每个步骤一个 @DBOS.step()，纯逻辑抽成同名 `_impl` 普通函数便于单测；
- 步骤输入输出必须是 JSON 可序列化 dict；
- 持久化执行状态由 DBOS 写入 Postgres（dbos schema），业务数据写业务表；
- 回评失败不使工作流失败（分析已落库，评论可由来源重投递补偿）。
- 回哪个来源、拿哪个来源的代码,都由 `payload["source_adapter"]` 决定:同一套
  工作流服务所有来源,不默认任何一家。
"""

import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select

from dbos import DBOS

from engine.db import async_session_factory
from engine.db.models import AgentSession, Issue, Tenant
from engine.plugin_manager import hooks, registry
from engine.shared.cache import LLM_ANALYSIS_TTL_S, cached_json, cache_key
from engine.change_unit import (
    ChangeUnit,
    apply as apply_change_unit,
    block as block_change_unit,
    create_ledger,
    rollback as rollback_change_unit,
)
from engine.ingest import from_issue
from engine.shared.config import config
from engine.shared.render import format_suggestion_reply as _format_suggestion_reply
from engine.ingest.source import source_adapter, workspace_source_of
from engine.shared.runtime import get_sensor

logger = logging.getLogger(__name__)

WORKFLOW_QUEUE = "gwei-agents"


# ---------------------------------------------------------------------------
# 步骤实现（纯逻辑，可脱离 DBOS 直接单测）
# ---------------------------------------------------------------------------


async def _analyze_via_sensor(payload: dict) -> dict:
    """调用 Sensor 智能体做感知分析(规则 + LLM);没有提供者时返回"没做感知"。

    判重是感知的一部分(能力 `issue.duplicate_detection`),所以这里把同仓库已有的
    议题一并交给它:没有对照物的时候"不重复"只是没查过。拿不到对照物就不带这个
    键——sensor 会如实回 `skipped`,不会拿空列表算出一个"不重复"的结论。
    """
    try:
        sensor = get_sensor(tenant=str(payload.get("tenant_slug") or ""))
    except LookupError as e:
        logger.warning("感知步骤没有提供者:%s", e)
        return {
            "status": "unavailable",
            "labels": [],
            "reply": f"没有启用感知插件,感知未执行:{e}",
            "llm_analysis": "",
            "llm_tokens": 0,
        }
    data: dict[str, Any] = {"issue": {"title": payload["title"], "body": payload["body"]}}
    existing = await _sibling_issues(payload)
    if existing:
        data["existing_issues"] = existing
    return await sensor.handle_event("issue.created", data)


async def _sibling_issues(payload: dict) -> list[dict]:
    """同仓库里已经收着的议题:判重的对照物。

    读不到就是读不到(空列表),它只影响"这次判不判重",不影响感知其余部分。
    不含这条投递自己(`issue_number` 相同的那一条)。
    """
    number = payload.get("issue_number")
    tenant_slug = str(payload.get("tenant_slug") or "")
    if not tenant_slug or number is None:
        return []
    try:
        from engine.db.models import Project as _Project

        async with async_session_factory() as session:
            tenant = await session.scalar(select(Tenant.id).where(Tenant.slug == tenant_slug))
            if tenant is None:
                return []
            project = await session.scalar(
                select(_Project.id).where(
                    _Project.tenant_id == tenant,
                    _Project.slug == repo_slug(str(payload.get("source_adapter") or ""),
                                               str(payload.get("repo_full_name") or "")),
                )
            )
            if project is None:
                return []
            rows = await session.execute(
                select(Issue.number, Issue.title, Issue.body)
                .where(Issue.project_id == project, Issue.number != number)
                .order_by(Issue.number.desc())
                .limit(50)
            )
            return [
                {"id": int(row.number), "title": row.title or "", "body": row.body or ""}
                for row in rows.all()
            ]
    except Exception as exc:  # noqa: BLE001 - 对照物拿不到就不判重,不拦住感知
        logger.warning("取不到同仓库已有议题,这次不判重:%s", exc)
        return []


async def _analyze_with_cache(payload: dict) -> dict:
    """感知分析 + Redis 结果缓存（内容哈希键，内容未变不重调 LLM）。

    LLM 调用失败时 sensor 会降级返回失败文案——这类结果不缓存，
    避免 24 小时内反复命中失败产物。
    """
    key = cache_key(
        "llm-analysis", payload.get("tenant_slug", ""), payload["title"], payload["body"]
    )
    return await cached_json(
        key,
        LLM_ANALYSIS_TTL_S,
        lambda: _analyze_via_sensor(payload),
        cacheable=lambda r: "LLM 分析失败" not in str(r.get("llm_analysis", "")),
    )


def repo_slug(source: str, full_name: str) -> str:
    """仓库在这棵树上的名字:`来源-仓库全名`,`/` 也压成 `-`。

    规则与接入时用的是同一条(见 `engine/projects/connect.py`):投递时按它判
    "这个仓库接入了没有",接入时按它建行。两处各写一遍,迟早有一处认错人。
    """
    from engine.projects.connect import repo_slug as _repo_slug

    return _repo_slug(source, full_name)


def project_slug_of(full_name: str) -> str:
    """仓库全名所属的项目:第一段。规则同样只有一处(`connect.project_slug_of`)。"""
    from engine.projects.connect import project_slug_of as _project_slug_of

    return _project_slug_of(full_name)


# 投递落在一个没接入的仓库上时给的答复。webhook 与工作流报告用的是同一句话:
# 人看到的应该是"这个仓库还没接入",不是"出错了"。
_NOT_CONNECTED = "这个仓库还没接入这个工作区:去仓库页接入它,投递才会被处理"


async def _ingested_repo(session, tenant_id, payload: dict):
    """这次投递说的是哪个已接入的仓库。**投递不建仓库。**

    一次投递只说得清"哪份代码上发生了一件事",说不清"这道账要不要管它"。所以
    仓库是人在仓库页接入的;没接入的来源在这里拿到 None,调用方据此如实报告,
    而不是替陌生人建一行仓库、拉一份代码、跑一遍模型。
    """
    from engine.projects.connect import resolve

    source = str(payload.get("source_adapter") or "")
    full_name = str(payload.get("repo_full_name") or "")
    if not source or not full_name:
        return None
    return await resolve(session, tenant_id, source, full_name)


async def _persist_pulled_impl(
    source: str, tenant_slug: str, repo_full_name: str, numbers: list[int] | None = None
) -> dict:
    """把"仓库已有的议题"读一次 —— 接进来那一刻,或者人在仓库页点了一次。

    这是**读**:落的是议题事实,不起模型、不回评。身份是 (仓库, 议题号),与投递
    那条路径(`_find_issue`)用的是同一个键。

    `numbers` 只给这一个话题用:它是"从界面发的第一轮"的入口,读回来的那一页里
    没有这条时也要落 —— 人已经指定了话题,不该被一页分页结果挡住。

    没有适配器、或者适配器列不出来,如实返回 `listed=False`:人不该被一个编出来的
    0 骗成"这个仓库没有议题"。
    """
    from engine.ingest.source import list_issues_of, source_adapter
    from engine.projects.connect import MAX_SYNC_PAGES, resolve

    wanted = {int(n) for n in (numbers or []) if n is not None}
    async with async_session_factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.slug == tenant_slug))
        if tenant is None:
            return {
                "listed": False,
                "added": 0,
                "seen": 0,
                "truncated": False,
                "reason": f"工作区不存在:{tenant_slug}",
            }
        project = await resolve(session, tenant.id, source, repo_full_name)
        if project is None:
            return {
                "listed": False,
                "added": 0,
                "seen": 0,
                "truncated": False,
                "reason": "这个仓库还没接入这个工作区",
            }
        try:
            adapter = source_adapter(source)
        except LookupError as exc:
            return {
                "listed": False,
                "added": 0,
                "seen": 0,
                "truncated": False,
                "reason": str(exc),
            }

        known = set(
            (
                await session.execute(select(Issue.number).where(Issue.project_id == project.id))
            ).scalars()
        )
        missing = sorted(wanted - known)
        added = seen = 0
        cursor = ""
        truncated = False
        listed = True
        reason = ""
        for page_index in range(MAX_SYNC_PAGES):
            try:
                page = await list_issues_of(adapter, repo_full_name, cursor)
            except LookupError as exc:
                listed, reason = False, str(exc)
                break
            except Exception as exc:  # noqa: BLE001 - 来源拒了这一次读取:如实说,不假装读完
                listed, reason = added > 0, f"{type(exc).__name__}: {exc}"
                break
            for ref in page.issues:
                seen += 1
                if ref.number in known:
                    continue
                known.add(ref.number)
                session.add(
                    Issue(
                        tenant_id=tenant.id,
                        github_id=0,
                        project_id=project.id,
                        number=int(ref.number),
                        title=ref.title,
                        body=ref.body,
                        labels=[],
                        status="OPEN",
                    )
                )
                added += 1
            cursor = page.cursor
            if not cursor:
                break
            if page_index == MAX_SYNC_PAGES - 1:
                truncated = True

        if missing:
            # 指名的这条读不到也照落:标题是它唯一能给的,反正原样给人看
            for number in missing:
                session.add(
                    Issue(
                        tenant_id=tenant.id,
                        github_id=0,
                        project_id=project.id,
                        number=number,
                        title=f"#{number}",
                        body="",
                        labels=[],
                        status="OPEN",
                    )
                )
                added += 1
        await session.commit()
        return {
            "listed": listed,
            "added": added,
            "seen": seen,
            "truncated": truncated,
            "reason": reason,
        }


async def _find_issue(session, project_id, payload: dict) -> Issue | None:
    """这个仓库里已有那条议题吗。

    先按平台侧 id 找(能带 id 的来源最准);没有 id 或找不到时按议题号找 ——
    议题号是仓库内唯一的,而它是所有来源都有的一栏。两条都不中就新建。
    """
    github_id = payload.get("issue_github_id")
    if github_id is not None:
        found = (
            await session.execute(
                select(Issue).where(
                    Issue.project_id == project_id,
                    Issue.github_id == github_id,
                )
            )
        ).scalar_one_or_none()
        if found is not None:
            return found
    number = payload.get("issue_number")
    if number is None:
        return None
    return (
        await session.execute(
            select(Issue).where(Issue.project_id == project_id, Issue.number == number)
        )
    ).scalar_one_or_none()


async def _persist_triage_impl(payload: dict, analysis: dict, status: str) -> dict:
    """按已接入的仓库与平台侧 id 幂等 upsert Issue,并新建 AgentSession。

    仓库的身份是 (租户, 来源, 仓库全名):数字 id 只在同一个来源里可比,没有 id
    的来源(部分投递不带)不能拿它当身份,`github_id` 也可能根本不存在。

    **这一版不再建仓库**:仓库是人在仓库页接入的。没接入就返回"没接入",不落库。
    """
    async with async_session_factory() as session:
        try:
            tenant = await session.scalar(
                select(Tenant).where(Tenant.slug == payload["tenant_slug"])
            )
            if tenant is None:
                # 工作区不存在,这个仓库也就无处接入过。不替一个陌生 slug 建工作区。
                return {"tenant_id": "", "repo": "", "reason": _NOT_CONNECTED}

            project = await _ingested_repo(session, tenant.id, payload)
            if project is None:
                # 没接入:这条投递到此为止,不落库、不建工作区、不建仓库。
                return {
                    "tenant_id": str(tenant.id),
                    "repo": str(payload.get("repo_full_name") or ""),
                    "reason": _NOT_CONNECTED,
                }

            if not payload.get("pulled"):
                # 别人替你排进来的那条议题(见 `harvest_workflow`):这条路径只写行、
                # 不起模型 —— 补的是议题事实,不是替人跑一次。
                fresh = await _find_issue(session, project.id, payload)
                if fresh is None:
                    session.add(
                        Issue(
                            tenant_id=tenant.id,
                            github_id=payload.get("issue_github_id") or 0,
                            project_id=project.id,
                            number=payload["issue_number"],
                            title=payload.get("title") or "",
                            body=payload.get("body") or "",
                            labels=[],
                            status="OPEN",
                        )
                    )
                await session.commit()
                return {
                    "tenant_id": str(tenant.id),
                    "project_id": str(project.id),
                    "repo": str(payload.get("repo_full_name") or ""),
                    "pulled": True,
                }
            if project.github_id is None and payload.get("repo_github_id") is not None:
                # 头一次投递没带 id、后来带了:补上。已经有了就不动,改身份比缺身份更危险。
                project.github_id = payload["repo_github_id"]

            issue = await _find_issue(session, project.id, payload)
            if issue is None:
                issue = Issue(
                    tenant_id=tenant.id,
                    github_id=payload["issue_github_id"],
                    project_id=project.id,
                    number=payload["issue_number"],
                    title=payload["title"],
                    body=payload["body"],
                    labels=analysis.get("labels"),
                    status="OPEN",
                )
                session.add(issue)
            else:
                issue.title = payload["title"]
                issue.body = payload["body"]
                issue.labels = analysis.get("labels")
            await session.flush()

            agent_session = AgentSession(
                issue_id=issue.id,
                status=status,
                state={
                    "workflow_id": DBOS.workflow_id,
                    "tenant_id": str(tenant.id),
                    "source": payload.get("source"),
                    "analysis": {
                        "labels": analysis.get("labels"),
                        "is_complete": analysis.get("is_complete"),
                        "completeness_score": analysis.get("completeness_score"),
                        "llm_analysis": analysis.get("llm_analysis"),
                        "llm_tokens": analysis.get("llm_tokens", 0),
                    },
                },
            )
            session.add(agent_session)
            await session.commit()
            return {
                "tenant_id": str(tenant.id),
                "project_id": str(project.id),
                "issue_id": str(issue.id),
                "session_id": str(agent_session.id),
            }
        except Exception:
            await session.rollback()
            raise


async def _generate_patches_impl(payload: dict) -> list[dict]:
    """经能力通道生成补丁;没有提供者时返回空列表,报告里写明这次没生成补丁。"""
    try:
        result = await registry.run_capability(
            "patch.generate",
            {
                "title": payload["title"],
                "body": payload["body"],
                "repo": payload.get("repo_full_name", ""),
                "issue_number": payload.get("issue_number", 0),
                "file_path": "",
            },
            tenant=payload.get("tenant_slug", ""),
            workflow_id=DBOS.workflow_id,
        )
    except LookupError as e:
        logger.warning("没有补丁生成的提供者,本次不产出补丁:%s", e)
        return []
    except Exception as e:  # noqa: BLE001 - 插件自己的失败不记成成功
        logger.warning("patch.generate 调用失败,本次不产出补丁:%s", e)
        return []
    return list(result.get("patches", []))


def signal_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """监控载荷本身已经是一条归一化信号;议题载荷由内联字段现场翻译。"""
    inline = payload.get("signal")
    if isinstance(inline, dict) and inline.get("title"):
        return inline
    return from_issue(payload)


async def _recent_conclusions(tenant: str, limit: int = 20) -> list[dict[str, Any]]:
    """这个租户最近的账本结论,给 intent 提供者当证据。

    读不到就是读不到:空列表表示"没有证据",不表示"一直很顺"。
    """
    try:
        rows = await create_ledger().latest(tenant=tenant, limit=limit)
    except Exception:
        logger.warning("账本读不到,这次提议不带履历", exc_info=True)
        return []

    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        effect = row.get("effect")
        out.append(
            {
                "verdict": row.get("verdict", ""),
                "capability": effect.get("capability", "") if isinstance(effect, dict) else "",
                "binding": row.get("binding", ""),
                "reason": row.get("reason", ""),
            }
        )
    return out


async def _propose_intent_impl(payload: dict, analysis: dict, patches: list[dict]) -> dict:
    """经能力通道拿 intent;没有提供者时用现有结论兜底,工作流不因缺插件停摆。"""
    signal = signal_from_payload(payload)
    params: dict[str, Any] = {"signal": signal, "analysis": analysis, "patches": patches}
    # 只有声明了 wants_history 的提供者才读账本
    provider = registry.best_capability_provider("intent.propose")
    if provider is not None and getattr(provider, "wants_history", False):
        history = await _recent_conclusions(payload.get("tenant_slug", ""))
        if history:
            params["history"] = history
    try:
        return await registry.run_capability(
            "intent.propose",
            params,
            tenant=payload.get("tenant_slug", ""),
            workflow_id=DBOS.workflow_id,
        )
    except LookupError:
        logger.info("No provider for intent.propose; falling back to local intent")

    if not payload.get("repo_full_name"):
        # 本地兜底只处理 GitHub issue 信号,其余来源返回空 effects
        return {
            "version": 1,
            "summary": f"信号「{signal['title']}」没有可执行的意图",
            "evidence": [{"kind": signal["source"], "ref": signal["subject"]}],
            "effects": [],
            "rationale": "没有 intent 提供者能处理这个来源;本地兜底只处理 GitHub issue。",
        }

    body = _format_suggestion_reply(payload, patches) if patches else analysis.get("reply")
    effects = []
    if body:
        effects.append(
            {
                "capability": "comment.create",
                "args": {
                    "repo": payload["repo_full_name"],
                    "issue_number": payload["issue_number"],
                    "body": body,
                },
            }
        )
    return {
        "version": 1,
        "summary": f"针对 {payload['title']} 的 {len(patches)} 个候选补丁" if patches else "回评",
        "evidence": [
            {"kind": "issue", "ref": f"{payload['repo_full_name']}#{payload['issue_number']}"}
        ],
        "effects": effects,
        "rationale": "本地兜底:没有 intent 提供者时把既有结论转成效果。",
    }


async def _pull_check_facts(provider: Any, repo_full_name: str, facts: dict) -> dict[str, Any]:
    """读这条 PR 头提交上的真实检查。读不到就如实说读不到,不假装通过。"""
    checks = getattr(provider, "list_checks", None)
    if checks is None:
        return {"known": False, "reason": "这个下游不提供检查读取"}
    sha = str((facts or {}).get("head_sha") or "")
    if not sha:
        return {"known": False, "reason": "没有头提交 sha,无法读取检查"}
    try:
        data = await checks(repo_full_name, sha)
    except Exception as exc:  # noqa: BLE001 - 读不到检查不是“检查通过”
        return {"known": False, "reason": f"{type(exc).__name__}: {exc}"[:200]}
    total = int(data.get("total") or 0)
    if total == 0:
        return {**data, "known": True, "verdict": "none", "summary": "PR 已创建,代码未验证"}
    if int(data.get("failed") or 0) > 0:
        return {**data, "known": True, "verdict": "failed", "summary": "PR 已创建,检查未通过"}
    if int(data.get("pending") or 0) > 0:
        return {**data, "known": True, "verdict": "pending", "summary": "PR 已创建,检查仍在运行"}
    return {**data, "known": True, "verdict": "passed", "summary": "PR 已创建,真实检查已通过"}

async def _apply_effects_impl(
    intent: dict,
    payload: dict,
    idem_base: str,
    incident_id: str = "",
    binding: str = "",
) -> dict:
    """把 intent 里的候选效果逐个落成变更单元:解析提供者 → 执行 → 验证 → 记账。

    binding 缺省取部署的默认目标;发布这类"效果打到另一台下游"的路径显式传它,
    不把部署默认值当成万能的。
    """
    from engine.change_unit.intent import parse_intent

    parsed = parse_intent(intent)
    tenant = payload.get("tenant_slug", "")
    # 效果该找哪个提供者:先看这次投递是哪个来源送的(source_adapter),再退到部署默认。
    # 少了这一层,CNB 送来的议题会被当成"本地"来解 —— 回评与派发都会找不到人。
    binding = (
        binding
        or str(payload.get("source_adapter") or "")
        or config.settings.default_binding
    )
    # 这一轮的效果作用在哪个仓库上。不填的话,"只被授了 acme/api 的人"与
    # "能放行整个工作区的人"在账本上看不出区别 —— 判权限时没有东西可判。
    repo = repo_slug(
        str(payload.get("source_adapter") or ""), payload.get("repo_full_name") or ""
    )
    ledger = create_ledger()

    # 先把每个候选拆成"能做"或"为什么不做";放弃的候选也写进同一轮的 intent
    plans: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for index, effect in enumerate(parsed.effects):
        capability = effect["capability"]
        args = dict(effect.get("args") or {})
        reason = ""

        if capability == "comment.create" and payload.get("repo_full_name"):
            gated = await hooks.apply(
                "comment.posting",
                {
                    "tenant_slug": tenant,
                    "repo_full_name": payload["repo_full_name"],
                    "issue_number": payload["issue_number"],
                    "body": args.get("body", ""),
                },
            )
            if not gated["allowed"]:
                reason = "被 comment.posting 扩展点拦下"
                skipped.append({"capability": capability, "reason": reason})
                plans.append(
                    {
                        "index": index,
                        "result": {"capability": capability, "verdict": "vetoed", "reason": reason},
                    }
                )
                continue
            args["body"] = gated["payload"]["body"]

        try:
            provider, decl = registry.effect_decl(capability, tenant=tenant, binding=binding)
        except LookupError as e:
            # intent 点了没人提供的能力,记成阻断,不影响其他效果
            reason = f"没有提供者声明这个能力: {e}"
            skipped.append({"capability": capability, "reason": reason})
            plans.append(
                {
                    "index": index,
                    "result": {
                        "capability": capability,
                        "verdict": "blocked",
                        "handle": None,
                        "reason": reason,
                    },
                }
            )
            continue

        missing: list[str] = []
        declaration = registry.binding_declaration(provider, binding)
        if declaration is not None:
            # 固定参数由目标声明决定,intent 只能补 required 中尚未固定的项。
            args = {**args, **declaration.constants}
            missing = [
                name
                for name in declaration.required
                if name not in args or args[name] is None or args[name] == ""
            ]
        if missing:
            reason = f"binding {binding} 缺少必需常量:{', '.join(missing)}"
            skipped.append({"capability": capability, "reason": reason})
        plans.append(
            {
                "index": index,
                "capability": capability,
                "provider": provider,
                "decl": decl,
                "args": args,
                "missing": missing,
                "reason": reason,
            }
        )

    # 单元要能自己说清"从哪来、为什么这么做":话题决定它属于哪个议题,
    # 完整意图(理由、依据、候选动作、被放弃的候选与理由)留着回答"为什么是这个做法"。
    intent_record: dict[str, Any] = {**parsed.to_dict(), "workflow": idem_base}
    if payload.get("topic"):
        intent_record["topic"] = str(payload["topic"])
    if skipped:
        intent_record["skipped"] = skipped

    applied: list[dict] = []
    for plan in plans:
        if "result" in plan:
            # 没落成单元的候选仍然记一笔:事故报告要完整。
            applied.append(plan["result"])
            continue

        unit = ChangeUnit(
            intent=intent_record,
            effect=plan["decl"].to_effect(plan["args"]),
            tenant=tenant,
            repo=repo,
            binding=binding,
            incident_id=incident_id,
            idempotency_key=f"{idem_base}:effect:{plan['index']}",
        )
        if plan.get("missing"):
            outcome = await block_change_unit(
                unit,
                ledger,
                reason=plan["reason"],
                facts={"missing_constants": list(plan["missing"])},
            )
        else:
            outcome = await apply_change_unit(unit, plan["provider"], ledger)
        entry = {
            "capability": plan["capability"],
            "verdict": outcome.verdict,
            "handle": outcome.handle,
            "reason": outcome.reason,
            # 下游回传的构建号(CNB 的 sn 等):报告要能说清"动的是哪一次构建"。
            **(
                {"build": str(outcome.facts["build"])}
                if (outcome.facts or {}).get("build")
                else {}
            ),
        }
        # PR 开出之后才谈得上“验没验过”:把真实检查读回来,结论跟着这一条走。
        # 观察窗:执行成功不等于稳定。等过一段时间再验一次,失败就撤。
        observation_seconds = int(payload.get("observation_seconds") or 0)
        if outcome.verdict == "kept" and observation_seconds > 0 and unit.effect.undo_task:
            from engine.change_unit import ObservationPlan, observe

            observed = await observe(unit, plan["provider"], ObservationPlan(seconds=observation_seconds))
            entry["observation"] = {
                "status": observed.status,
                "waited_seconds": observed.waited_seconds,
                "reason": observed.reason,
            }
            if observed.status == "failed":
                reverted = await rollback_change_unit(
                    unit, plan["provider"], ledger, reason="观察窗内验证不通过,自动撤销"
                )
                entry["verdict"] = reverted.verdict
                entry["reason"] = "观察窗不通过,已撤销:" + (reverted.reason or observed.reason)
                entry["rolled_back"] = True
            elif observed.status == "unknown":
                entry["needs_human"] = True
                entry["reason"] = observed.reason or entry["reason"]


        if plan["capability"] == "pr.open" and outcome.verdict == "kept":
            entry["checks"] = await _pull_check_facts(
                plan["provider"], payload.get("repo_full_name") or "", getattr(outcome, "facts", {}) or {}
            )
            entry["reason"] = entry["checks"].get("summary") or entry["reason"]
        applied.append(entry)

    # 单元都带着 intent;一个单元都没落下时(候选全被放弃),它是本轮唯一的
    # 记录——调用方把它写进事故,时间线才说得出"本打算做什么、为什么都没做"。
    # 撤销或转人工之后要有人知道;没有通道就把通知原文留在这一轮里。
    notifications: list[dict] = []
    for entry in applied:
        if not (entry.get("rolled_back") or entry.get("needs_human")):
            continue
        from engine.incidents.notify import build_notification, send_notification
        from engine.plugin_manager import registry as _registry

        note = build_notification(
            incident_id=incident_id or str(payload.get("topic") or ""),
            title=str(parsed.summary or payload.get("signal_title") or "告警处理"),
            reason=str(entry.get("reason") or ""),
            location=payload.get("location") or {},
            rolled_back=bool(entry.get("rolled_back")),
        )

        async def _send(capability: str, body: dict) -> dict:
            return await _registry.run_capability(capability, body, tenant=tenant)

        notifications.append(await send_notification(note, sender=_send))

    return {
        "summary": parsed.summary,
        "applied": applied,
        "intent": intent_record,
        "notifications": notifications,
    }


# ---------------------------------------------------------------------------
# DBOS 步骤与工作流
# ---------------------------------------------------------------------------


@DBOS.step()
async def analyze_issue_step(payload: dict) -> dict:
    return await _analyze_with_cache(payload)


@DBOS.step()
async def persist_triage_step(payload: dict, analysis: dict, status: str) -> dict:
    return await _persist_triage_impl(payload, analysis, status)


@DBOS.step()
async def close_session_step(session_id: str) -> dict:
    return await _close_session_impl(session_id)


async def _close_session_impl(session_id: str) -> dict:
    """这一场收口了,把这次 workflow 建的 AgentSession 标成结束。

    时间线判断"执行还在跑"看的是 ended_at;不关的话,一条已经落了结论的议题
    会永远挂在"在跑"。关会话只是时间线的簿记,关不掉也不能吞掉已经得出的结论。
    """
    if not session_id:
        return {"closed": False}
    try:
        async with async_session_factory() as session:
            row = await session.get(AgentSession, uuid.UUID(session_id))
            if row is None or row.ended_at is not None:
                return {"closed": False}
            row.ended_at = datetime.now(timezone.utc)
            row.status = "DONE"
            await session.commit()
        return {"closed": True}
    except Exception as exc:  # noqa: BLE001 - 簿记失败不改变这一场的结论
        logger.warning("关闭会话 %s 失败:%s", session_id, exc)
        return {"closed": False}


@DBOS.step()
async def persist_pulled_step(source: str, tenant_slug: str, repo_full_name: str) -> dict:
    return await _persist_pulled_impl(source, tenant_slug, repo_full_name)


@DBOS.step()
async def generate_patches_step(payload: dict) -> list[dict]:
    return await _generate_patches_impl(payload)


@DBOS.step()
async def apply_hooks_step(point: str, payload: dict) -> dict:
    """Hook 管线以 step 封装获得 checkpoint,返回 {"allowed", "payload"}。"""
    return await hooks.apply(point, payload)


@DBOS.step()
async def propose_intent_step(payload: dict, analysis: dict, patches: list) -> dict:
    return await _propose_intent_impl(payload, analysis, patches)


@DBOS.step()
async def apply_effects_step(intent: dict, payload: dict) -> dict:
    """效果执行以 workflow_id 作为幂等基座:重放只复用账本结论。"""
    return await _apply_effects_impl(
        intent, payload, f"{DBOS.workflow_id}:effects", incident_id=DBOS.workflow_id
    )


@DBOS.step()
async def apply_effects_on_binding_step(intent: dict, payload: dict, binding: str) -> dict:
    """把一个意图落到指定下游目标上;发布用,和默认目标不是同一台机器。"""
    return await _apply_effects_impl(
        intent,
        payload,
        f"{DBOS.workflow_id}:effects",
        incident_id=DBOS.workflow_id,
        binding=binding,
    )


async def _handle_incident_impl(payload: dict) -> dict | None:
    """有 agent 提供者就让它整场处理;没有就返回 None,走原来的声明式路径。

    两条路落在同一本账上:agent 每动一次世界,都是一个变更单元。
    """
    if registry.best_capability_provider("incident.handle") is None:
        return None
    signal = signal_from_payload(payload)
    try:
        return await registry.run_capability(
            "incident.handle",
            {
                "signal": signal,
                "incident_id": DBOS.workflow_id,
                "tenant": payload.get("tenant_slug", ""),
                "binding": config.settings.default_binding,
                "idem_base": f"{DBOS.workflow_id}:incident",
            },
            tenant=payload.get("tenant_slug", ""),
            incident_id=DBOS.workflow_id,
            workflow_id=DBOS.workflow_id,
        )
    except Exception as exc:  # noqa: BLE001 - agent 崩了不该把事故挂死
        # 退回声明式路径继续处理,但把失败原因带出去:静默降级等于假装 agent 没出错。
        logger.warning("agent 处理失败,退回声明式:%s", exc)
        return {"agent_failed": f"{type(exc).__name__}: {exc}"[:300]}


async def _thread_for(payload: dict) -> dict | None:
    """该话题上接着要改的 PR。

    先看账本:同一个话题上开出来、此刻还开着的 PR 就是它。账本没有、而当前评论
    落在 PR 上,再问一次 GitHub —— 人自己开的 PR 也要能接着改。
    """
    topic = str(payload.get("topic") or "")
    if not topic:
        return None

    from engine.change_unit.threads import open_pull_on

    thread = await open_pull_on(create_ledger(), payload.get("tenant_slug", ""), topic)
    if thread is not None:
        return thread

    repo = payload.get("repo_full_name") or ""
    number = payload.get("issue_number")
    if not payload.get("is_pull") or not repo or number is None:
        return None
    try:
        pull = await read_pull(payload, repo, int(number))
    except Exception as exc:  # noqa: BLE001 - 问不到就当没有
        logger.info("could not read pull %s#%s: %s", repo, number, exc)
        return None
    head = ((pull or {}).get("head") or {}).get("ref") or ""
    if not head:
        return None
    return {
        "repo": repo,
        "head": head,
        "pull": str(number),
        "url": (pull or {}).get("url", ""),
    }


async def _prepare_workspace_impl(payload: dict) -> dict:
    """开工前把代码放进工作区:从哪拉、基线是哪条分支。

    凭据在取快照时用掉一次,之后容器里就只有文件了。拉不到就如实返回,让工作流
    带着原因收尾——空工作区里跑一个 agent,只会得到一份看着像真的报告。

    代码由**投递的来源适配器**给:CNB 的议题进来,工作区里就该是 CNB 仓库,而不是拿 GitHub App 去拉一个同名仓库。
    """
    repo = payload.get("repo_full_name") or ""
    if not repo:
        return {}

    from engine.harness import workspace as ws

    adapter = source_adapter(source_of(payload))
    source = await workspace_source_of(adapter, repo)
    checkout = await ws.prepare(
        source=source,
        root=config.settings.harness_workspace_root,
        incident_id=DBOS.workflow_id,
    )
    return {"repo": repo, "branch": checkout.branch, "commit": checkout.commit}


def harness_configured() -> bool:
    """部署里配了 harness 吗。工作流据此决定开不开事故、走不走 agent。"""
    return bool((config.settings.harness_command or "").strip())


async def _run_harness_impl(payload: dict) -> dict | None:
    """有外部 harness 就交给它;没有就返回 None,往下回落到进程内或声明式。

    交进去、收回来这件事与"它在哪跑"无关:换一台机器就是换一个沙箱提供者,
    出口、账本、撤销承诺一行不变。
    """
    command = (config.settings.harness_command or "").strip()
    if not command:
        return None

    from engine.harness import build_task, workspace as ws, run_harness
    from engine.harness.sandbox import build_from_settings

    incident_id = DBOS.workflow_id
    root = config.settings.harness_workspace_root
    workspace = Path(root) / incident_id
    exit_url = config.settings.platform_base_url.rstrip("/") + "/api/agent/exits"

    repo = payload.get("repo_full_name") or ""
    branch = ""
    checkout_repo = None
    if repo:
        try:
            prepared = await _prepare_workspace_impl(payload)
            branch = prepared.get("branch", "")
            checkout_repo = ws.repo_of(root, incident_id)
        except Exception as exc:  # noqa: BLE001 - 拉不到代码也是一种要人看的结论
            logger.warning("workspace not prepared for %s: %s", incident_id, exc)
            return {
                "source": "harness",
                "summary": f"工作区拿不到代码,事故未开工:{type(exc).__name__}: {exc}",
                "steps": [],
                "counts": {},
                "exhausted": False,
            }

    try:
        provider = build_from_settings()
    except Exception as exc:  # noqa: BLE001 - 配错了要说出来,不是悄悄回落到别处跑
        return {
            "source": "harness",
            "summary": f"沙箱没配好,事故未开工:{type(exc).__name__}: {exc}",
            "steps": [],
            "counts": {},
            "exhausted": False,
        }

    thread = await _thread_for(payload)

    result = await run_harness(
        command=command,
        workspace=workspace,
        task=build_task(
            incident_id=incident_id,
            signal=signal_from_payload(payload),
            exit_url=exit_url,
            workspace=str(workspace),
            report_path=str(workspace / "report.json"),
            repo=repo,
            branch=branch,
            token=config.settings.harness_token,
            thread=thread,
        ),
        extra_env={
            "GWEI_EXIT_URL": exit_url,
            "GWEI_TOKEN": config.settings.harness_token,
            "GWEI_INCIDENT_ID": incident_id,
            "GWEI_TENANT": payload.get("tenant_slug", ""),
            "GWEI_BINDING": config.settings.default_binding,
        },
        tenant=payload.get("tenant_slug", ""),
        timeout_s=config.settings.harness_timeout_s,
        sandbox=provider,
        checkout_repo=checkout_repo,
    )
    if result.stderr:
        logger.info("harness %s: %s", incident_id, result.stderr[-400:])
    report = dict(result.report or {})
    # 事故跑在哪:一个编号、一个能点开的地址。人问"它在哪干的活"要有答案。
    if result.entry is not None:
        report["sandbox"] = result.entry.to_dict()
    # 本轮改了什么是工作区的事实:平台自己数,不靠 harness 自报(自报的没法核)。
    report["diff"] = await _round_diff(incident_id, payload)
    return await _with_pr_evidence(report, payload, incident_id)


async def _with_pr_evidence(report: dict, payload: dict, incident_id: str) -> dict:
    verification = dict(
        report.get("verification")
        or {"status": "missing", "message": "未配置真实检查命令;PR 已创建,代码未验证"}
    )
    units = []
    if payload.get("repo_full_name"):
        from engine.change_unit import create_ledger

        rows = await create_ledger().latest(tenant=payload.get("tenant_slug", ""), limit=200)
        # 账本里的 task 是效果本身的名字(open_pull);能力名是 pr.open。
        # 拿 task 去比 "pr.open" 会让「人工放行后已经建了 PR」的一轮永远判成没有 PR。
        units = [
            row.get("id")
            for row in rows
            if row.get("incident_id") == incident_id
            and (row.get("effect") or {}).get("capability") == "pr.open"
            and row.get("verdict") == "kept"
        ]
    created = bool(units)
    verification["pr"] = {"created": created, "unit_ids": units}
    status = str(verification.get("status") or "missing")
    if created and status == "passed":
        verification["message"] = "PR 已创建,真实检查已通过"
    elif created:
        verification["message"] = "PR 已创建,代码未验证"
    elif status == "passed":
        verification["message"] = "真实检查已通过,但还没有 PR"
    else:
        verification["message"] = "还没有 PR;先完成真实 Issue 试跑与检查"
    report["verification"] = verification
    return report


async def _round_diff(incident_id: str, payload: dict) -> list[dict]:
    """本轮改了哪些文件、各多少行。算不出来就是空表——不编造数据交给界面。"""
    if not payload.get("repo_full_name"):
        return []
    from engine.harness import workspace as ws

    root = config.settings.harness_workspace_root
    try:
        return await ws.diff_stat(
            ws.repo_of(root, incident_id), ws.workspace_of(root, incident_id)
        )
    except Exception:  # noqa: BLE001 - 数不出改动返回空
        logger.warning("算不出本轮的 diff(%s)", incident_id, exc_info=True)
        return []


@DBOS.step()
async def run_harness_step(payload: dict) -> dict | None:
    return await _run_harness_impl(payload)


@DBOS.step()
async def handle_incident_step(payload: dict) -> dict | None:
    return await _handle_incident_impl(payload)


async def _collect_evidence_impl(payload: dict, location: dict) -> list[dict]:
    """把定位到的那份清单与近期变更取回来;取不到的项由 collect_evidence 如实写。"""
    from engine.change_unit import create_ledger
    from engine.incidents.evidence import collect_evidence
    from engine.resources import list_resources, to_dict

    tenant_slug = str(payload.get("tenant_slug") or "")
    resource: dict | None = None
    async with async_session_factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.slug == tenant_slug))
        if tenant is not None and location.get("kind") in ("server", "service"):
            ref = str(location.get("ref") or "")
            for item in await list_resources(session, tenant.id):
                row = to_dict(item)
                if str(row.get("slug") or "") == ref:
                    resource = row
                    break

    try:
        rows = await create_ledger().latest(tenant=tenant_slug, limit=200)
        repo = str(payload.get("repo_full_name") or "")
        changes = [row for row in rows if not repo or str(row.get("repo") or "") == repo][:5]
    except Exception:  # noqa: BLE001 - 账本读不到时证据里会写清没有记录
        changes = []

    return collect_evidence(location=location, resource=resource, changes=changes)

async def _locate_incident_impl(payload: dict) -> dict:
    """告警对到资源上;对不上就如实说,后面据此转人工。"""
    from engine.incidents.locate import locate_signal
    from engine.resources import list_resources, to_dict

    tenant_slug = str(payload.get("tenant_slug") or "")
    async with async_session_factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.slug == tenant_slug))
        if tenant is None:
            return {"kind": "none", "reason": "工作区 " + (tenant_slug or "(空)") + " 不存在,无法定位"}
        resources = [to_dict(item) for item in await list_resources(session, tenant.id)]
    signal = signal_from_payload(payload)
    located = locate_signal(signal, resources)
    logger.warning("locate: tenant=%s resources=%s labels=%s -> %s", tenant_slug, len(resources), list((signal.get("extra") or {}).get("labels") or {}), located)
    return located

async def _open_incident_impl(payload: dict) -> dict:
    from engine.incidents import create_incident_store

    return await create_incident_store().open(
        incident_id=DBOS.workflow_id,
        tenant=payload.get("tenant_slug", ""),
        signal=signal_from_payload(payload),
    )


async def _close_incident_impl(payload: dict, report: dict) -> dict:
    from engine.incidents import create_incident_store

    closed = await create_incident_store().close(DBOS.workflow_id, report=report)
    return closed or {}


@DBOS.step()
async def collect_evidence_step(payload: dict, location: dict) -> list[dict]:
    return await _collect_evidence_impl(payload, location)

@DBOS.step()
async def locate_incident_step(payload: dict) -> dict:
    return await _locate_incident_impl(payload)

@DBOS.step()
async def open_incident_step(payload: dict) -> dict:
    return await _open_incident_impl(payload)


@DBOS.step()
async def close_incident_step(payload: dict, report: dict) -> dict:
    return await _close_incident_impl(payload, report)


def _with_evidence(report: dict, location: dict, evidence: list[dict]) -> dict:
    """无论谁收口,报告都带上"对到哪、采到什么" —— 两条路径不能有两种报告形状。"""
    merged = dict(report or {})
    # 以平台自己采到的为准:agent 的报告里可能带着空壳(location={}),覆盖它。
    if location:
        merged["location"] = location
    if evidence:
        merged["evidence"] = evidence
    merged["exhausted"] = str((merged.get("location") or {}).get("kind") or "") in ("none", "ambiguous")
    return merged


def declarative_report(intent: dict, applied: dict) -> dict:
    """声明式路径没有 agent 的报告,就把"提了什么、成了什么"整理成同一份形状。"""
    effects = list(applied.get("applied") or [])
    counts: dict[str, int] = {}
    for item in effects:
        verdict = str(item.get("verdict") or "error")
        counts[verdict] = counts.get(verdict, 0) + 1
    return {
        "source": "declarative",
        "summary": str(intent.get("summary") or ""),
        # 本轮本打算做什么:一个单元都没落下时,轮次上只有它说得清经过。
        "intent": dict(applied.get("intent") or intent),
        "steps": [
            {
                "tool": str(item.get("capability") or ""),
                "result": {
                    "verdict": item.get("verdict"),
                    "reason": item.get("reason"),
                    **({"observation": item["observation"]} if item.get("observation") else {}),
                },
            }
            for item in effects
        ],
        "counts": counts,
        "exhausted": False,
    }


@DBOS.step()
async def propose_alert_intent_step(payload: dict) -> dict:
    return await _propose_intent_impl(payload, {}, [])


@DBOS.workflow()
async def alert_triage_workflow(payload: dict) -> dict:
    """监控信号:没有补丁、没有回评,只有意图与效果。

    信号本身不携带动作。能做什么由 intent 提供者决定;没有提供者时
    effects 为空,工作流正常结束——不假装做了什么。
    """
    # 开始就写一行:事故开着没收口,说明执行卡住了——这本身就是信息。
    await open_incident_step(payload)

    # 观察窗可以由来源在告警注解里给(gwei_observation_seconds),没给就是 0(不观察)。
    _signal = payload.get("signal") or {}
    _extra = _signal.get("extra") if isinstance(_signal.get("extra"), dict) else {}
    _annotations = _extra.get("annotations") or _signal.get("annotations") or {}
    _raw_observation = _annotations.get("gwei_observation_seconds") or 0
    payload = {
        **payload,
        "observation_seconds": int(_raw_observation) if str(_raw_observation).isdigit() else 0,
    }

    # 先把告警对到资源上:对不上就不该往下自动动手。
    location = await locate_incident_step(payload)
    evidence = await collect_evidence_step(payload, location)
    payload = {**payload, "location": location, "evidence": evidence}

    harnessed = await run_harness_step(payload)
    if harnessed is not None:
        await close_incident_step(payload, _with_evidence(harnessed, location, evidence))
        return harnessed

    handled = await handle_incident_step(payload)
    agent_error = ""
    if handled is not None and handled.get("agent_failed"):
        # 记下来:这一轮是"agent 没做成,退回声明式",不是"本来就没有 agent"。
        agent_error = str(handled["agent_failed"])
        handled = None
    if handled is not None:
        await close_incident_step(
            payload,
            _with_evidence({**handled, "source": handled.get("source") or "agent"}, location, evidence),
        )
        return handled

    intent = await propose_alert_intent_step(payload)
    applied = await apply_effects_step(intent, payload)
    report = declarative_report(intent, applied)
    report["location"] = location
    report["evidence"] = evidence
    if agent_error:
        report["agent_error"] = agent_error
    if applied.get("notifications"):
        report["notifications"] = applied["notifications"]
    # 对不上资源时不该自动动手:这份报告以"转人工"收口,而不是空跑一轮。
    report["exhausted"] = location.get("kind") in ("none", "ambiguous")
    await close_incident_step(payload, report)

    return {
        "signal": (payload.get("signal") or {}).get("subject", ""),
        "location": location,
        "intent": intent.get("summary", ""),
        "applied": applied,
    }


@DBOS.workflow()
async def harvest_workflow(payload: dict) -> dict:
    """把一个仓库已有的议题读一次,再让每一条都回到正常那条路上。

    接进来那一刻(或人在仓库页点了一次"再读一遍")跑这一支。两件事分开:

    1. 读一次,落议题事实(`persist_pulled_step`)—— 这件事不跑模型、不回评;
    2. 每一条补进来的议题排一发 `issue_triage_workflow`(带 `pulled=True`,
       那条路径只落行),让它们和投递进来的议题落在同一个身份上。

    第 2 步**只落行,不生成分析**:一次接入补进来几十条旧议题,每条都跑一遍模型
    是拿人的额度换一堆没人要的评论。真正的分析等那条议题上有事发生、或者人从
    界面上发一轮。判据:接入之后议题板上多的是事实,账本上不多出条目。
    """
    source = source_of(payload)
    tenant_slug = payload["tenant_slug"]
    repo = payload["repo_full_name"]
    record = await persist_pulled_step(source, tenant_slug, repo)
    triaged: list[str] = []
    if record.get("added"):
        from engine.workflows.queue import enqueue_workflow

        async with async_session_factory() as session:
            tenant = await session.scalar(select(Tenant).where(Tenant.slug == tenant_slug))
            project = (
                await _ingested_repo(session, tenant.id, payload) if tenant is not None else None
            )
            numbers = []
            if project is not None:
                numbers = list(
                    (
                        await session.execute(
                            select(Issue.number)
                            .where(Issue.project_id == project.id, Issue.github_id == 0)
                            .order_by(Issue.number)
                        )
                    ).scalars()
                )
        for number in numbers:
            queued = await enqueue_workflow(
                "gwei-triage",
                issue_triage_workflow,
                f"pull-{repo_slug(source, repo)}-{number}",
                {
                    **payload,
                    "pulled": True,
                    "is_pull": False,
                    "issue_number": number,
                    "issue_github_id": 0,
                    "topic": f"{repo}#{number}",
                    "title": "",
                    "body": "",
                    "source": "issue",
                },
            )
            triaged.append(queued["workflow_id"])
    return {"record": record, "triaged": triaged}


@DBOS.workflow()
async def issue_triage_workflow(payload: dict) -> dict:
    """Issue 感知工作流：分析 → 落库 → Hook 观察点 → 起草意图 → 效果落成变更单元。"""
    analysis: dict[str, Any] = await analyze_issue_step(payload)
    record = await persist_triage_step(payload, analysis, status="TRIAGED")

    hooked = await apply_hooks_step("issue.triaged", {
        "tenant_slug": payload["tenant_slug"],
        "repo_full_name": payload["repo_full_name"],
        "issue": {"title": payload["title"], "body": payload["body"]},
        "analysis": analysis,
    })
    # 扩展点的返回值必须真的用上:intent 用的是扩展点之后的 analysis。
    # 拿到 hooked 就丢掉、继续用原始入参,订阅者改了也白改。
    if hooked["allowed"]:
        analysis = hooked["payload"].get("analysis", analysis)
    else:
        logger.info("issue.triaged 被扩展点否决,这次不做意图提议")
        await close_session_step(record.get("session_id", ""))
        return {
            "record": record,
            "intent": "",
            "applied": {"summary": "被扩展点否决", "applied": []},
        }
    intent = await propose_intent_step(payload, analysis, [])
    applied = await apply_effects_step(intent, payload)
    await close_session_step(record.get("session_id", ""))

    return {
        "record": record,
        "intent": intent.get("summary", ""),
        "applied": applied,
    }


def _reply_body(payload: dict, report: dict) -> str:
    """在话题上回一句话。

    有人在这里点了名,平台上做了事,那就要有人看见——只在控制台里留一行不算回话:
    在 GitHub 上发评论的人不会打开控制台。
    """
    summary = str(report.get("summary") or "").strip()
    lines = summary.splitlines()
    first = lines[0].strip() if lines else "本次事故没有留下结论"

    parts = [f"处理完了:{first}", ""]
    detail = "\n".join(line for line in lines[1:4] if line.strip()).strip()
    if detail:
        parts += [detail, ""]

    counts = report.get("counts") or {}
    if counts:
        parts.append("变更:" + "、".join(f"{name} {value}" for name, value in counts.items()))
    verification = report.get("verification") or {}
    if (verification.get("pr") or {}).get("created"):
        parts.append(
            "PR 已创建,真实检查已通过"
            if verification.get("status") == "passed"
            else "PR 已创建,代码未验证"
        )
    if report.get("exhausted"):
        parts.append("本次事故没跑完(超时或额度用尽),需要人接手。")

    parts += [
        "",
        f"事故:{DBOS.workflow_id}",
        "结论、可撤销性与账本在平台的「变更」与「事故」里。",
    ]
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# 来源:这条投递来自谁,就由谁来回话、由谁来交代码
# ---------------------------------------------------------------------------


def source_of(payload: dict) -> str:
    """这条投递的来源。没有来源就没人能认领它 —— 不默认成任何一家。"""
    source = str(payload.get("source_adapter") or "")
    if not source:
        raise LookupError("载荷里没有来源:回评与取代码都得知道这是谁家的仓库")
    return source


def reply_binding(payload: dict) -> str:
    """回评落到哪个下游目标。每个来源是各是各的账,不能都算到一个目标头上。"""
    return source_of(payload)


async def read_pull(payload: dict, repo: str, number: int) -> dict[str, Any] | None:
    """问来源"这个编号的合并请求是什么":接着改它,就要知道它的分支与地址。"""
    from engine.ingest.source import read_pull_of

    adapter = source_adapter(source_of(payload))
    return await read_pull_of(adapter, repo, number)


async def _already_commented(tenant: str, incident_id: str) -> bool:
    """本次事故里 agent 自己回过话了吗。回过就不再补一句——同一个话题上两条机器人。"""
    try:
        rows = await create_ledger().latest(tenant=tenant, limit=50)
    except Exception:  # noqa: BLE001 - 账本读不到就按没回过处理,回话比沉默好
        return False
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("incident_id") or "") != incident_id:
            continue
        effect = row.get("effect")
        if isinstance(effect, dict) and effect.get("capability") == "comment.create":
            return True
    return False


async def _reply_on_topic_impl(
    payload: dict, report: dict, binding: str | None = None
) -> dict:
    repo = payload.get("repo_full_name") or ""
    number = payload.get("issue_number")
    if not repo or number is None:
        return {"posted": False, "reason": "没有可回复的话题"}
    tenant = payload.get("tenant_slug", "")
    binding = binding or reply_binding(payload)
    if await _already_commented(tenant, DBOS.workflow_id):
        return {"posted": False, "reason": "agent 已经回过话"}

    intent = {
        "version": 1,
        "summary": "回一句本次事故的结果",
        "evidence": [{"kind": "issue", "ref": f"{repo}#{number}"}],
        "effects": [
            {
                "capability": "comment.create",
                "args": {
                    "repo": repo,
                    "issue_number": number,
                    "body": _reply_body(payload, report),
                },
            }
        ],
        "rationale": "有人点了名,平台做了事,要在原处说清楚结果;这句回话本身也是一次可撤销的变更。",
    }
    applied = await _apply_effects_impl(
        intent,
        payload,
        f"{DBOS.workflow_id}:reply",
        incident_id=DBOS.workflow_id,
        binding=binding,
    )
    verdicts = [item.get("verdict") for item in applied.get("applied") or []]
    return {"posted": "kept" in verdicts, "verdicts": verdicts}


@DBOS.step()
async def reply_on_topic_step(payload: dict, report: dict, binding: str | None = None) -> dict:
    """回一句话到原话题。默认落到这条投递的来源上,不默认 GitHub。"""
    return await _reply_on_topic_impl(payload, report, binding)


async def _run_agent_impl(payload: dict) -> dict:
    """有人点名要改动:落库 → 开事故 → 交给 harness → 收口 → 回一句话。

    落库是为了该议题在控制台里查得到;不跑感知分析——要给 agent 的是原始
    标题与正文,再让另一个模型先把它"分析"一遍只是多一次可能出错的翻译。

    最后一步是回话:不回,发 @gwei 评论的人在 GitHub 上什么也看不到,只会以为它没理人。
    """
    record = await persist_triage_step(payload, {}, "FIX_REQUESTED")
    await open_incident_step(payload)
    report = await run_harness_step(payload) or {}
    await close_incident_step(payload, report)
    await reply_on_topic_step(payload, report)
    await close_session_step(record.get("session_id", ""))
    return report


@DBOS.workflow()
async def fix_suggestion_workflow(payload: dict) -> dict:
    """@gwei 评论 → 让 agent 去做;没有 agent 就退回补丁建议 + 回评。

    这里不分"修 bug"和"做功能":两者都是"有人要这个仓库变一下"。谁来做这件事由
    部署决定——配了 harness 就让它在工作区里动手,没配就仍然只是给建议。
    """
    if harness_configured():
        return await _run_agent_impl(payload)

    analysis = await analyze_issue_step(payload)
    record = await persist_triage_step(payload, analysis, status="FIX_REQUESTED")

    patches = await generate_patches_step(payload)
    hooked = await apply_hooks_step("patch.generated", {
        "tenant_slug": payload["tenant_slug"],
        "repo_full_name": payload["repo_full_name"],
        "patches": patches,
    })
    if hooked["allowed"]:
        patches = hooked["payload"]["patches"]

    intent = await propose_intent_step(payload, analysis, patches)
    applied = await apply_effects_step(intent, payload)
    await close_session_step(record.get("session_id", ""))

    return {
        "record": record,
        "patch_count": len(patches),
        "intent": intent.get("summary", ""),
        "applied": applied,
    }