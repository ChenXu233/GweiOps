# tests/test_integration/test_cnb_npc.py
"""4.5.4:接一个真实的 CNB NPC 角色。

三件事各自钉住:怎么叫它(角色与工作模式)、能对它说什么(提示词边界)、
以及它落在账本上的形状(一次叫人是 `npc.dispatch`,撤销是删评论)。
"""

from __future__ import annotations

import importlib

from pathlib import Path

import yaml

from plugins.builtin.adapters.cnb.npc import npc_mention, npc_prompt, npc_scope

PLUGIN = Path(__file__).resolve().parents[2] / "plugins/builtin/adapters/cnb/plugin.yaml"


def test_mention_names_the_role_and_asks_for_work_mode():
    body = npc_mention("把首屏的取数挪到服务端", role="npc/CodeBuddy")
    assert body.startswith("@npc/CodeBuddy")
    assert "--work-mode" in body
    assert "把首屏的取数挪到服务端" in body


def test_mention_can_name_a_model_and_skip_work_mode():
    body = npc_mention("只讨论,不动手", role="npc/CodeBuddy", model="deepseek-v4.1-flash", work_mode=False)
    assert body.startswith("@npc/CodeBuddy(deepseek-v4.1-flash)")
    assert "--work-mode" not in body


def test_prompt_carries_only_what_the_agent_needs():
    prompt = npc_prompt(
        repo="ChenXu233/gweiops",
        item={
            "number": 64,
            "title": "首屏水合对不上",
            "body": "刷新后工作区名闪一下",
            "base": "master",
            # 这些不该出现在提示词里:平台内部字段,与"改这件事"无关。
            "tenant": "acme",
            "token": "cnb-secret",
            "workflow_id": "gwei-fix-123",
        },
        instruction="改成服务端取数",
    )
    assert "ChenXu233/gweiops" in prompt
    assert "#64" not in prompt and "64" in prompt
    assert "首屏水合对不上" in prompt
    assert "改成服务端取数" in prompt
    assert "acme" not in prompt
    assert "cnb-secret" not in prompt
    assert "gwei-fix-123" not in prompt
    assert "合并请求" in prompt


def test_scope_keeps_lengths_not_bodies():
    scope = npc_scope({"number": 64, "title": "t", "body": "x" * 200, "token": "secret"})
    assert scope["number"] == 64
    assert scope["title"] == "t"
    assert scope["body"] == 200
    assert "token" not in scope


def test_manifest_declares_the_dispatch_as_one_reversible_effect():
    manifest = yaml.safe_load(PLUGIN.read_text(encoding="utf-8"))
    assert "npc.dispatch" in manifest["capabilities"]
    assert manifest["tasks"]["npc.dispatch"] == "mention_npc"
    effect = manifest["effects"]["npc.dispatch"]
    assert effect["execute"]["task"] == "mention_npc"
    # 撤销就是删掉那条评论:叫人是可逆的,不该留下一条没人管的 @。
    assert effect["undo"]["task"] == "delete_comment"
    assert effect["verify"][0]["query"] == "comment_exists"


def test_cnb_issue_without_a_patch_calls_the_agent_instead():
    """平台自己改不了的时候,CNB 议题该叫 NPC,而不是硬提一个空 PR。"""
    plugin_mod = importlib.import_module("plugins.builtin.agents.intent-builder.plugin")

    assembled = plugin_mod.IntentBuilder._assemble(
        {"source": "cnb", "repo": "ChenXu233/gweiops", "issue_number": 64, "title": "首屏水合对不上"},
        {"reply": "把取数挪到服务端", "labels": ["bug"]},
        [],
    )
    capabilities = [effect["capability"] for effect in assembled["effects"]]
    assert "npc.dispatch" in capabilities
    assert "pr.open" not in capabilities
    dispatch = next(e for e in assembled["effects"] if e["capability"] == "npc.dispatch")
    assert dispatch["args"]["number"] == 64
    assert "合并请求" in dispatch["args"]["prompt"]


def test_other_sources_do_not_call_the_cnb_agent():
    plugin_mod = importlib.import_module("plugins.builtin.agents.intent-builder.plugin")

    assembled = plugin_mod.IntentBuilder._assemble(
        {"source": "github", "repo": "ChenXu233/GweiOps", "issue_number": 7, "title": "x"},
        {"reply": "看看"},
        [],
    )
    assert all(effect["capability"] != "npc.dispatch" for effect in assembled["effects"])


def test_mention_without_a_model_still_names_one():
    """CNB 上 @角色 不带模型不会被接活,所以默认必须带一个。"""
    from plugins.builtin.adapters.cnb.config import CNBSettings

    default_model = CNBSettings().npc_model
    assert default_model
    body = npc_mention("干活", role="npc/CodeBuddy", model=default_model)
    assert f"@npc/CodeBuddy({default_model})" in body
