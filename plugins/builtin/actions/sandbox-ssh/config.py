# plugins/builtin/actions/sandbox-ssh/config.py
"""ssh 沙箱的配置:一个地址,一把钥匙,一个远端根目录。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from engine.shared.config import config


class SandboxSshSettings(BaseModel):
    target: str = Field(
        "",
        description="user@host 或者 ~/.ssh/config 里的别名;留空 = 这个部署没有 ssh 沙箱",
        json_schema_extra={"expose": "always"},
    )
    key_file: str = Field(
        "",
        description="私钥文件路径;空 = 用 ssh 自己的默认密钥",
        json_schema_extra={"expose": "always"},
    )
    root: str = Field("/tmp/gwei", description="远端根目录", json_schema_extra={"expose": "always"})
    options: str = Field(
        "", description="额外 ssh 参数,空格分隔", json_schema_extra={"expose": "always"}
    )


class SandboxSshConfig:
    SCOPE_NAME = "sandbox-ssh"
    SCOPE_PREFIX = "GWEI_SANDBOX_SSH_"

    def __init__(self) -> None:
        config.register_model_scope(
            self.SCOPE_NAME,
            SandboxSshSettings,
            prefix=self.SCOPE_PREFIX,
            owner="sandbox-ssh",
        )

    def settings(self, tenant: str = "") -> SandboxSshSettings:
        raw = config.get_scope_config(self.SCOPE_NAME, tenant)
        return SandboxSshSettings(**{k: v for k, v in raw.items() if v != ""})


__all__ = ["SandboxSshConfig", "SandboxSshSettings"]
