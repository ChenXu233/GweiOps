# engine/api/routes/console.py
"""控制台的只读小件 —— 工作区、仓库、团队设置与进行中金丝雀。

议题与变更各有自己的接口([issues.py](issues.py)、[changes.py](changes.py));这里不复制整份账本,
只提供页面需要的读取形状。金丝雀由真实阶段单元派生,完成、回滚或失败后不再返回。
"""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, or_, select

from engine.api.schemas import (
    ProjectDTO,
    ProjectListDTO,
    RepoDTO,
    SettingsDTO,
    WorkspaceDTO,
    WorkspaceListDTO,
)
from engine.api.auth import actor_of, identity_of, workspace_access
from engine.api.schemas import CanaryItemDTO, CanaryListDTO
from engine.change_unit import create_ledger
from engine.db.models import Issue, Membership, Project, Tenant
from engine.shared.config import config


def _any_read(request: Request) -> None:
    """控制台的读权限:有任意一个读权限就能看。"""
    from engine.api.auth import actor_of, auth_required

    if not auth_required():
        return
    actor = actor_of(request)
    if actor is None:
        raise HTTPException(status_code=401, detail="未登录或令牌无效")
    if actor.permissions and not (
        {"changes.read", "settings.read", "plugins.read"} & set(actor.permissions)
    ):
        raise HTTPException(status_code=403, detail="缺少读权限")


router = APIRouter(dependencies=[Depends(_any_read)])
logger = logging.getLogger(__name__)

# 读侧用的引擎。
#
# 全局那份引擎的池绑定在**创建它的那个事件循环**上。测试里每个用例一个新的
# TestClient(它自己一个循环),同一个客户端连着发两次请求就会撞上 asyncpg 的
# "attached to a different loop" —— 那不是被测代码的问题,是"两页共用了被另一个
# 循环借过的连接"。读接口因此各自拿一份不设池的引擎:连接用完即释,不跨循环复用。
_read_factory = None


def _read_session_factory():
    global _read_factory
    if _read_factory is None:
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
        from sqlalchemy.pool import NullPool

        from engine.shared.config import config as app_config

        app_settings = app_config.settings
        _read_factory = async_sessionmaker(
            create_async_engine(
                app_settings.database_url, poolclass=NullPool, echo=app_settings.debug
            ),
            expire_on_commit=False,
        )
    return _read_factory


def _change_ledger():
    return create_ledger()


def _canary_items(rows: list[dict]) -> list[CanaryItemDTO]:
    groups: dict[str, list[dict]] = {}
    for row in rows:
        facts = row.get("facts") or {}
        canary = facts.get("canary") if isinstance(facts, dict) else None
        if isinstance(canary, dict) and canary.get("id"):
            groups.setdefault(str(canary["id"]), []).append(row)
    items: list[CanaryItemDTO] = []
    for canary_id, group in groups.items():
        group.sort(key=lambda row: int((row.get("facts") or {}).get("canary", {}).get("stage", 0)))
        latest = group[-1]
        canary = latest["facts"]["canary"]
        total = int(canary.get("total", len(group)))
        verdicts = [str(row.get("verdict") or "") for row in group]
        completed = len(group) >= total and all(verdict == "kept" for verdict in verdicts)
        terminal = any(
            verdict in {"rolled_back", "failed", "unknown", "irreversible", "vetoed"}
            for verdict in verdicts
        )
        if completed or terminal:
            continue
        intent = latest.get("intent") or {}
        items.append(
            CanaryItemDTO(
                id=canary_id,
                incident_id=str(latest.get("incident_id") or ""),
                status="blocked" if "blocked" in verdicts else "running",
                stage=int(canary.get("stage", 0)),
                total=total,
                completed_stages=sum(verdict == "kept" for verdict in verdicts),
                binding=str(latest.get("binding") or ""),
                summary=str(intent.get("summary") or "") if isinstance(intent, dict) else "",
                updated_at=max(str(row.get("created_at") or "") for row in group),
            )
        )
    return sorted(items, key=lambda item: item.updated_at, reverse=True)


@router.get("/api/dashboard/canary")
async def dashboard_canary(request: Request) -> CanaryListDTO:
    from engine.api.auth import require

    require(request, "changes.read")
    rows = await _change_ledger().latest(tenant=workspace_access(request))
    items = _canary_items(rows)
    return CanaryListDTO(items=items, total=len(items))


@router.get("/api/workspaces")
async def list_workspaces(request: Request) -> WorkspaceListDTO:
    return await accessible_workspaces(request)


