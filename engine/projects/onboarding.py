# engine/projects/onboarding.py
"""一个工作区走到"第一条工作流跑通"还差什么。

自助开通的门槛不是"有个注册按钮",是**陌生人不看文档、不找人问,也能知道下一步做什么**。
每一步都带"现在就能点的下一步":

| 步骤 | 什么算做到了 | 没做到时给人什么 |
| --- | --- | --- |
| 工作区 | 一定成立 —— 注册就建了一个 | — |
| 接入来源 | 至少一个已启用适配器报告配置完成 | 来源自己的显示名与配置提示 |
| 第一条工作流 | 当前工作区账本里至少一行 kept | 先把仓库接进来,再去仓库上跑一次 |

**这里不写任何东西**。它是只读的:状态从来源配置、仓库数与账本现算,
不落一张"开通进度"表 —— 那种表迟早和事实对不上。
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from engine.db.models import ChangeEvent, Issue, Project


async def _source_catalog() -> list[dict]:
    """已启用适配器声明的来源、实时配置状态与缺项提示。"""
    from engine.projects.connect import known_source_catalog

    return await known_source_catalog()


async def onboarding_status(
    session: AsyncSession, tenant_id: uuid.UUID, *, settings
) -> dict:
    """这个工作区离"第一条工作流"还差什么。只读。"""
    repos = int(
        await session.scalar(
            select(func.count()).select_from(Project).where(
                Project.tenant_id == tenant_id, Project.parent_id.is_not(None)
            )
        )
        or 0
    )
    issues = int(
        await session.scalar(
            select(func.count())
            .select_from(Issue)
            .join(Project, Project.id == Issue.project_id)
            .where(Project.tenant_id == tenant_id)
        )
        or 0
    )

    # 账本按租户字符串存;工作区 slug 是它的用户名。
    from engine.db.models import Tenant

    slug = await session.scalar(select(Tenant.slug).where(Tenant.id == tenant_id)) or ""
    changes = int(
        await session.scalar(
            select(func.count()).select_from(ChangeEvent).where(ChangeEvent.tenant == slug)
        )
        or 0
    )
    kept_changes = int(
        await session.scalar(
            select(func.count())
            .select_from(ChangeEvent)
            .where(ChangeEvent.tenant == slug, ChangeEvent.verdict == "kept")
        )
        or 0
    )

    catalog = await _source_catalog()
    configured = {str(item["source"]) for item in catalog if item.get("configured")}
    sources_ready = bool(configured)
    pending = [
        f"{item['label']}:{item['config_hint']}"
        for item in catalog
        if not item.get("configured")
    ]
    labels = {str(item["source"]): str(item["label"]) for item in catalog}

    steps = [
        {
            "key": "workspace",
            "title": "建工作区",
            "done": True,
            "detail": slug,
            "next": "",
        },
        {
            "key": "source",
            "title": "接入一个来源",
            "done": sources_ready,
            "detail": "、".join(sorted(labels.get(name, name) for name in configured)),
            "next": ""
            if sources_ready
            else (
                "打开「信号源」页查看并配置来源;缺的是:" + "、".join(pending[:3])
                if pending
                else "打开「插件」页安装并启用一个来源适配器,再按「信号源」页的提示配置"
            ),
        },
        {
            "key": "repo",
            "title": "接进一个仓库",
            "done": repos > 0,
            "detail": f"{repos} 个仓库",
            "next": "" if repos else "来源接通之后,去「仓库」页把仓库接进来 —— 接的那一刻会读一次它已有的议题",
        },
        {
            "key": "first-workflow",
            "title": "跑通第一条工作流",
            "done": kept_changes > 0,
            "detail": f"{issues} 条议题 / {changes} 条账",
            "next": ""
            if kept_changes > 0
            else "仓库接进来之后,它已有的议题会被读一次并排进议题板;新议题随投递进来",
        },
    ]
    return {
        "workspace": slug,
        "complete": all(step["done"] for step in steps),
        "steps": steps,
    }


__all__ = ["onboarding_status"]
