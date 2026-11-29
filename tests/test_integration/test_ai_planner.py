# tests/test_integration/test_ai_planner.py
"""ai.plan 的内置提供者:重点不是计划写得多好,是它写不出来的时候不编。"""

from __future__ import annotations

import asyncio
import json

from types import SimpleNamespace

import pytest

from engine.llm.client import LLMCallResult

MENU = {
    "compose.scale": {
        "label": "调整 compose 服务副本数",
        "args": ["project_dir", "service", "replicas"],
    },
    "comment.create": {
        "label": "在 Issue / PR 上发一条评论",
        "args": ["repo", "issue_number", "body"],
    },
}


class FakeLLM:
    def __init__(self, content: str, model: str = "fake") -> None:
        self.content = content
        self.model = model

    async def call(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        return LLMCallResult(content=self.content, tokens_used=7, model=self.model)


class Registry:
    """names/manifest 模拟 platform-mcp 这类只读提供者被装着的部署。"""

    def declared_effects(self):
        return MENU

    def names(self):
        return ["platform-mcp"]

    def manifest(self, name):
        return SimpleNamespace(capabilities=["changes.read"])


def _planner(content: str, model: str = "fake"):
    import importlib

    module = importlib.import_module("plugins.builtin.agents.planner.plugin")
    return module.AIPlannerAgent(llm_service=FakeLLM(content, model), registry=Registry())


def _plan(planner, params=None):
    return asyncio.run(planner.plan(params or {"goal": "看一眼 web 服务,抄送在议题上"}))


def test_plan_keeps_only_declared_capabilities_and_args():
    raw = {
        "steps": [
            {"id": "look", "capability": "changes.read", "args": {}, "risk": "read"},
            {
                "id": "scale",
                "capability": "compose.scale",
                "args": {"service": "web", "replicas": 4, "imagined": True},
                "risk": "reversible",
            },
            {"id": "ghost", "capability": "deploy.production", "args": {}, "risk": "high"},
        ]
    }
    result = _plan(_planner(json.dumps(raw)))
    capabilities = [step["capability"] for step in result["steps"]]
    # 声明过的全保留(含只读);没声明过的不进计划
    assert capabilities == ["changes.read", "compose.scale"]
    # 参数只留声明过的名字
    assert result["steps"][1]["args"] == {"service": "web", "replicas": 4}
    assert result["model"] == "fake"
    assert result["usage"]["tokens_used"] == 7


def test_plan_reports_dropped_capabilities_in_usage():
    raw = {"steps": [{"id": "s", "capability": "no.such.thing", "args": {}}]}
    result = _plan(_planner(json.dumps(raw)))
    assert result["steps"] == []
    assert result["usage"]["dropped_capabilities"] == "no.such.thing"


def test_empty_plan_is_a_legal_answer():
    result = _plan(_planner(json.dumps({"steps": []})))
    assert result["steps"] == []


def test_gibberish_raises_instead_of_fabricating():
    with pytest.raises(ValueError):
        _plan(_planner("抱歉,我不能输出 JSON。"))


def test_no_capabilities_at_all_is_a_clear_error():
    import importlib

    module = importlib.import_module("plugins.builtin.agents.planner.plugin")
    planner = module.AIPlannerAgent(
        llm_service=FakeLLM("{}"),
        registry=SimpleNamespace(declared_effects=lambda: {}, names=lambda: [], manifest=lambda n: None),
    )
    with pytest.raises(ValueError, match="没有声明过任何能力"):
        asyncio.run(planner.plan({"goal": "随便做点什么"}))


def test_empty_goal_is_rejected_before_any_call():
    planner = _planner(json.dumps({"steps": []}))
    with pytest.raises(ValueError, match="goal"):
        _plan(planner, {"goal": "   "})