async def accessible_workspaces(request: Request, *, all_accessible: bool = False) -> WorkspaceListDTO:
    """我可以进的工作区(租户),以及每个里面有几个仓库、来自哪些平台。

    人这一侧问的是"我属于哪几家" —— 这个选择器换的是数据边界,列出一个我进不去
    的工作区,只会给出"它在这儿但你不能点"的坏体验。机器那一侧(静态令牌 / 密钥)
    本来就写死一个租户,回答的还是那一个。
    """
    scope = workspace_access(request)
    identity = identity_of(request)
    person = identity is not None and bool(identity.person_id)
    actor = actor_of(request)
    async with _read_session_factory()() as session:
        stmt = select(Tenant).order_by(Tenant.created_at)
        # Bootstrap 需要当前工作区进度,也需要全部可进入工作区供选择器使用;
        # 会话/匿名只按成员关系(或匿名全量)列,机器身份仍受自身租户约束。
        list_all = all_accessible and (person or actor is None)
        if scope and not list_all:
            stmt = stmt.where(Tenant.slug == scope)
        elif person and identity is not None:
            stmt = stmt.join(Membership, Membership.tenant_id == Tenant.id).where(
                Membership.person_id == uuid.UUID(identity.person_id),
                Membership.status != "disabled",
            )
        tenants = (await session.execute(stmt)).scalars().all()

        counts: dict[str, int] = {}
        sources: dict[str, set[str]] = {}
        if tenants:
            rows = (
                await session.execute(
                    select(Project.tenant_id, Project.source, func.count(Project.id))
                    # 项目行不是仓库:只数仓库行(有 parent,或老数据里只剩 source
                    # 这一条线索)。把项目行也数进去,一个仓库会显示成两个。
                    .where(or_(Project.parent_id.is_not(None), Project.source != ""))
                    .group_by(Project.tenant_id, Project.source)
                )
            ).all()
            for tenant_id, source, count in rows:
                key = str(tenant_id)
                counts[key] = counts.get(key, 0) + int(count)
                sources.setdefault(key, set()).add(str(source or ""))

    return WorkspaceListDTO(
        items=[
            WorkspaceDTO(
                slug=t.slug,
                name=t.name,
                repos=counts.get(str(t.id), 0),
                sources=sorted(s for s in sources.get(str(t.id), set()) if s),
            )
            for t in tenants
        ],
        current=scope or (tenants[0].slug if tenants else ""),
    )


@router.get("/api/repos")
async def list_repos(request: Request) -> list[RepoDTO]:
    """这个工作区里的仓库。工作区从路径来(`/api/workspaces/acme/repos`),不是参数。

    同一个仓库名在两个工作区里是两份数据,所以每行都带上来源;仓库上面还有项目,
    所以每行也带上项目 —— 范围闸的三档(工作区 / 项目 / 仓库)就是按这两栏算的。
    """
    scope = workspace_access(request)
    async with _read_session_factory()() as session:
        stmt = (
            select(
                Project,
                func.count(Issue.id).label("issue_count"),
                func.max(Issue.created_at).label("last_activity"),
            )
            .outerjoin(Issue, Issue.project_id == Project.id)
            # 仓库 = 有 parent 的子行;老数据里可能只剩 source 不为空这一条线索
            # (项目行的 source 恒为空串)。两条任一成立都当仓库列出来。
            .where(or_(Project.parent_id.is_not(None), Project.source != ""))
            .group_by(Project.id)
            .order_by(Project.created_at)
        )
        if scope:
            stmt = stmt.join(Tenant, Project.tenant_id == Tenant.id).where(Tenant.slug == scope)
        rows = (await session.execute(stmt)).all()
        parents = await _project_names(session, [project.parent_id for project, _, _ in rows])
        # 项目可见性:受限项目连同它下面的仓库一起不列给不是成员的人
        restricted = await _restricted_projects(session, scope)

    return [
        RepoDTO(
            id=str(project.id),
            name=project.name,
            icon="📦",
            status="running",
            issueCount=issue_count,
            activeAgents=0,
            lastSyncAt=(last_activity or project.created_at).isoformat(),
            source=project.source or "github",
            slug=project.slug,
            project=(parents.get(project.parent_id) or ("", ""))[0],
            projectName=(parents.get(project.parent_id) or ("", ""))[1],
        )
        for project, issue_count, last_activity in rows
        if (parents.get(project.parent_id) or ("", ""))[0] not in restricted
    ]


async def _restricted_projects(session, tenant_slug: str | None) -> set[str]:
    """这个工作区里标了 restricted 的项目 slug。

    可见性只回答"列不列出来",不替代 `require`:它不是权限判定,是一个项目自己
    声明的样子。工作区成员之间照样按角色判 —— 一个项目标了 restricted,同一个
    工作区里的人还是看得见,它是给"这个项目不要出现在外人眼前"那类判断用的。
    """
    if not tenant_slug:
        return set()
    from engine.db.models import ProjectSetting

    rows = (
        await session.execute(
            select(Project.slug)
            .join(ProjectSetting, ProjectSetting.project_id == Project.id)
            .join(Tenant, Tenant.id == Project.tenant_id)
            .where(Tenant.slug == tenant_slug, ProjectSetting.visibility == "restricted")
        )
    ).all()
    return {row[0] for row in rows}


