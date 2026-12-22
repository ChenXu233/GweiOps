# tests/test_integration/test_platform_alerts.py
"""平台自己的告警规则:指标名必须是真有的那些。

`deploy/alertmanager/rules.yml` 从前只有一条 `vector(1) > 0` 的验收假告警 ——
采了指标、没有一条规则在看它,等于采了没人看。判据三条:规则文件能解析、
验收那条还在(别的用例指着它)、平台那组的每条 alert 引用的指标名在仓库里
真的被 increment 过(不是编出来的名字)。
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
RULES = ROOT / "deploy/alertmanager/rules.yml"

# expr 里会出现的算子与保留字:不是指标名。
_NOT_METRICS = {"vector", "increase", "up", "job", "for", "by", "sum", "rate"}


def _rules() -> dict[str, list[dict]]:
    config = yaml.safe_load(RULES.read_text(encoding="utf-8"))
    return {group["name"]: group["rules"] for group in config["groups"]}


def _incremented_names() -> set[str]:
    names: set[str] = set()
    for base in ("engine", "plugins"):
        for path in (ROOT / base).rglob("*.py"):
            if ".venv" in path.parts or "__pycache__" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            names.update(re.findall(r'\b([a-z][a-z0-9_]+_total)\b', text))
            names.update(re.findall(r'observe\(\s*"([a-z][a-z0-9_]+)"', text))
    return names


def test_the_acceptance_rule_is_still_there():
    alerts = [rule["alert"] for rules in _rules().values() for rule in rules]
    assert "GweiAcceptanceHighMemory" in alerts


def test_the_platform_group_covers_real_metric_names():
    known = _incremented_names()
    group = _rules().get("gwei-platform")
    assert group, "平台那组告警规则没了"
    assert len(group) >= 3

    for rule in group:
        expr = str(rule["expr"])
        used = set(re.findall(r"\b([a-z][a-z0-9_]+)\b", expr)) - _NOT_METRICS
        metric_like = {name for name in used if name.endswith(("_total", "_seconds"))}
        if "up{" in expr:
            continue  # Prometheus 自己的 up:抓不到就是抓不到
        assert metric_like, f"{rule['alert']} 的 expr 里没有指标名:{expr}"
        unknown = sorted(name for name in metric_like if name not in known)
        assert not unknown, f"{rule['alert']} 引用了不存在的指标:{unknown}"
