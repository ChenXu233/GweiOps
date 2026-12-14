# tests/test_integration/test_duplicate_in_triage.py
"""判重进主链路:感知那一步把同仓库已有的议题一并交给 sensor。

判据三条,都钉在"结论是真的还是没查过"这件事上:

1. 同仓库已有议题时,它有对照物,判出 `is_duplicate` + `method`;
2. 没有对照物时如实回 `skipped`,不拿空列表算出一个"不重复";
3. 取不到对照物(库读不到、没有仓库)不拦住感知——判重是感知的一部分,不是前提。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import engine.workflows.pipeline as pipeline_module
from plugins.builtin.agents.sensor.plugin import SensorAgent


def _sensor():
    sensor = SensorAgent.__new__(SensorAgent)
    sensor.llm = MagicMock()
    sensor.llm.call = AsyncMock(
        return_value=SimpleNamespace(content="分析", tokens_used=3)
    )
    from plugins.builtin.agents.sensor.completeness import CompletenessChecker
    from plugins.builtin.agents.sensor.labeler import LabelGenerator

    sensor.labeler = LabelGenerator()
    sensor.completeness = CompletenessChecker()
    sensor.embedding = SimpleNamespace(configured=False)
    from plugins.builtin.agents.sensor.duplicate import DuplicateDetector

    sensor.duplicate = DuplicateDetector()
    return sensor


def test_matching_issue_is_reported_as_a_duplicate():
    """有对照物就真的判:一模一样的标题与正文算重复,并说出用的是哪一档。"""
    sensor = _sensor()
    result = asyncio.run(
        sensor.handle_event(
            "issue.created",
            {
                "issue": {"title": "登录页白屏", "body": "刷新后一直白屏"},
                "existing_issues": [
                    {"id": 7, "title": "登录页白屏", "body": "刷新后一直白屏"},
                    {"id": 9, "title": "导出 CSV 少一行", "body": "月末报表少最后一行"},
                ],
            },
        )
    )

    duplicate = result["duplicate"]
    assert duplicate["is_duplicate"] is True
    assert duplicate["similar_issue_id"] == 7
    assert duplicate["method"] in ("text", "vector")


def test_no_comparison_set_is_skipped_not_reported_as_not_a_duplicate():
    """"不重复"在没查过的时候是不成立的,所以没对照物就回 skipped。"""
    sensor = _sensor()
    result = asyncio.run(
        sensor.handle_event(
            "issue.created", {"issue": {"title": "t", "body": "b"}}
        )
    )

    assert result["duplicate"]["status"] == "skipped"
    assert "is_duplicate" not in result["duplicate"]


def test_a_duplicate_shows_up_in_the_reply_but_a_clean_issue_does_not():
    """回评里只有真的查出重复才写这一节——没查过不该写"不重复"。"""
    sensor = _sensor()
    clean = asyncio.run(
        sensor.handle_event(
            "issue.created",
            {
                "issue": {"title": "全新的问题", "body": "从前没见过"},
                "existing_issues": [{"id": 7, "title": "另一个问题", "body": "完全无关"}],
            },
        )
    )
    dup = asyncio.run(
        sensor.handle_event(
            "issue.created",
            {
                "issue": {"title": "登录页白屏", "body": "刷新后一直白屏"},
                "existing_issues": [{"id": 7, "title": "登录页白屏", "body": "刷新后一直白屏"}],
            },
        )
    )

    assert "重复" not in clean["reply"]
    assert "#7" in dup["reply"]


def test_triage_hands_the_siblings_to_the_sensor():
    """感知那一步把同仓库已有议题交给 sensor:不带对照物进不了判重。"""
    sensor = AsyncMock()
    sensor.handle_event = AsyncMock(return_value={"status": "ok", "reply": "r"})

    with patch.object(pipeline_module, "_sibling_issues", AsyncMock(return_value=[{"id": 7, "title": "t", "body": "b"}])), \
         patch.object(pipeline_module, "get_sensor", lambda **_: sensor):
        asyncio.run(
            pipeline_module._analyze_via_sensor(
                {
                    "tenant_slug": "default",
                    "title": "T",
                    "body": "B",
                    "repo_full_name": "acme/api",
                    "source_adapter": "github",
                    "issue_number": 8,
                }
            )
        )

    data = sensor.handle_event.await_args.args[1]
    assert data["existing_issues"] == [{"id": 7, "title": "t", "body": "b"}]


def test_triage_without_siblings_leaves_the_key_out():
    """没有对照物就不带这把键:带一个空列表等于告诉 sensor「查过了,不重复」。"""
    sensor = AsyncMock()
    sensor.handle_event = AsyncMock(return_value={"status": "ok", "reply": "r"})

    with patch.object(pipeline_module, "_sibling_issues", AsyncMock(return_value=[])), \
         patch.object(pipeline_module, "get_sensor", lambda **_: sensor):
        asyncio.run(
            pipeline_module._analyze_via_sensor(
                {"tenant_slug": "default", "title": "T", "body": "B", "issue_number": 8}
            )
        )

    data = sensor.handle_event.await_args.args[1]
    assert "existing_issues" not in data


def test_a_database_failure_does_not_block_the_analysis():
    """取不到对照物不拦住感知——判重是感知的一部分,不是前提。"""
    with patch.object(
        pipeline_module, "async_session_factory", side_effect=RuntimeError("库挂了")
    ):
        assert asyncio.run(
            pipeline_module._sibling_issues(
                {"tenant_slug": "default", "repo_full_name": "acme/api", "issue_number": 8}
            )
        ) == []


@pytest.mark.parametrize("payload", [{}, {"issue_number": 8}])
def test_no_tenant_or_number_means_no_lookup(payload):
    assert asyncio.run(pipeline_module._sibling_issues(payload)) == []
