# engine/ai/automation.py
"""持续自动化:把「做一次」和「以后自动」拆成两件要不同授权的事。

「交给 AI 做一次」的授权只覆盖那一次计划 —— 计划结束,授权结束。想让它以后自己
动,得另走一条路:提一份持续自动化,写清愿意放权的能力、作用目标、额度与理由,
由持有 `automation.manage` 的人单独评审。这条分界不能靠界面上的一个复选框成立,
所以它在这里是另一份记录、另一条权限、另一行事件。

三件事各有判据:

- **范围**:只覆盖出口清单里真的存在的能力;名字指向删除、生产部署、审批或身份
  权限的能力永远不进自动名单(`_high_risk_name`),那些每次都要人。
- **额度**:每份持续自动化有动作数上限和一个窗口。窗口过了重新计数,额度用完就
  不再放行,回到等人 —— 没有"无限自主"。
- **批准**:批准者的权限必须已经覆盖这些能力各自需要的权限(`permission_for_tool`),
  放权不能超过他自己能做的事。批准这件事没有对应的出口能力,任何插件也不该声明
  它(`validate_capabilities` 直接拒绝 `automation.` 前缀进自动名单),所以 AI Run
  手里没有那条工具 —— 这条靠结构成立,不靠自觉。

放行只发生在风险结论是 `human` 的那一步:`block` 是核心硬规则(目标不明、撤销或
验证缺失、下游结果未知),持续自动化不覆盖它。`high` 也不覆盖 —— 不可逆、生产、
权限变化这些每次都要人。收窄的那一侧才是安全的那一侧。
"""

from __future__ import annotations

import json
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from engine.auth.keys import permission_for_tool
from engine.change_unit.risk import EXECUTE, HUMAN, RiskAssessment
from engine.shared.settings_store import create_settings_store

AUTOMATION_SCOPE = "ai-automations"

STATUS_PROPOSED = "proposed"
STATUS_ACTIVE = "active"
STATUS_PAUSED = "paused"
STATUS_REVOKED = "revoked"

MAX_ACTIONS_CEILING = 200
MAX_WINDOW_HOURS = 720

# 名字里带这些词的能力不进自动名单:它们是删除、生产部署、审批或身份权限。
# 与 `engine/change_unit/risk.py` 的启发式同一份判断,不另立一套。
_HIGH_RISK_WORDS = ("delete", "destroy", "production", "deploy", "approve", "iam")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _high_risk_name(capability: str) -> bool:
    name = capability.lower()
    return any(word in name for word in _HIGH_RISK_WORDS)


@dataclass
class Automation:
    """一份持续自动化。`capabilities` 是它放权的全部范围,不多不少。"""

    id: str
    tenant: str
    capabilities: list[str]
    reason: str
    binding: str = ""
    status: str = STATUS_PROPOSED
    proposed_by: str = ""
    # 从哪一次「交给 AI」提出来的;空 = 直接提的。留着是为了能回答"谁放的这个权"。
    origin_run: str = ""
    approved_by: str = ""
    max_actions: int = 20
    window_hours: int = 24
    used: int = 0
    window_started_at: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)

    def event(self, kind: str, detail: dict[str, Any] | None = None) -> None:
        self.events.append({"at": _now(), "kind": kind, "detail": dict(detail or {})})
        self.updated_at = _now()

    def _window_live(self, now: datetime | None = None) -> bool:
        if not self.window_started_at:
            return False
        try:
            started = datetime.fromisoformat(self.window_started_at)
        except ValueError:
            return False
        current = now or datetime.now(timezone.utc)
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        return current - started < timedelta(hours=max(1, int(self.window_hours)))

    def remaining(self, now: datetime | None = None) -> int:
        """这个窗口里还能自动做几次。窗口过了就是满额,不攒。"""
        if not self._window_live(now):
            return max(0, int(self.max_actions))
        return max(0, int(self.max_actions) - int(self.used))

    def spend(self) -> None:
        now = datetime.now(timezone.utc)
        if not self._window_live(now):
            self.window_started_at = now.isoformat()
            self.used = 0
        self.used += 1
        self.event("budget.used", {"used": self.used, "max_actions": self.max_actions})

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "remaining": self.remaining()}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Automation":
        data = dict(raw)
        data.pop("remaining", None)
        data["capabilities"] = list(data.get("capabilities") or [])
        return cls(**data)


