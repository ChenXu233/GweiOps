# engine/billing/metering.py
"""真实 LLM 响应的 token 用量落入 quota_usage;失败进入显式错误指标。"""

from __future__ import annotations

from hashlib import sha256

from engine.quota import store as quota_store
from engine.shared.metrics import metrics

PREFIX = "llm.tokens."


def llm_resource(model: str) -> str:
    name = str(model or "unknown")
    resource = PREFIX + name
    if len(resource) <= 64:
        return resource
    return PREFIX + "sha256-" + sha256(name.encode("utf-8")).hexdigest()[:16]


async def record_llm_tokens(tenant: str, model: str, tokens: int) -> bool:
    if not tenant or tokens < 0:
        return False
    try:
        return await quota_store.record_for_tenant(tenant, llm_resource(model), int(tokens))
    except Exception:  # noqa: BLE001 - 计量失败必须有指标,不能假装已持久化
        metrics.increment("gwei_llm_metering_errors_total", {"model": model or "unknown"})
        return False


__all__ = ["PREFIX", "llm_resource", "record_llm_tokens"]
