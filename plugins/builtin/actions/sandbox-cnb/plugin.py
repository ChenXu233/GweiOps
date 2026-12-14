# plugins/builtin/actions/sandbox-cnb/plugin.py
"""CNB 托管执行面 —— 一个 `sandbox.provide` 的官方包。

核心只留 `local`;`SANDBOX=cnb` 按名字解析到这里。声明在清单(`sandbox.name: cnb`),
参数在配置 scope(`sandbox-cnb`,`GWEI_SANDBOX_CNB_*`),五个动作在 `cnb.py`。

配置先看核心 `configure()` 推过来的那一份;没推过时退回配置表(单测与独立调试
不经注册表,也能自己把值读出来——与 `notify-webhook` 同一个口径)。
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

from engine.harness.sandbox import Entry, SandboxError, SandboxResult
from engine.plugin_manager.base import PluginBase

from .cnb import CnbHandles, CnbObjectStorage, CnbSandbox
from .config import SandboxCnbConfig, SandboxCnbSettings

PLUGIN_NAME = "sandbox-cnb"


def _storage(settings: SandboxCnbSettings) -> CnbObjectStorage | None:
    values = {
        "endpoint": settings.object_storage_endpoint,
        "bucket": settings.object_storage_bucket,
        "access_key": settings.object_storage_access_key,
        "secret_key": settings.object_storage_secret_key,
    }
    if not any(str(value).strip() for value in values.values()):
        return None
    missing = [name for name, value in values.items() if not str(value).strip()]
    if missing:
        raise SandboxError(
            "对象存储配置不完整,缺 "
            + ", ".join(f"GWEI_SANDBOX_OBJECT_STORAGE_{name.upper()}" for name in missing)
        )
    return CnbObjectStorage(
        **values,
        region=settings.object_storage_region,
        expires_s=settings.object_storage_url_expiry_s,
    )


def _handles(raw: Any) -> CnbHandles:
    """wire / JSON 上的 handle → CnbHandles。不认识的形状当场说清。"""
    if isinstance(raw, CnbHandles):
        return raw
    if not isinstance(raw, dict):
        raise SandboxError(f"cnb 沙箱的 handle 不是对象:{type(raw).__name__}")
    known = {field.name for field in dataclasses.fields(CnbHandles)}
    return CnbHandles(**{k: v for k, v in raw.items() if k in known})


class SandboxCnbPlugin(PluginBase):
    """CNB 的托管执行面。一场 = 一次 `api_trigger` 构建。"""

    name = "cnb"
    # 沙箱不针对某个下游目标:它是这个部署的执行面,不是某个仓库的。
    binding = ""
    tenant = ""

    def __init__(self) -> None:
        self._pushed: dict[str, Any] = {}
        self._provider: CnbSandbox | None = None

    def configure(self, scope: str, values: dict[str, Any], missing: list[str]) -> None:
        if scope != SandboxCnbConfig.SCOPE_NAME:
            return
        self._pushed = dict(values)
        self._provider = None

    async def on_startup(self) -> None:
        # 人可能刚在设置页填完:重建一次,不用重启。
        self._provider = None

    async def on_shutdown(self) -> None:
        return None

    async def health_check(self) -> bool:
        """配了仓库、并且拿得到令牌才算能用。没配不是"坏了",是这个部署不用它。"""
        try:
            if not self._settings().cnb_repo.strip():
                return False
            self.provider()
        except SandboxError:
            return False
        return True

    async def handle_event(self, event: str, data: dict[str, Any]) -> dict[str, Any]:
        return {"status": "ignored", "event": event}

    async def execute_task(self, task: str, params: dict[str, Any]) -> dict[str, Any]:
        # 沙箱不走能力调用的口:五个动作是核心直接调同名方法(wire 上 metadata["sandbox"])。
        return {"status": "error", "message": f"Unknown task: {task}"}

    def _settings(self) -> SandboxCnbSettings:
        if self._pushed:
            return SandboxCnbSettings(**{k: v for k, v in self._pushed.items() if v != ""})
        return SandboxCnbConfig().settings()

    def provider(self) -> CnbSandbox:
        if self._provider is not None:
            return self._provider
        settings = self._settings()
        token = (settings.cnb_token or "").strip() or SandboxCnbConfig.token_from_adapter()
        if not token:
            raise SandboxError(
                "cnb 沙箱缺令牌:填 GWEI_SANDBOX_CNB_TOKEN 或 CNB_TOKEN(需要 repo-cnb-trigger:rw)"
            )
        self._provider = CnbSandbox(
            token=token,
            repo=settings.cnb_repo,
            branch=settings.cnb_branch,
            image=settings.cnb_image,
            event=settings.cnb_event,
            base_url=settings.cnb_base_url,
            poll_s=settings.cnb_poll_s,
            object_storage=_storage(settings),
            cache_enabled=settings.cache_enabled,
            cache_ttl_s=settings.cache_ttl_s,
            artifact_retention_s=settings.artifact_retention_s,
        )
        return self._provider

    # -- 五个动作:与 `engine.harness.sandbox.Sandbox` 同形 ----------------

    async def prepare(self, *, workspace: Path, files: dict[str, bytes]) -> CnbHandles:
        return await self.provider().prepare(workspace=Path(workspace), files=files)

    async def handshake(self, handle: Any) -> bool:
        return await self.provider().handshake(_handles(handle))

    async def invoke(
        self, handle: Any, *, command: str, env: dict[str, str], timeout_s: int
    ) -> SandboxResult:
        return await self.provider().invoke(
            _handles(handle), command=command, env=dict(env or {}), timeout_s=int(timeout_s)
        )

    async def fetch(self, handle: Any, paths: list[str]) -> dict[str, bytes]:
        return await self.provider().fetch(_handles(handle), list(paths or []))

    async def entries(self, handle: Any) -> Entry:
        return await self.provider().entries(_handles(handle))


__all__ = ["PLUGIN_NAME", "SandboxCnbPlugin"]
