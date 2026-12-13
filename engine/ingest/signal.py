# engine/ingest/signal.py
"""信号归一化 —— 不同来源进来,同一种说法出去。

信号只说"哪里出了什么事",不说"该做什么"。动作属于 intent,不属于信号:
把它分开,issue 和监控才能走同一条链路,而平台不必理解任何一方的语法。

来源专有的字段(仓库名、告警标签)随信号一起交出去,由 intent 提供者决定用不用。
"""

from __future__ import annotations

import re
from typing import Any

SEVERITIES = ("critical", "medium", "low")

# 来源名是个标识,不是产品目录:小写字母、数字与 . _ -,最长 64。
# 不列白名单——列了就等于每接一个告警系统都要改一次核心。
# 这一份词法也被清单加载期用来校验 `source.name`(见 plugin_manager/manifest.py):
# 两处不一致时,同一个名字会在入队那一步才被拒。
SOURCE_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class SignalError(ValueError):
    """信号形状不合法。"""


def normalize(
    *,
    source: str,
    subject: str,
    title: str,
    detail: str = "",
    severity: str = "medium",
    ref: str = "",
    occurrence: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """组装一条信号。畸形直接抛,不做猜测性修补。

    `occurrence` 是"这一次发作"的身份:同一个 fingerprint 再次 firing 是另一件事。
    没有它的来源留空,入口按 ref 去重。
    """
    if not SOURCE_NAME.match(source or ""):
        raise SignalError(
            f"来源名不合规: {source!r}(小写字母、数字与 . _ -,最长 64)"
        )
    if not subject:
        raise SignalError("信号缺少 subject")
    if not title:
        raise SignalError("信号缺少 title")

    signal: dict[str, Any] = {
        "source": source,
        "subject": subject,
        "title": title,
        "detail": detail,
        "severity": severity if severity in SEVERITIES else "medium",
        "ref": ref,
        "occurrence": occurrence,
    }
    signal.update(extra or {})
    return signal


def from_issue(payload: dict[str, Any]) -> dict[str, Any]:
    """代码托管议题 / 评论载荷 → 信号。

    repo 与 issue_number 留在信号里:回评这种效果需要它们。
    trigger 记的是触发方式(issue 还是评论),不是来源。
    """
    repo = payload.get("repo_full_name")
    number = payload.get("issue_number")
    if not repo or number is None or not payload.get("source_adapter"):
        raise SignalError("议题载荷缺少 repo_full_name / issue_number 或 source_adapter")

    return normalize(
        source=str(payload.get("source_adapter") or ""),
        subject=f"{repo}#{number}",
        title=payload.get("title") or "",
        detail=payload.get("body") or "",
        severity=payload.get("severity") or "medium",
        ref=str(number),
        extra={
            "repo": repo,
            "issue_number": number,
            "trigger": payload.get("source", "issue"),
            "topic": payload.get("topic") or f"{repo}#{number}",
        },
    )


def from_github(payload: dict[str, Any]) -> dict[str, Any]:
    """兼容显式 GitHub 调用方;新代码请使用来源无关的 from_issue。"""
    return from_issue({**payload, "source_adapter": payload.get("source_adapter") or "github"})
