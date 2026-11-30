# plugins/builtin/agents/intent-builder/plugin.py
"""intent 提供者的参考实现。

现在它用已有的 issue.analyze / patch.generate 拼出一个 intent;
将来换成 harness 时,这个插件整体被替换,调用方(工作流)一行不改。

推理提供者只产出 intent,不执行效果,也不持有下游凭据。
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Optional

from engine.change_unit.intent import Intent, parse_intent
from engine.plugin_manager.base import PluginBase

Resolver = Callable[[str, dict], Awaitable[dict]]


def _default_resolver() -> Resolver:
    from engine.plugin_manager import registry

    async def resolve(capability: str, params: dict) -> dict:
        return await registry.run_capability(capability, params)

    return resolve


def _pr_title(signal: dict[str, Any]) -> str:
    """PR 标题:带上议题号,人在列表里一眼能对上是哪条。"""
    title = str(signal.get("title") or "").strip()
    number = signal.get("issue_number") or ""
    return f"gwei: 处理 #{number} {title}".strip()


def _pr_body(signal: dict[str, Any], patches: list[dict]) -> str:
    """PR 描述:逐条列出改了哪些文件,并写清这是自动提交、需要人工复核。"""
    number = signal.get("issue_number") or ""
    repo = signal.get("repo") or ""
    lines = [f"自动处理 {repo}#{number}。", "", "改动:"]
    for patch in patches:
        desc = str(patch.get("description") or "").strip() or "更新"
        for item in patch.get("files") or []:
            lines.append("- `" + str(item.get("path") or "") + "`: " + desc)
    lines += ["", "由 GweiOps 自动提交;合并前请人工复核。"]
    return "\n".join(lines)

class IntentBuilder(PluginBase):
    def __init__(self, resolver: Optional[Resolver] = None) -> None:
        self._resolve = resolver or _default_resolver()
        self.binding = ""
        self.tenant = ""

    async def on_startup(self) -> None:
        pass

    async def on_shutdown(self) -> None:
        pass

    async def health_check(self) -> bool:
        return True

    async def handle_event(self, event: str, data: dict[str, Any]) -> dict[str, Any]:
        return {"status": "ignored"}

    async def execute_task(self, task: str, params: dict[str, Any]) -> dict[str, Any]:
        if task != "propose":
            return {"status": "error", "message": f"Unknown task: {task}"}
        intent = await self.propose(params)
        return intent.to_dict()

    async def propose(self, params: dict[str, Any]) -> Intent:
        signal = params.get("signal") or {}
        if not isinstance(signal, dict) or not signal.get("title"):
            raise ValueError("signal 缺少 title")

        # 监控告警自带动作声明时,直接翻译;没有就返回空 effects(见 alerts.py)
        if signal.get("source") == "alertmanager":
            from .alerts import intent_from_alert

            return parse_intent(intent_from_alert(signal))

        # 其余来源:参考实现只会把 issue 翻成一条回评。没有 repo 与 issue 号
        # 不该被硬塞一个 comment.create:空 effects 是合法结论。
        if not signal.get("repo") or signal.get("issue_number") in (None, ""):
            return parse_intent(
                {
                    "summary": f"信号「{signal.get('title', '')}」没有可回评的载体",
                    "evidence": [
                        {
                            "kind": signal.get("source", "signal"),
                            "ref": signal.get("subject") or signal.get("title", ""),
                        }
                    ],
                    "effects": [],
                    "rationale": "参考实现只处理 GitHub issue 信号;其它来源需要各自的 intent 提供者。",
                }
            )

        analysis = params.get("analysis")
        if analysis is None:
            analysis = await self._resolve(
                "issue.analyze",
                {"issue": {"title": signal.get("title", ""), "body": signal.get("detail", "")}},
            )

        patches = params.get("patches")
        if patches is None and params.get("want_patches"):
            patches = list(
                (await self._resolve(
                    "patch.generate",
                    {"title": signal.get("title", ""), "body": signal.get("detail", "")},
                )).get("patches", [])
            )

        return parse_intent(self._assemble(signal, analysis, patches or []))

    @staticmethod
    def _assemble(
        signal: dict[str, Any], analysis: dict[str, Any], patches: list[dict]
    ) -> dict[str, Any]:
        from engine.shared.render import format_suggestion_reply as _format_suggestion_reply

        evidence = [
            {
                "kind": signal.get("source", "issue"),
                "ref": signal.get("subject")
                or f"{signal.get('repo', '')}#{signal.get('issue_number', '')}",
            }
        ]
        if analysis.get("labels"):
            evidence.append({"kind": "labels", "ref": ",".join(analysis["labels"])})
        if analysis.get("llm_analysis"):
            evidence.append({"kind": "analysis", "ref": str(analysis["llm_analysis"])[:280]})

        body = _format_suggestion_reply(
            {
                "title": signal.get("title", ""),
                "repo_full_name": signal.get("repo", ""),
                "issue_number": signal.get("issue_number", 0),
            },
            patches,
        ) if patches else (analysis.get("reply") or analysis.get("llm_analysis") or "")

        effects = [
            {
                "capability": "comment.create",
                "args": {
                    "repo": signal.get("repo", ""),
                    "issue_number": signal.get("issue_number", 0),
                    "body": body,
                },
            }
        ]

        # 有可提交的文件才提 PR:只有建议时提 PR 等于交一份空改动。
        committable = [patch for patch in patches if patch.get("files")]
        if committable:
            files = [item for patch in committable for item in patch["files"]]
            number = int(signal.get("issue_number") or 0)
            effects.append(
                {
                    "capability": "pr.open",
                    "args": {
                        "repo": signal.get("repo", ""),
                        "head": f"gwei/fix-{number}" if number else "gwei/fix",
                        "title": _pr_title(signal),
                        "body": _pr_body(signal, committable),
                        "files": files,
                        "message": f"gwei: 处理 #{number}".strip(),
                    },
                }
            )

        # CNB 上还有一条路:平台自己改不了(没有可提交的补丁)时,叫 NPC 角色接手。
        # 它带 `--work-mode` 才真的能改;这一步本身是一个可撤销的单元(撤销=删掉那条评论),
        # 它产出的改动仍旧走 PR,不绕过账本。
        if (
            str(signal.get("source") or "") == "cnb"
            and not committable
            and signal.get("repo")
            and int(signal.get("issue_number") or 0) > 0
        ):
            from plugins.builtin.adapters.cnb.npc import npc_prompt

            effects.append(
                {
                    "capability": "npc.dispatch",
                    "args": {
                        "repo": signal.get("repo", ""),
                        "number": int(signal.get("issue_number") or 0),
                        "prompt": npc_prompt(
                            repo=str(signal.get("repo") or ""),
                            item={
                                "number": signal.get("issue_number"),
                                "title": signal.get("title", ""),
                                "body": signal.get("detail") or signal.get("body") or "",
                            },
                            instruction=str(analysis.get("reply") or "")[:600],
                        ),
                        "is_pull": False,
                    },
                }
            )

        return {
            "summary": f"针对 {signal.get('title', '')} 提出 {len(patches)} 个候选补丁" if patches
                       else f"针对 {signal.get('title', '')} 给出回评",
            "evidence": evidence,
            "effects": effects,
            "rationale": "复用现有 issue.analyze / patch.generate 的结论;效果只提议,不执行。",
        }
