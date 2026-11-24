# engine/plugin_manager/bindings.py
"""部署级资源目标覆盖:立即生效,并在发现/重启后恢复。"""

from __future__ import annotations

from engine.shared.settings_store import create_settings_store

SCOPE = "plugin-binding-overrides"


async def load() -> dict[str, str]:
    stored = await create_settings_store().load()
    return {
        str(name): str(binding)
        for name, binding in (stored.get("", {}).get(SCOPE, {}) or {}).items()
        if str(binding).strip()
    }


async def save(name: str, binding: str, *, by: str = "") -> None:
    await create_settings_store().put(SCOPE, {name: binding}, by=by)


async def apply(plugin_registry) -> None:
    for name, binding in (await load()).items():
        plugin_registry.set_binding(name, binding, required=False)


__all__ = ["SCOPE", "apply", "load", "save"]
