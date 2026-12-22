# plugins/builtin/agents/risk-policy/plugin.py
"""风险策略 —— 给"这一步该不该自动做"补上规则层。

核心那半边已经写完了(`engine/change_unit/risk.py`):按核心、资源、插件、启发式、
Bundle、回退六个来源合并,而且只能收紧。缺的一直是**插件**那一格:没人给任何
能力写过一条规则,`risk.assess` 全仓 0 个提供者。

这个包提供两样能被写进配置的东西:

- **规则表**:能力名通配符 → 等级 / 决定 / 理由。`deploy.*` 要人点,`iam.*` 直接拒,
  `compose.scale` 只在生产要人;
- **冻结窗**:一个到期时间。窗口内一切都 block —— 出事的时候先踩刹车,再问为什么。

两样都只往收紧的方向走。插件说不出"这一步其实没关系":核心的合并顺序不给它这个
位置,放宽要在资源策略或 Bundle 上限那一层做,那里有它自己的证据链。
"""

from __future__ import annotations

from datetime import datetime, timezone
from fnmatch import fnmatch
from typing import Any, Dict

from engine.change_unit.risk import RANK
from engine.plugin_manager.base import PluginBase

from .config import RiskPolicyConfig, parse_rules

BLOCK = "block"
HUMAN = "human"


def _stricter(left: str, right: str) -> str:
    """两个等级取更严的那个。认不出的名字按 unknown 算,不按最低算。"""
    left = left if left in RANK else "unknown"
    right = right if right in RANK else "unknown"
    return left if RANK[left] >= RANK[right] else right


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_moment(text: str) -> datetime:
    """读一个时刻。没带时区的按 UTC 算,不当成本地时间——两台机器时区不同时
    同一个冻结窗会有两种解释。"""
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


class RiskPolicyAgent(PluginBase):
    """规则表 + 冻结窗。没有配置时什么也不做,核心按它自己的启发式走。"""

    # 策略不针对某个下游目标:同一个部署里,一部手机的规则管所有仓库。
    # (按目标分策略仍然是可能的:再多挂一个实例并声明 binding,精确匹配优先。)
    binding = ""
    tenant = ""

    def __init__(self, config: RiskPolicyConfig | None = None, clock: Any = None) -> None:
        self.config = config or RiskPolicyConfig()
        self._clock = clock or _now

    def configure(self, scope: str, values: dict[str, Any], missing: list[str]) -> None:
        """核心推下来的配置:改完规则表或冻结窗当场生效,不用重启。"""
        if scope != RiskPolicyConfig.SCOPE_NAME:
            return
        self.config = RiskPolicyConfig(values)

    async def on_startup(self) -> None:
        # 人可能刚改完规则:重建一次,不用重启。
        self.config = RiskPolicyConfig()

    async def on_shutdown(self) -> None:
        return None

    async def health_check(self) -> bool:
        """配置读得出来就算健康。读不出来不是"坏了",但那一步要人点,见 assess。"""
        try:
            self._load()
        except ValueError:
            return False
        return True

    async def handle_event(self, event: str, data: Dict[str, Any]) -> Dict[str, Any]:
        return {"status": "ignored", "event": event}

    async def execute_task(self, task: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if task != "assess":
            return {"status": "error", "message": f"Unknown task: {task}"}
        return self.assess(params)

    def _load(self) -> tuple[list[dict[str, str]], datetime | None]:
        """读出规则与冻结窗。写错的配置在这里抛,由核心记成"可选插件不可用"。"""
        rules = parse_rules(self.config.rules_text)
        freeze = self.config.freeze_until
        until = None
        if freeze:
            try:
                until = _parse_moment(freeze)
            except ValueError as exc:
                raise ValueError(
                    f"冻结窗 risk-policy.freeze_until 读不出来({freeze!r}):{exc};"
                    "按 ISO 8601 写,例如 2026-12-31T23:59:59+08:00"
                ) from exc
        return rules, until

    def assess(self, params: dict[str, Any]) -> dict[str, Any]:
        capability = str(params.get("capability") or "")
        rules, until = self._load()
        reasons: list[str] = []
        level = str(params.get("level") or "unknown")
        decision = str(params.get("decision") or HUMAN)

        if until is not None and self._clock() < until:
            # 冻结窗优先于一切:窗口里没有"这一步比较安全"这种东西。
            return {
                "level": _stricter(level, "high"),
                "decision": BLOCK,
                "reason": f"变更冻结窗内(到 {until.isoformat()}),一律不自动执行",
            }

        for rule in rules:
            if not fnmatch(capability, rule["match"]):
                continue
            if rule.get("level"):
                level = _stricter(level, rule["level"])
            if rule.get("decision") == BLOCK:
                decision = BLOCK
            elif rule.get("decision") == HUMAN and decision != BLOCK:
                decision = HUMAN
            reasons.append(rule.get("reason") or f"命中规则 {rule['match']}")

        if not reasons:
            # 一条也没命中:什么都不改。核心会把它记成"插件没提高等级"。
            return {
                "level": level,
                "decision": decision,
                "reason": f"规则表里没有匹配 {capability} 的条目",
            }

        # 等级高到 high 时不允许自动执行,和核心那条兜底一致:规则表给了 high
        # 却忘了写 decision 时,不该因为"忘了写"就放行。
        if RANK.get(level, 0) >= RANK["high"] and decision != BLOCK:
            decision = HUMAN
        return {"level": level, "decision": decision, "reason": "；".join(reasons)}


__all__ = ["RiskPolicyAgent", "BLOCK", "HUMAN"]
