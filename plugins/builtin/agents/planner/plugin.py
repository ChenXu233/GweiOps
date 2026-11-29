# plugins/builtin/agents/planner/plugin.py
"""ai.plan 的内置提供者 —— 「交给 AI 做一次」的模型侧半边。

输入一个目标,输出结构化 steps。硬约束与 intent-llm 同源:**不许编**。

- 模型挂了、答非所问、答不出 JSON → 明确失败,核心会如实告诉人
  「计划能力不可用,可以提交结构化 steps 手动执行」,不拿模板冒充模型计划。
- 模型点了部署里没有的能力或参数 → 从计划里剔除并写明。
- 能力菜单来自出口清单(tool_specs):改世界的能力只给真的声明过效果的那些,
  参数名照声明来,不给模型想象的空间。

执行权不在这里:steps 回给核心 parse_steps 验证、创建 Run、逐步过风险闸门。
"""

from __future__ import annotations

import json
from typing import Any, Optional

from engine.llm.client import LLMService
from engine.plugin_manager.base import PluginBase

CAPABILITY = "ai.plan"

SYSTEM_PROMPT = """你是运维平台里的计划者。用户给你一个目标,你把它拆成一步步的能力调用。
你只产出计划,不执行任何操作,也拿不到下游凭据。

硬性要求:
1. 只输出一个 JSON 对象。不要解释,不要 Markdown 围栏。
2. 字段:steps(数组)、model 用不上就不用给。
3. steps 每项形如 {"id": "step-1", "capability": "...", "args": {...}, "risk": "..."}。
   id 全计划唯一;capability 只能取「可用能力」里列出的值;args 只能用该能力列出的参数名;
   risk 取 read / draft / propose / reversible / high 之一,拿不准就写 reversible。
4. 只读能力(名字以 .read 结尾)risk 必须是 read,并且放在最前面 —— 先看再做。
5. 拿不准、目标含糊、可用能力都对不上,就给 "steps": []。空计划是合法结论,
   编一个动作出来不是。
6. 改世界的步骤尽量少,一次做完,不做重复的事。
"""


def _capability_menu(registry: Any) -> dict[str, dict[str, Any]]:
    """出口清单的同一份事实:声明过效果的能力带参数名,只读能力无参数。"""
    menu: dict[str, dict[str, Any]] = {}
    for capability, decl in sorted(registry.declared_effects().items()):
        menu[capability] = {"args": list(decl.get("args") or []), "readonly": False}
    from engine.auth.keys import READ_SUFFIX as READ_MARK


    for name in getattr(registry, "names", lambda: [])():
        manifest = registry.manifest(name)
        for capability in getattr(manifest, "capabilities", []) or []:
            if capability.endswith(READ_MARK) and capability not in menu:
                menu[capability] = {"args": [], "readonly": True}
    return menu


def _menu_lines(menu: dict[str, dict[str, Any]]) -> list[str]:
    lines = ["可用能力(只有这些能被接受):"]
    for capability, spec in sorted(menu.items()):
        args = "、".join(spec["args"]) or "无参数"
        mark = "只读" if spec["readonly"] else "改世界,声明过效果"
        lines.append(f"- {capability}({args}) {mark}".rstrip())
    return lines


def _extract_json(text: Any) -> dict[str, Any]:
    if not isinstance(text, str):
        raise ValueError("回答不是文本")
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("回答里没有 JSON 对象")
    value = json.loads(text[start : end + 1])
    if not isinstance(value, dict):
        raise ValueError("JSON 不是对象")
    return value


def _user_prompt(goal: str, menu: dict[str, dict[str, Any]], context: dict[str, Any]) -> str:
    lines = ["目标:", goal.strip() or "(空目标)"]
    if context:
        payload = json.dumps(context, ensure_ascii=False, indent=2)
        if len(payload) > 4000:
            payload = payload[:4000] + "\n…(已截断)"
        lines += ["", "当前上下文:", payload]
    lines += [""] + _menu_lines(menu) + ["", "只输出 JSON。"]
    return "\n".join(lines)


def _filter(raw: dict[str, Any], menu: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """模型给的东西里,只有能兑现的部分留下;剔了什么写进 model_note。"""
    dropped: list[str] = []
    steps: list[dict[str, Any]] = []
    for index, step in enumerate(raw.get("steps") or []):
        if not isinstance(step, dict):
            continue
        capability = str(step.get("capability") or "").strip()
        spec = menu.get(capability)
        if spec is None:
            dropped.append(capability or f"step-{index + 1}")
            continue
        declared = set(spec["args"])
        args = {k: v for k, v in (step.get("args") or {}).items() if not declared or k in declared}
        steps.append(
            {
                "id": str(step.get("id") or f"step-{index + 1}"),
                "capability": capability,
                "args": args,
                "risk": str(step.get("risk") or "reversible"),
            }
        )
    return {"steps": steps, "_dropped": "、".join(dropped)}


class AIPlannerAgent(PluginBase):
    name = "ai-planner"

    def __init__(
        self,
        llm_service: Optional[LLMService] = None,
        registry: Any = None,
    ) -> None:
        self.llm = llm_service or LLMService()
        self._registry = registry
        self.binding = ""
        self.tenant = ""

    async def on_startup(self) -> None:
        return None

    async def on_shutdown(self) -> None:
        return None

    async def health_check(self) -> bool:
        return True

    async def handle_event(self, event: str, data: dict[str, Any]) -> dict[str, Any]:
        return {"status": "ignored"}

    def _reg(self) -> Any:
        if self._registry is not None:
            return self._registry
        from engine.plugin_manager import registry

        return registry

    async def execute_task(self, task: str, params: dict[str, Any]) -> dict[str, Any]:
        if task != "plan":
            return {"status": "error", "message": f"Unknown task: {task}"}
        return await self.plan(params)

    async def plan(self, params: dict[str, Any]) -> dict[str, Any]:
        goal = str(params.get("goal") or "").strip()
        if not goal:
            raise ValueError("goal 不能为空")

        reg = self._reg()
        menu = _capability_menu(reg)
        if not menu:
            raise ValueError(
                "这个部署里没有声明过任何能力(出口与只读都没有),计划无从谈起"
            )

        answer = await self.llm.call(
            SYSTEM_PROMPT, _user_prompt(goal, menu, params.get("context") or {})
        )
        raw = _extract_json(answer.content)
        filtered = _filter(raw, menu)
        dropped = filtered.pop("_dropped", "")
        steps = filtered["steps"]
        if dropped:
            # 剔了哪些能力,给调用方留痕;计划本身仍然成立
            steps = steps or []
        return {
            "steps": steps,
            "model": answer.model or self.llm.model or "unknown",
            "usage": {
                "tokens_used": answer.tokens_used,
                **({"dropped_capabilities": dropped} if dropped else {}),
            },
        }


__all__ = ["AIPlannerAgent", "CAPABILITY"]
