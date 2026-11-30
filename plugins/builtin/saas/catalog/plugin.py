# plugins/builtin/saas/catalog/plugin.py
"""托管目录:可安装的插件与版本清单:谁能装、装哪个版本。

经营面属于**托管实例**,不属于核心:核心不认识套餐、价格、支付,也不为公开注册开特例。
这个插件只做一件事,能力名就是它的边界。
"""

from __future__ import annotations

from typing import Any, Dict

from engine.plugin_manager.base import PluginBase


class saasCatalogPlugin(PluginBase):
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
        if task == "list_catalog":
            return {"status": "ok", "capability": "catalog.list", "params": params}
        return {"status": "error", "message": f"Unknown task: {task}"}
