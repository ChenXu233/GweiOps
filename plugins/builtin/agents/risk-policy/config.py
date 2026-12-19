# plugins/builtin/agents/risk-policy/config.py
"""风险策略的配置:一张规则表,加一个冻结窗。

两者都是**只能收紧**的:规则表能抬高等级、能要人、能阻断;冻结窗在窗口里一律阻断。
放宽不在这里做——核心那侧的合并顺序(`engine/change_unit/risk.py`)已经把插件放在
"只能往上抬"的位置,所以这个包不必也不该去表达"这一步其实没关系"。
"""

from __future__ import annotations

from typing import Any

import yaml
from pydantic import BaseModel, Field

from engine.shared.config import config

LEVELS = ("read", "draft", "propose", "reversible", "high", "unknown")
DECISIONS = ("execute", "human", "block")


class RiskPolicySettings(BaseModel):
    freeze_until: str = Field(
        "",
        description=(
            "变更冻结窗的结束时间(ISO 8601,例如 2026-12-31T23:59:59+08:00)。"
            "窗口内所有写操作一律 block;留空 = 不冻结"
        ),
        json_schema_extra={"expose": "always"},
    )
    rules: str = Field(
        "",
        description=(
            "规则表(YAML 列表)。每条形如 - match: \"deploy.*\" / level: high / "
            "decision: human / reason: 生产部署要人点;match 是对能力名的通配符"
        ),
        json_schema_extra={"expose": "always", "multiline": True},
    )


class RiskPolicyConfig:
    SCOPE_NAME = "risk-policy"
    SCOPE_PREFIX = "RISK_POLICY_"

    def __init__(self, values: dict[str, Any] | None = None) -> None:
        config.register_model_scope(
            self.SCOPE_NAME,
            RiskPolicySettings,
            prefix=self.SCOPE_PREFIX,
            owner="risk-policy",
        )
        if values is None:
            values = config.get_scope_config(
                self.SCOPE_NAME, config.settings.default_tenant_slug
            )
        self._settings = RiskPolicySettings(**{k: v for k, v in values.items() if v != ""})

    @property
    def freeze_until(self) -> str:
        return str(self._settings.freeze_until or "").strip()

    @property
    def rules_text(self) -> str:
        return str(self._settings.rules or "")

    def validate(self) -> list[str]:
        return config.validate_scope(self.SCOPE_NAME, config.settings.default_tenant_slug)


def parse_rules(text: str) -> list[dict[str, str]]:
    """把规则表读出来。写错了当场说清哪一条、哪个字段——不静默丢掉一条规则。

    一条读不出来的规则等于"这条规矩不存在",而它看上去明明写在配置里。这类
    "写了却没生效"的最难发现,所以在加载这一层就判死。
    """
    if not text.strip():
        return []
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"规则表不是合法 YAML:{exc}") from exc
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("规则表必须是一个列表,每条形如 - match: \"deploy.*\"")
    rules: list[dict[str, str]] = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {index} 条规则必须是映射")
        unknown = sorted(set(item) - {"match", "level", "decision", "reason"})
        if unknown:
            raise ValueError(f"第 {index} 条规则有不认识的字段:{', '.join(unknown)}")
        match = str(item.get("match") or "").strip()
        if not match:
            raise ValueError(f"第 {index} 条规则没有 match(能力名的通配符)")
        rule = {"match": match}
        level = str(item.get("level") or "").strip()
        if level:
            if level not in LEVELS:
                raise ValueError(
                    f"第 {index} 条规则的 level 是 {level!r};只能是 {'/'.join(LEVELS)}"
                )
            rule["level"] = level
        decision = str(item.get("decision") or "").strip()
        if decision:
            if decision not in DECISIONS:
                raise ValueError(
                    f"第 {index} 条规则的 decision 是 {decision!r};只能是 {'/'.join(DECISIONS)}"
                )
            rule["decision"] = decision
        reason = str(item.get("reason") or "").strip()
        if reason:
            rule["reason"] = reason
        if len(rule) == 1:
            raise ValueError(
                f"第 {index} 条规则只写了 match;至少要给 level 或 decision 之一,否则它什么也不做"
            )
        rules.append(rule)
    return rules
