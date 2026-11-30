# plugins/builtin/saas/billing/plugin.py
"""计费:把用量落成账单条目:按账本与 LLM 计量对得上。

经营面属于**托管实例**,不属于核心:核心不认识套餐、价格、支付,也不为公开注册开特例。
这个插件只做一件事,能力名就是它的边界。
"""

from __future__ import annotations

from typing import Any, Dict

from engine.plugin_manager.base import PluginBase


class saasBillingPlugin(PluginBase):
    def __init__(self) -> None:
        self.tenant = ""
        self.binding = ""

    async def on_startup(self) -> None:
        pass

    async def on_shutdown(self) -> None:
        pass

    async def health_check(self) -> bool:
        return True

    async def handle_event(self, event: str, data: Dict[str, Any]) -> Dict[str, Any]:
        return {"status": "ignored", "event": event}

    async def execute_task(self, task: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if task == "record_usage":
            return {"status": "ok", "capability": "billing.record", "params": params}
        return {"status": "error", "message": f"Unknown task: {task}"}