async def _project_names(session, ids) -> dict:
    """父行的 (slug, name)。一次取回:一页仓库不该按行各查一次父。"""
    wanted = [i for i in {pid for pid in ids if pid is not None}]
    if not wanted:
        return {}
    rows = (
        await session.execute(
            select(Project.id, Project.slug, Project.name).where(Project.id.in_(wanted))
        )
    ).all()
    return {row[0]: (row[1], row[2]) for row in rows}


@router.get("/api/projects")
async def list_projects(request: Request) -> ProjectListDTO:
    """这个工作区里的项目,以及每个项目下面有几个仓库、几条议题。

    项目是仓库上面那一级,也是范围闸上的中间那一档:整个工作区 → 某个项目 →
    某个仓库。它是资源不只是标签 —— 项目级的可见性、默认动作、凭据要有地方摆。
    工作区从路径来,不从查询串来。
    """
    scope = workspace_access(request)
    # 这一页要连着查几次(`_project_settings` 读的是同一个 session),所以会话开在
    # 整页外面 —— 关在 `with` 里再用,等于在关闭的会话上发语句。
    async with _read_session_factory()() as session:
        stmt = select(Project).where(Project.parent_id.is_(None)).order_by(Project.created_at)
        if scope:
            stmt = stmt.join(Tenant, Project.tenant_id == Tenant.id).where(Tenant.slug == scope)
        parents = (await session.execute(stmt)).scalars().all()
        if not parents:
            return ProjectListDTO(items=[])

        children = (
            await session.execute(
                select(Project.parent_id, Project.id).where(
                    Project.parent_id.in_([p.id for p in parents])
                )
            )
        ).all()
        repos_of: dict = {}
        for parent_id, _ in children:
            repos_of[parent_id] = repos_of.get(parent_id, 0) + 1
        # 子仓的议题数一次取回再按父汇总:项目一多,逐个查就成了 N 次。
        child_to_parent = {child_id: parent_id for parent_id, child_id in children}
        child_ids = list(child_to_parent)
        issues_of: dict = {}
        if child_ids:
            for project_id, count in (
                await session.execute(
                    select(Issue.project_id, func.count(Issue.id))
                    .where(Issue.project_id.in_(child_ids))
                    .group_by(Issue.project_id)
                )
            ).all():
                issues_of[project_id] = int(count)

        await _restricted_projects(session, scope)
        settings = await _project_settings(session, scope, [p.slug for p in parents])

    # 一个项目有几条议题,问的是它下面所有仓库的合计。
    by_parent: dict = {}
    for child_id, count in issues_of.items():
        parent_id = child_to_parent.get(child_id)
        if parent_id is not None:
            by_parent[parent_id] = by_parent.get(parent_id, 0) + count

    return ProjectListDTO(
        items=[
            ProjectDTO(
                id=str(p.id),
                slug=p.slug,
                name=p.name,
                repos=repos_of.get(p.id, 0),
                issues=by_parent.get(p.id, 0),
                visibility=settings[p.slug].visibility
                if p.slug in settings
                else "workspace",
            )
            for p in parents
        ]
    )


async def _project_settings(session, tenant_slug: str | None, slugs: list[str]):
    """这批项目的项目级值(slug → ProjectSettings)。一次批量取,不按行各查。"""
    if not tenant_slug or not slugs:
        return {}
    from engine.db.models import Tenant as _Tenant
    from engine.projects import project_settings

    tenant_id = await session.scalar(select(_Tenant.id).where(_Tenant.slug == tenant_slug))
    if tenant_id is None:
        return {}
    return await project_settings(session, tenant_id, slugs)


@router.get("/api/settings")
async def team_settings(request: Request) -> SettingsDTO:
    """团队设置。配额与注册那两块的现状从真实配置算出来,不是写死的字符串。"""
    from engine.quota import QuotaError, limits_for

    tenant = workspace_access(request) or ""
    try:
        issues = limits_for(tenant).get("issues")
    except QuotaError:
        issues = None
    return SettingsDTO(
        teamName="Self-hosted",
        memberCount=1,
        adminCount=1,
        plan="selfhost",
        planPrice="-",
        # 没声明限量才是"不限";写错的值在上面的 except 里按不限展示,设置页会报错
        issueQuota=(
            "不限" if issues is None or not issues.window_hours
            else f"{issues.amount} / {issues.window_hours}h"
        ),
        notificationChannels=[],
        ssoProvider="OIDC" if config.settings.oidc_issuer else "—",
    )