class AutomationStore:
    def __init__(self, store: Any = None):
        self.store = store or create_settings_store()

    async def save(self, automation: Automation) -> None:
        await self.store.put(
            AUTOMATION_SCOPE,
            {automation.id: json.dumps(automation.to_dict(), ensure_ascii=False, sort_keys=True)},
            by=automation.approved_by or automation.proposed_by,
            tenant=automation.tenant,
        )

    async def get(self, tenant: str, automation_id: str) -> Automation | None:
        raw = ((await self.store.load()).get(tenant) or {}).get(AUTOMATION_SCOPE, {}).get(
            automation_id
        )
        if not raw:
            return None
        try:
            return Automation.from_dict(json.loads(raw))
        except (ValueError, TypeError) as exc:
            raise ValueError(f"持续自动化 {automation_id} 的持久化状态不可读") from exc

    async def list(self, tenant: str) -> list[Automation]:
        rows = ((await self.store.load()).get(tenant) or {}).get(AUTOMATION_SCOPE, {})
        out = []
        for automation_id, raw in rows.items():
            try:
                out.append(Automation.from_dict(json.loads(raw)))
            except (ValueError, TypeError) as exc:
                raise ValueError(f"持续自动化 {automation_id} 的持久化状态不可读") from exc
        return sorted(out, key=lambda item: item.created_at, reverse=True)

    async def cover(self, tenant: str, capability: str, binding: str) -> Automation | None:
        """这次这一步,有没有一份已批准、还有额度、目标也对得上的持续自动化。

        目标必须一模一样:一份批在 `prod` 上的持续自动化,不替 `staging` 放行。
        没有"通配目标"这一档 —— 那是把批一次当成批到处。
        """
        candidates = [
            item
            for item in await self.list(tenant)
            if item.status == STATUS_ACTIVE
            and capability in item.capabilities
            and item.binding == binding
            and item.remaining() > 0
        ]
        if not candidates:
            return None
        # 按 id 排序取第一个:同一能力有多份时选哪份不影响判据,但不能随存储顺序变。
        return sorted(candidates, key=lambda item: item.id)[0]

    async def spend(self, automation: Automation) -> Automation:
        automation.spend()
        await self.save(automation)
        return automation


_STORE: AutomationStore | None = None


def default_store() -> AutomationStore:
    """进程内一份。测试与路由都从这里拿,换后端由 settings store 决定。"""
    global _STORE
    if _STORE is None:
        _STORE = AutomationStore()
    return _STORE


def reset_store() -> None:
    global _STORE
    _STORE = None


def validate_capabilities(capabilities: list[str]) -> list[str]:
    """提议时能判的都判掉:空、重复、名字指向高危的。**

    这里不查注册表:提议那一刻能力可能还没装上,而"装上以后再提"不该是前提。
    真装上没有,批准时才说 —— 那时注册表是当前事实。
    """
    cleaned: list[str] = []
    for raw in capabilities or []:
        name = str(raw or "").strip()
        if not name:
            continue
        if name.startswith("automation."):
            raise ValueError("持续自动化不能把自动化本身列进自动名单:那等于放权无止境")
        if _high_risk_name(name):
            raise ValueError(f"{name} 每次都要人:删除、生产部署、审批与身份权限不进自动名单")
        if name not in cleaned:
            cleaned.append(name)
    if not cleaned:
        raise ValueError("至少要列出愿意自动执行的一个能力")
    return cleaned


def propose(
    *,
    tenant: str,
    capabilities: list[str],
    reason: str,
    binding: str = "",
    proposed_by: str = "",
    origin_run: str = "",
    max_actions: int = 20,
    window_hours: int = 24,
) -> Automation:
    text = str(reason or "").strip()
    if not text:
        raise ValueError("持续自动化要写清理由:以后没人守在旁边,理由就是唯一的说明书")
    actions = int(max_actions)
    hours = int(window_hours)
    if not 1 <= actions <= MAX_ACTIONS_CEILING:
        raise ValueError(f"动作上限要在 1 到 {MAX_ACTIONS_CEILING} 之间")
    if not 1 <= hours <= MAX_WINDOW_HOURS:
        raise ValueError(f"窗口要在 1 到 {MAX_WINDOW_HOURS} 小时之间")
    automation = Automation(
        id=secrets.token_urlsafe(12),
        tenant=tenant,
        capabilities=validate_capabilities(capabilities),
        reason=text,
        binding=str(binding or ""),
        proposed_by=str(proposed_by or ""),
        origin_run=str(origin_run or ""),
        max_actions=actions,
        window_hours=hours,
    )
    automation.event(
        "automation.proposed",
        {
            "capabilities": automation.capabilities,
            "binding": automation.binding,
            "origin_run": automation.origin_run,
            "max_actions": actions,
            "window_hours": hours,
        },
    )
    return automation


