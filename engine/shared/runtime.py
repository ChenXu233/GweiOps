# engine/shared/runtime.py
"""插件运行时单例 —— 供 webhook 路由与工作流管道共用。

取插件只有一条路:注册表,没有直连兜底。两种"取不到"各自处理:

- 注册表还没跑过发现(单测直接导入、引擎还没起来):抛 `LookupError`,说明"还没查";
- 跑过发现但注册表里没有目标插件(没装、被停用、白名单没列):同样抛,日志点名插件名。
"""

import logging

logger = logging.getLogger(__name__)


def _registry():
    from engine.plugin_manager import registry

    return registry


def get_adapter(source: str):
    """按来源取适配器(github / gitlab / cnb ...)。

    每个来源只有一个适配器,由它自己声明 `source`。取不到就抛 `LookupError`。
    """
    from engine.ingest.source import source_adapter

    return source_adapter(source)


def _provider(capability: str, *, tenant: str = "", binding: str = ""):
    """按能力与 (租户, 目标) 解析提供者,不按插件名。"""
    registry = _registry()
    if not registry.is_loaded():
        raise LookupError(f"插件注册表还没发现过任何插件:先 registry.discover() 再取 {capability}")
    try:
        return registry.resolve(capability, tenant=tenant, binding=binding)
    except LookupError as exc:
        raise LookupError(
            f"能力 {capability} 没有可用提供者:检查插件启停、租户授权与 binding"
        ) from exc


def get_sensor(*, tenant: str = ""):
    """取议题感知能力的提供者。"""
    return _provider("issue.llm_analysis", tenant=tenant)


def get_fixer(*, tenant: str = "", binding: str = ""):
    """取补丁生成能力的提供者。"""
    return _provider("patch.generate", tenant=tenant, binding=binding)
