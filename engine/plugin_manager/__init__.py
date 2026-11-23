# engine/plugin_manager/__init__.py
from .base import PluginBase, PluginType
from .manifest import HookSubscription, Manifest, ManifestError
from .registry import PluginRegistry, registry
from .hooks import HookPipeline

# Hook 管线与生产注册表共享同一组实例
hooks = HookPipeline(registry)

__all__ = [
    "PluginBase",
    "PluginType",
    "Manifest",
    "ManifestError",
    "HookSubscription",
    "PluginRegistry",
    "registry",
    "HookPipeline",
    "hooks",
]
