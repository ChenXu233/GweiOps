# tests/test_integration/test_notify_provider.py
"""通知提供者:配了地址才叫有通道,发不出去不许说成发过了。

这个包补的是 `notify.send` 全仓 0 个提供者的那格。所以用例盯两件事:
一条通知真的到了那个地址;没配地址 / 对面拒收时,核心那侧拿到的是
`sent=false` 加一句人话,而不是一个看着像成功的对象。
"""

from __future__ import annotations

import asyncio
import importlib

import pytest

from engine.incidents.notify import build_notification, send_notification
from engine.plugin_manager.registry import PluginRegistry

plugin_mod = importlib.import_module("plugins.builtin.actions.notify-webhook.plugin")


class FakeConfig:
    """传输层之外的一切:地址、令牌、超时,加一个"改过配置没有"。"""

    def __init__(self, url: str = "https://hooks.example.com/gwei", token: str = "", timeout_s: float = 3.0):
        self.url = url
        self.token = token
        self.timeout_s = timeout_s

    def validate(self) -> list[str]:
        return [] if self.url else ["NOTIFY_WEBHOOK_URL"]


class Recorder:
    """假装是那个收端。记下发了什么,按需回一个状态码。"""

    def __init__(self, status: int = 200, raises: Exception | None = None):
        self.status = status
        self.raises = raises
        self.calls: list[tuple[str, dict, dict, float]] = []

    async def __call__(self, url, payload, headers, timeout_s):
        self.calls.append((url, payload, headers, timeout_s))
        if self.raises:
            raise self.raises
        return self.status


def _plugin(config: FakeConfig, poster: Recorder | None = None):
    return plugin_mod.NotifyWebhookAction(config=config, poster=poster or Recorder())


def _note():
    return build_notification(
        incident_id="inc-7",
        title="disk full on web-01",
        reason="观察窗不通过,已撤销",
        location={"kind": "server", "ref": "web-01"},
        rolled_back=True,
    )


def test_a_configured_channel_really_delivers_a_notification():
    poster = Recorder()
    plugin = _plugin(FakeConfig(token="shared-token"), poster)
    result = asyncio.run(plugin.send(_note()))

    assert result["sent"] is True
    assert result["status"] == 200
    assert result["incident_id"] == "inc-7"
    url, payload, headers, timeout_s = poster.calls[0]
    assert url == "https://hooks.example.com/gwei"
    assert payload["incident_id"] == "inc-7"
    assert payload["title"].startswith("[已自动撤销]")
    assert payload["source"] == "gweiops"
    assert headers["X-Gwei-Token"] == "shared-token"
    assert timeout_s == 3.0


def test_no_url_means_no_channel_not_a_silent_success():
    plugin = _plugin(FakeConfig(url=""))
    with pytest.raises(plugin_mod.NotifyNotConfigured):
        asyncio.run(plugin.send(_note()))
    assert asyncio.run(plugin.health_check()) is False


def test_a_rejected_delivery_is_never_reported_as_sent():
    plugin = _plugin(FakeConfig(), Recorder(status=500))
    with pytest.raises(plugin_mod.NotifyFailed):
        asyncio.run(plugin.send(_note()))


def test_a_transport_error_says_which_one_and_is_not_sent():
    plugin = _plugin(FakeConfig(), Recorder(raises=OSError("connection refused")))
    with pytest.raises(OSError):
        asyncio.run(plugin.send(_note()))


def test_no_token_means_no_auth_header():
    poster = Recorder()
    asyncio.run(_plugin(FakeConfig(), poster).send(_note()))
    assert "X-Gwei-Token" not in poster.calls[0][2]


def test_an_unknown_task_is_an_error_not_a_quiet_no_op():
    result = asyncio.run(_plugin(FakeConfig()).execute_task("nope", {}))
    assert result["status"] == "error"


def test_the_core_turns_a_missing_channel_into_a_readable_answer():
    """没配地址时核心那侧说了什么 —— 这是人在事故页上真看到的那句话。"""
    plugin = _plugin(FakeConfig(url=""))

    async def sender(capability, body):
        return await plugin.execute_task("send", body)

    result = asyncio.run(send_notification(_note(), sender=sender))
    assert result["sent"] is False
    assert "NOTIFY_WEBHOOK_URL" in result["reason"]
    assert result["notification"]["incident_id"] == "inc-7"


def test_the_core_gets_a_sent_true_only_when_the_post_succeeded():
    plugin = _plugin(FakeConfig(), Recorder())

    async def sender(capability, body):
        return await plugin.execute_task("send", body)

    result = asyncio.run(send_notification(_note(), sender=sender))
    assert result["sent"] is True
    assert result["result"]["status"] == 200


def test_a_real_registry_resolves_the_provider_that_shipped_with_it():
    """装上就能被解析到 —— 不必在 `bindings` 里注册一个空目标才认它。"""
    reg = PluginRegistry()
    reg.discover()
    provider = reg.resolve("notify.send", tenant="acme", binding="")
    assert isinstance(provider, plugin_mod.NotifyWebhookAction)
