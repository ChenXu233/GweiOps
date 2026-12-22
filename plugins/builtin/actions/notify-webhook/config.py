# plugins/builtin/actions/notify-webhook/config.py
"""通知通道的配置。一个 URL,一个可选的共享令牌。

为什么不按厂商拆:Slack、飞书、钉钉、企业微信的"进群机器人"都能收一条 JSON POST,
差别只在字段名。字段名翻译是部署自己的事(很多家支持自定义模板),平台硬编一份
各家字段清单一来会过时,二来会让人以为"只支持这几家"。
"""

from typing import Any

from pydantic import BaseModel, Field

from engine.shared.config import config


class NotifySettings(BaseModel):
    # 字段名要和前缀`NOTIFY_WEBHOOK_`拼出环境变量的名字(URL/TOKEN):文档与
    # .env.example 写的就是 NOTIFY_WEBHOOK_URL,带 `webhook_` 的字段名会拼成
    # NOTIFY_WEBHOOK_WEBHOOK_URL,照文档配的人读到的是空。
    url: str = Field(
        "",
        description="通知 POST 到这个地址;空着就没有通道,撤销与转人工只会写进事故报告",
        json_schema_extra={"expose": "always"},
    )
    token: str = Field(
        "",
        description="以 X-Gwei-Token 头一起发出去;收端要验就填,不验留空",
        json_schema_extra={"expose": "never"},
    )
    timeout_s: float = Field(
        10.0,
        description="一次投递最多等多久;超时算没发出去,不算发过了",
        json_schema_extra={"expose": "always"},
    )


class NotifyConfig:
    """一个部署一份。通知不按租户分通道:能改世界的出口已经按租户隔离了,
    出事时的"有人在吗"是同一个人的同一部手机,按租户拆只会让他配 N 遍。"""

    SCOPE_NAME = "notify-webhook"
    SCOPE_PREFIX = "NOTIFY_WEBHOOK_"

    def __init__(self, values: dict[str, Any] | None = None) -> None:
        config.register_model_scope(
            self.SCOPE_NAME,
            NotifySettings,
            prefix=self.SCOPE_PREFIX,
            owner="notify-webhook",
        )
        if values is None:
            values = config.get_scope_config(
                self.SCOPE_NAME, config.settings.default_tenant_slug
            )
        self._settings = NotifySettings(**{k: v for k, v in values.items() if v != ""})

    @property
    def url(self) -> str:
        return str(self._settings.url or "").strip()

    @property
    def token(self) -> str:
        return str(self._settings.token or "").strip()

    @property
    def timeout_s(self) -> float:
        return float(self._settings.timeout_s or 10.0)

    def validate(self) -> list[str]:
        return config.validate_scope(self.SCOPE_NAME, config.settings.default_tenant_slug)
