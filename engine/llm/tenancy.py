# engine/llm/tenancy.py
"""模型调用的轻量租户上下文;不参与插件解析或权限判断。"""

from contextvars import ContextVar, Token

_current: ContextVar[str] = ContextVar("gwei_llm_tenant", default="")


def use_llm_tenant(tenant: str) -> Token:
    return _current.set(str(tenant or ""))


def current_llm_tenant() -> str:
    return _current.get()


def reset_llm_tenant(token: Token) -> None:
    _current.reset(token)


__all__ = ["current_llm_tenant", "reset_llm_tenant", "use_llm_tenant"]
