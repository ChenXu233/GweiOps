# plugins/builtin/actions/notify-webhook/plugin.py
"""通知通道 —— 撤销或转人工之后,让一个人真的知道。

核心的那一侧早就写好了(`engine/incidents/notify.py`):一条通知是什么形状,什么时候
该发,没有通道时怎么如实说"没人收到"。缺的一直是**提供者**。这个包就是那半边:
一个 URL,一次带超时的 POST。

三条界限,都是为了让"发了"与"没发"分得开:

1. **2xx 才算发了**。其余一律抛,核心会把它记成 `sent=false` 并写明原因。把 4xx
   说成成功,比没有通道更糟——人会以为有人在处理。
2. **超时必须短**。等十分钟的"发通知"会拖住整条事故工作流;超时就是没发出去,
   重试交给下一轮,不在这里排队。
3. **不回读、不解析响应**。收端是 Slack 还是自建的接收器,平台不知道也不该知道。
   它只要一个"收下了"。
"""

from __future__ import annotations

import logging
from typing import Any, Dict

import httpx

from engine.plugin_manager.base import PluginBase

from .config import NotifyConfig

logger = logging.getLogger(__name__)

CAPABILITY = "notify.send"


class NotifyWebhookAction(PluginBase):
    """把一条通知 POST 给部署配的地址。没配地址 = 这个部署没有通道。"""

    # 通知不针对任何下游目标:谁收到都行,收端是人的手机,不是某个仓库。
    binding = ""
    tenant = ""

    def __init__(self, config: NotifyConfig | None = None, poster: Any = None) -> None:
        self.config = config or NotifyConfig()
        # 测试替身:换掉传输层,不动"发什么、怎么算成功"这两条判据。
        self._post = poster

    def configure(self, scope: str, values: dict[str, Any], missing: list[str]) -> None:
        """核心推下来的配置:改完地址或令牌当场生效,不用重启。

        不是只等下次重启重读配置表:进程内插件没有 `configure` 时核心不推
        (它自己读得到配置表),但这个插件是在 `__init__` 里把值快照下来的 ——
        于是"改完立即生效"就成了一句空话。收到什么就用什么。
        """
        if scope != NotifyConfig.SCOPE_NAME:
            return
        self.config = NotifyConfig(values)

    async def on_startup(self) -> None:
        # 人可能刚在设置页填完地址:重建一次,不用重启。
        self.config = NotifyConfig()

    async def on_shutdown(self) -> None:
        return None

    async def health_check(self) -> bool:
        """配了地址才算健康。没配不是"坏了",是这个部署没有通知通道。"""
        return bool(self.config.url)

    async def handle_event(self, event: str, data: Dict[str, Any]) -> Dict[str, Any]:
        return {"status": "ignored", "event": event}

    async def execute_task(self, task: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if task != "send":
            return {"status": "error", "message": f"Unknown task: {task}"}
        return await self.send(params)

    async def send(self, notification: dict[str, Any]) -> dict[str, Any]:
        """发一条;发不出去就抛,不返回一个看着像成功的对象。"""
        url = self.config.url
        if not url:
            raise NotifyNotConfigured(
                "没配 NOTIFY_WEBHOOK_URL:通知没有去处,只写进事故报告"
            )
        payload = dict(notification)
        # 收端要认得出这是平台发的;平台不替它猜字段名,只把它原样带着。
        payload.setdefault("source", "gweiops")
        headers = {"Content-Type": "application/json"}
        if self.config.token:
            headers["X-Gwei-Token"] = self.config.token

        poster = self._post or _post_json
        status = await poster(url, payload, headers, self.config.timeout_s)
        if not 200 <= int(status) < 300:
            raise NotifyFailed(f"通知地址回了 HTTP {status}")
        logger.info(
            "通知已发出:incident=%s to=%s", payload.get("incident_id", ""), url
        )
        return {"sent": True, "status": int(status), "incident_id": payload.get("incident_id", "")}


class NotifyNotConfigured(RuntimeError):
    """这个部署没有配通知地址。这不是失败,是"没有通道"。"""


class NotifyFailed(RuntimeError):
    """配了地址但对面没收下。"""


async def _post_json(
    url: str, payload: dict[str, Any], headers: dict[str, str], timeout_s: float
) -> int:
    """真的发出去。只有它碰网络,也只有它需要超时。"""
    async with httpx.AsyncClient(timeout=timeout_s) as client:
        try:
            response = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise NotifyFailed(f"通知地址连不上:{type(exc).__name__}: {exc}") from exc
    return response.status_code


__all__ = ["CAPABILITY", "NotifyFailed", "NotifyNotConfigured", "NotifyWebhookAction"]
