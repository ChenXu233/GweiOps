# tests/test_integration/test_issue_to_pr.py
"""议题到 PR:补丁必须是可提交的真实文件,意图层才提 pr.open。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plugins/builtin/agents/intent-builder"))

import importlib.util

def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ROOT = Path(__file__).resolve().parents[2]
FIXER = _load("fixer_files_generator", ROOT / "plugins/builtin/agents/fixer/files_generator.py")
parse_files = FIXER.parse_files


def _signal(number: int = 12) -> dict:
    return {"repo": "ChenXu233/GweiOps", "issue_number": number, "title": "新增验收记录"}


def _effects(patches: list[dict]) -> list[tuple[str, dict]]:
    module = _load("intent_builder_plugin", ROOT / "plugins/builtin/agents/intent-builder/plugin.py")
    intent = module.IntentBuilder._assemble(_signal(), {"labels": []}, patches)
    return [(item["capability"], item["args"]) for item in intent["effects"]]


def test_parse_files_keeps_only_safe_paths():
    reply = """{"files": [
        {"path": "docs/a.md", "content": "hello"},
        {"path": "/etc/passwd", "content": "x"},
        {"path": "../escape.md", "content": "x"},
        {"path": "docs/b.md", "content": 42}
    ], "summary": "加两份文档"}"""
    parsed = parse_files(reply)
    assert [item["path"] for item in parsed["files"]] == ["docs/a.md"]
    assert parsed["summary"] == "加两份文档"


def test_parse_files_rejects_non_json_without_inventing_changes():
    parsed = parse_files("我建议这样改:加一个函数")
    assert parsed["files"] == []
    assert "没有给出" in parsed["summary"]


def test_files_produce_a_pull_request_effect():
    patches = [{"type": "PROPER", "files": [{"path": "docs/a.md", "content": "hi"}], "description": "加文档"}]
    effects = _effects(patches)
    capabilities = [cap for cap, _ in effects]
    assert capabilities == ["comment.create", "pr.open"]
    args = dict(effects)["pr.open"]
    assert args["repo"] == "ChenXu233/GweiOps"
    assert args["head"] == "gwei/fix-12"
    assert args["files"] == [{"path": "docs/a.md", "content": "hi"}]
    assert "#12" in args["title"]


def test_suggestions_without_files_never_open_a_pull_request():
    effects = _effects([{"type": "HOTFIX", "diff": "--- a/x\n+++ b/x", "description": "建议"}])
    assert [cap for cap, _ in effects] == ["comment.create"]


def test_fixer_without_model_reports_no_change(monkeypatch):
    from plugins.builtin.agents.fixer import plugin as module

    agent = module.FixerAgent()

    async def fake_generate(**kwargs):
        return {"files": [], "summary": "没有配置模型,本次不产出改动"}

    monkeypatch.setattr(module, "generate_files", fake_generate)
    result = asyncio.run(
        agent.execute_task(
            "generate_patches",
            {"repo": "ChenXu233/GweiOps", "issue_number": 12, "title": "t", "body": "b"},
        )
    )
    assert result["patches"] == []
    assert "模型" in result["reason"]

def test_check_facts_say_exactly_what_was_verified():
    from engine.workflows.pipeline import _pull_check_facts

    class Provider:
        def __init__(self, data):
            self.data = data

        async def list_checks(self, repo, ref):
            return self.data

    async def run(data):
        return await _pull_check_facts(Provider(data), "ChenXu233/GweiOps", {"head_sha": "abc"})

    passed = asyncio.run(run({"total": 1, "passed": 1, "failed": 0, "pending": 0}))
    assert passed["verdict"] == "passed"
    assert passed["summary"] == "PR 已创建,真实检查已通过"

    failed = asyncio.run(run({"total": 1, "passed": 0, "failed": 1, "pending": 0}))
    assert failed["summary"] == "PR 已创建,检查未通过"

    none = asyncio.run(run({"total": 0, "passed": 0, "failed": 0, "pending": 0}))
    assert none["verdict"] == "none"
    assert none["summary"] == "PR 已创建,代码未验证"

    class Broken:
        async def list_checks(self, repo, ref):
            raise RuntimeError("no permission")

    unknown = asyncio.run(_pull_check_facts(Broken(), "ChenXu233/GweiOps", {"head_sha": "abc"}))
    assert unknown["known"] is False
    assert "no permission" in unknown["reason"]

    no_sha = asyncio.run(_pull_check_facts(Provider({}), "ChenXu233/GweiOps", {}))
    assert no_sha["known"] is False
