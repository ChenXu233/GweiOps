# plugins/builtin/actions/sandbox-cnb/config.py
"""CNB 沙箱的配置:仓库、镜像、令牌与对象存储。

字段名与文档、部署 compose 里的那组环境变量逐字对齐(`GWEI_SANDBOX_CNB_REPO`
等)。这份配置从前躺在核心 `Settings` 里,而 `Settings` 没有 `GWEI_` 前缀——
文档写着 `GWEI_SANDBOX_CNB_REPO`,代码读的却是 `SANDBOX_CNB_REPO`,那一组
变量从来没生效过。现在按文档来。

令牌那一栏留空时回落到 `adapter-cnb` 的 token / `CNB_TOKEN`:同一个 CNB 上的
同一把令牌,不该因为两个包各写一遍而两处漂移。
"""

from __future__ import annotations

import os

from pydantic import BaseModel, Field

from engine.shared.config import config


class SandboxCnbSettings(BaseModel):
    cnb_token: str = Field(
        "",
        description="CNB 令牌(权限 repo-cnb-trigger:rw);留空回落到 CNB 适配器那份 CNB_TOKEN",
        json_schema_extra={"expose": "never"},
    )
    cnb_repo: str = Field(
        "",
        description="承载这一场的仓库,形如 org/repo;留空 = 这个部署没有 CNB 沙箱",
        json_schema_extra={"expose": "always"},
    )
    cnb_branch: str = Field(
        "",
        description="承载分支;留空 = 那个仓库的默认分支",
        json_schema_extra={"expose": "always"},
    )
    cnb_image: str = Field(
        "cnbcool/default-npc:latest",
        description="构建用镜像",
        json_schema_extra={"expose": "always"},
    )
    cnb_event: str = Field(
        "api_trigger_harness",
        description="流水线里那一段的事件名",
        json_schema_extra={"expose": "always"},
    )
    cnb_base_url: str = Field(
        "https://api.cnb.cool",
        description="CNB OpenAPI 地址",
        json_schema_extra={"expose": "always"},
    )
    cnb_poll_s: float = Field(
        5.0, description="轮询构建状态的间隔(秒)", json_schema_extra={"expose": "always"}
    )
    object_storage_endpoint: str = Field("", json_schema_extra={"expose": "always"})
    object_storage_bucket: str = Field("", json_schema_extra={"expose": "always"})
    object_storage_access_key: str = Field("", json_schema_extra={"expose": "never"})
    object_storage_secret_key: str = Field("", json_schema_extra={"expose": "never"})
    object_storage_region: str = Field("us-east-1", json_schema_extra={"expose": "always"})
    object_storage_url_expiry_s: int = Field(900, json_schema_extra={"expose": "always"})
    cache_enabled: bool = Field(False, json_schema_extra={"expose": "always"})
    cache_ttl_s: int = Field(3600, json_schema_extra={"expose": "always"})
    artifact_retention_s: int = Field(604800, json_schema_extra={"expose": "always"})


class SandboxCnbConfig:
    SCOPE_NAME = "sandbox-cnb"
    # 与对象存储、缓存、保留期共用这个前缀:那几项本来就在 `GWEI_SANDBOX_` 下。
    SCOPE_PREFIX = "GWEI_SANDBOX_"

    def __init__(self) -> None:
        config.register_model_scope(
            self.SCOPE_NAME,
            SandboxCnbSettings,
            prefix=self.SCOPE_PREFIX,
            owner="sandbox-cnb",
        )

    def settings(self, tenant: str = "") -> SandboxCnbSettings:
        raw = config.get_scope_config(self.SCOPE_NAME, tenant)
        return SandboxCnbSettings(**{k: v for k, v in raw.items() if v != ""})

    @staticmethod
    def token_from_adapter() -> str:
        """没配自己的令牌时,回落读同一台 CNB 的那把。

        问配置表(页面填的值) → 同一个键的环境变量。前者要求 CNB 适配器装着;
        后者不要求——停掉适配器不该让沙箱跟着没令牌。
        """
        try:
            values = config.get_scope_config("adapter-cnb", config.settings.default_tenant_slug)
            token = str(values.get("token") or "").strip()
            if token:
                return token
        except KeyError:  # 声明没登记:适配器被停用或没装
            pass
        return str(os.environ.get("CNB_TOKEN") or "").strip()


__all__ = ["SandboxCnbConfig", "SandboxCnbSettings"]