def _known_capabilities(registry: Any) -> set[str]:
    """这个部署里真有的能力:声明过效果的,加上清单里以 .read 结尾的。

    与出口清单同一份事实:批准时用得上、AI 能点到的就是这些。
    """
    known = set(registry.declared_effects())
    for name in getattr(registry, "names", lambda: [])():
        manifest = registry.manifest(name)
        known |= set(getattr(manifest, "capabilities", []) or [])
    return known


def _held(actor: Any, permission: str) -> bool:
    """这个人自己有没有这条权限。没开鉴权的部署(actor 为空)按有处理。"""
    if actor is None:
        return True
    permissions = set(getattr(actor, "permissions", frozenset()) or frozenset())
    if permissions:
        return permission in permissions
    # 静态令牌没有权限集,只有 read/operate;口径与 `engine/agent/console.py` 一致
    from engine.auth import PERMISSIONS, READ_PERMISSIONS

    scoped = getattr(actor, "scope", "read")
    return permission in (PERMISSIONS if scoped == "operate" else READ_PERMISSIONS)


def approve(
    automation: Automation,
    *,
    actor: Any,
    registry: Any,
    approver: str = "",
) -> Automation:
    """批准。放权不能超过批准者自己能做的事,也不能放给装不上的能力。"""
    if automation.status not in (STATUS_PROPOSED, STATUS_PAUSED):
        raise ValueError(f"这份持续自动化当前是 {automation.status},不能批准")
    known = _known_capabilities(registry)
    missing = [name for name in automation.capabilities if name not in known]
    if missing:
        raise ValueError(f"这个部署里没有声明这些能力:{'、'.join(missing)}")
    overreach = [
        name
        for name in automation.capabilities
        if not _held(actor, permission_for_tool(name))
    ]
    if overreach:
        raise ValueError(
            f"权限不足:你自己没有 {'、'.join(overreach)} 对应的权限,不能把它们放给自动化"
        )
    automation.status = STATUS_ACTIVE
    automation.approved_by = str(approver or "")
    automation.event(
        "automation.approved",
        {
            "by": automation.approved_by,
            "capabilities": automation.capabilities,
            "max_actions": automation.max_actions,
            "window_hours": automation.window_hours,
            "origin_run": automation.origin_run,
        },
    )
    return automation


def pause(automation: Automation, *, approver: str = "") -> Automation:
    if automation.status != STATUS_ACTIVE:
        raise ValueError(f"这份持续自动化当前是 {automation.status},不能暂停")
    automation.status = STATUS_PAUSED
    automation.event("automation.paused", {"by": str(approver or "")})
    return automation


def revoke(automation: Automation, *, approver: str = "") -> Automation:
    """撤销是终局:要恢复就重新提一份,那条链上会有离开的头和回来的头。"""
    if automation.status == STATUS_REVOKED:
        raise ValueError("这份持续自动化已经撤销")
    automation.status = STATUS_REVOKED
    automation.event("automation.revoked", {"by": str(approver or "")})
    return automation


def apply_automation(assessment: RiskAssessment, automation: Automation) -> RiskAssessment:
    """按一份已批准的持续自动化,把 `human` 改成 `execute` 并留下来源。

    `block` 不动,`high` 不动:前者是核心硬规则,后者每次都要人。改出来的结论
    把来源排在最后,读的人能一眼看出"这一步是那份自动化放行的"。
    """
    if assessment.decision != HUMAN or assessment.level == "high":
        return assessment
    return RiskAssessment(
        level=assessment.level,
        decision=EXECUTE,
        reason=f"持续自动化 {automation.id} 已批准这一类变更,本窗口还剩 {automation.remaining()} 次",
        sources=[
            *assessment.sources,
            {
                "origin": "automation",
                "decision": EXECUTE,
                "reason": automation.reason,
                "automation": automation.id,
                "approved_by": automation.approved_by,
                "remaining": automation.remaining(),
            },
        ],
        retry=assessment.retry,
        allow_write=True,
    )


__all__ = [
    "AUTOMATION_SCOPE",
    "Automation",
    "AutomationStore",
    "MAX_ACTIONS_CEILING",
    "MAX_WINDOW_HOURS",
    "STATUS_ACTIVE",
    "STATUS_PAUSED",
    "STATUS_PROPOSED",
    "STATUS_REVOKED",
    "apply_automation",
    "approve",
    "default_store",
    "pause",
    "propose",
    "reset_store",
    "revoke",
    "validate_capabilities",
]
