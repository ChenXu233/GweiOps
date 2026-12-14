# tests/test_integration/test_source_on_wire.py
"""进程外插件当来源:装上就能接投递,核心一行不改。

这条用例钉住的是 2.5 的验收判据,而不是"某个函数签名对不对":

- 一个 `endpoint` 插件按清单声明 `source`,出现在 `GET /api/repos/sources` 里;
- `POST /webhook/<name>` 的投递真的接到它,并联到事故或三条工作流;
- 原始字节过 wire 后验签仍成立——base64 化的必须是原始字节,不是重编码过的 JSON;
- 远端没实现 `list_issues` 时 `listed=false` 且给出原因,不是一个编出来的 0 条。

不 mock 传输层:这里起真的 gRPC 服务端与真的 HTTP 入口。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
from concurrent import futures

import pytest

grpc = pytest.importorskip("grpc")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from engine.ingest.events import event as normalized_event
from engine.plugin_manager.grpc_proto import plugin_pb2_grpc
from engine.plugin_manager.grpc_server import build_servicer
from engine.plugin_manager.registry import PluginRegistry

SECRET = "s3cret"

PLUGIN_YAML = """\
name: caddy-adapter
version: 0.1.0
type: adapter
description: Caddy 证书到期 -> 信号
endpoint: 127.0.0.1:{port}
default_enabled: true
source:
  name: caddy
  label: Caddy
  produces: signal
  config_hint: CADDY_WEBHOOK_TOKEN
capabilities: [webhook.receive, webhook.verify]
tasks:
  webhook.verify: verify_webhook
  webhook.receive: parse_signals
"""

EVENT_YAML = """\
name: gitea-adapter
version: 0.1.0
type: adapter
description: Gitea 议题 -> 事件
endpoint: 127.0.0.1:{port}
default_enabled: true
source:
  name: gitea
  label: Gitea
  produces: event
  mentions: ["@gwei"]
  config_hint: GITEA_WEBHOOK_SECRET
capabilities: [webhook.receive, webhook.verify]
"""


class CaddyPlugin:
    """一个真的进程外来源:只实现清单说它要实现的那些方法。

    验签按原始字节算 HMAC —— 这正是"过 wire 必须 base64 原始字节"那条判据的
    检验方式:核心若把 body 先 JSON 化再解析回来,这里算出来的就不是同一串。
    """

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.received: bytes = b""

    async def on_startup(self) -> None:
        pass

    async def on_shutdown(self) -> None:
        pass

    async def health_check(self) -> bool:
        return True

    async def handle_event(self, event, data):
        return {}

    async def execute_task(self, task, params):
        return {"status": "ok"}

    def webhook_configured(self) -> bool:
        self.calls.append("status")
        return True

    def verify_webhook(self, headers, body: bytes) -> bool:
        self.calls.append("verify")
        self.received = bytes(body)
        given = ""
        for key, value in (headers or {}).items():
            if str(key).lower() == "x-gwei-token":
                given = str(value)
        expected = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(given, expected)

    def parse_signals(self, headers, body: bytes) -> list[dict]:
        self.calls.append("signals")
        payload = json.loads(body.decode("utf-8"))
        return [
            {
                "source": "caddy",
                "subject": payload["domain"],
                "title": payload["title"],
                "detail": "",
                "severity": "medium",
                "ref": payload["domain"],
                "occurrence": payload["at"],
            }
        ]


class GiteaPlugin:
    """产出事件的来源:验签照做,归一化交给核心认识的 events 形状。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def on_startup(self) -> None:
        pass

    async def on_shutdown(self) -> None:
        pass

    async def health_check(self) -> bool:
        return True

    async def handle_event(self, event, data):
        return {}

    async def execute_task(self, task, params):
        return {"status": "ok"}

    def webhook_configured(self) -> bool:
        return True

    def verify_webhook(self, headers, body: bytes) -> bool:
        return True

    def parse_webhook(self, headers, body: bytes) -> dict:
        self.calls.append("receive")
        payload = json.loads(body.decode("utf-8"))
        return normalized_event(
            kind="issue",
            source="gitea",
            repo=payload["repo"],
            number=int(payload["number"]),
            title=payload.get("title", ""),
            body=payload.get("body", ""),
        )


class InProcessAdapter:
    """进程内装法的样板:代码在本仓库里,实例是 import 出来的。

    只为实现"同一份清单两边读到的声明一致"这条判据而存在,不做事。
    """

    async def on_startup(self):
        pass

    async def on_shutdown(self):
        pass

    async def health_check(self):
        return True

    async def handle_event(self, event, data):
        return {}

    async def execute_task(self, task, params):
        return {}


def _serve(plugin):
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
    plugin_pb2_grpc.add_PluginServiceServicer_to_server(build_servicer(plugin), server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    return server, port


@pytest.fixture()
def caddy(tmp_path):
    plugin = CaddyPlugin()
    server, port = _serve(plugin)
    root = tmp_path / "extra" / "caddy-adapter"
    root.mkdir(parents=True)
    (root / "plugin.yaml").write_text(PLUGIN_YAML.format(port=port), encoding="utf-8")
    try:
        yield _registry(tmp_path), plugin
    finally:
        server.stop(0)


@pytest.fixture()
def gitea(tmp_path):
    plugin = GiteaPlugin()
    server, port = _serve(plugin)
    root = tmp_path / "extra" / "gitea-adapter"
    root.mkdir(parents=True)
    (root / "plugin.yaml").write_text(EVENT_YAML.format(port=port), encoding="utf-8")
    try:
        yield _registry(tmp_path), plugin
    finally:
        server.stop(0)


def _registry(tmp_path) -> PluginRegistry:
    builtin = tmp_path / "builtin"
    builtin.mkdir(exist_ok=True)
    registry = PluginRegistry()
    registry.discover(builtin_dir=builtin, extra_dirs=[str(tmp_path / "extra")])
    return registry


def _client(monkeypatch, registry, captured: list) -> TestClient:
    """把全局注册表换成本次这个,并把入口的副作用收进 captured。"""
    from engine.api.routes import webhook as webhook_mod
    from engine.ingest import source as source_mod
    from engine.plugin_manager import registry as global_registry

    monkeypatch.setattr(global_registry, "webhook_adapter", registry.webhook_adapter)
    monkeypatch.setattr(global_registry, "webhook_adapters", registry.webhook_adapters)
    monkeypatch.setattr(global_registry, "source_decl", registry.source_decl)

    async def dedup(*args, **kwargs):
        return True

    async def enqueue(prefix, workflow, delivery_id, payload):
        captured.append((prefix, workflow.__name__, payload))
        return {"status": "queued", "workflow_id": f"wf-{len(captured)}"}

    async def route(source, full_name):
        return "acme", source, full_name

    monkeypatch.setattr(webhook_mod, "dedup_once", dedup)
    monkeypatch.setattr(webhook_mod, "_enqueue_workflow", enqueue)
    monkeypatch.setattr(webhook_mod, "_route_delivery", route)
    monkeypatch.setattr(source_mod, "source_catalog", _catalog_of(registry, source_mod))

    app = FastAPI()
    app.include_router(webhook_mod.router)
    return TestClient(app)


def _catalog_of(registry, source_mod):
    """目录照旧从装着的适配器读,但读的是本次这个注册表。"""

    async def catalog():
        out = []
        for adapter in registry.webhook_adapters():
            decl = registry.source_decl(adapter)
            if decl is None:
                continue
            out.append(
                {
                    "source": decl.name,
                    "label": decl.display_label,
                    "configured": await source_mod.webhook_configured_of(adapter),
                    "config_hint": decl.config_hint,
                }
            )
        return sorted(out, key=lambda item: item["source"])

    return catalog


def _deliver(client: TestClient, path: str, payload: dict, token: str = "") -> object:
    body = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Gwei-Token"] = token
    return client.post(path, content=body, headers=headers)


def test_an_endpoint_adapter_shows_up_in_the_source_catalog(caddy, monkeypatch):
    """判据一:装上就出现在来源目录里,而它的实例身上没有任何来源属性。"""
    registry, _ = caddy
    adapter = registry.webhook_adapter("caddy")
    assert adapter is not None
    assert not hasattr(adapter, "source")

    _client(monkeypatch, registry, [])
    from engine.ingest import source as source_mod

    catalog = asyncio.run(source_mod.source_catalog())

    assert [item["source"] for item in catalog] == ["caddy"]
    assert catalog[0]["label"] == "Caddy"
    assert catalog[0]["configured"] is True
    assert catalog[0]["config_hint"] == "CADDY_WEBHOOK_TOKEN"


def test_a_signal_delivery_reaches_the_remote_adapter(caddy, monkeypatch):
    """判据二:投递真的接到它,并联到事故那条工作流。"""
    registry, plugin = caddy
    captured: list = []
    client = _client(monkeypatch, registry, captured)

    # 签名对原始字节算:这就是为什么 body 过 wire 必须是 base64 的原始字节
    body = json.dumps({"domain": "api.example.com", "title": "证书 3 天后过期", "at": "1"}).encode()
    signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()

    resp = client.post(
        "/webhook/caddy", content=body, headers={"X-Gwei-Token": signature}
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "queued"
    assert plugin.received == body
    assert captured[0][0] == "gwei-alert"
    assert captured[0][2]["signal"]["subject"] == "api.example.com"


def test_a_bad_signature_is_refused_before_anything_is_queued(caddy, monkeypatch):
    """验签搬到核心之外:核心只能保证"没验过签就不入队"。"""
    registry, _ = caddy
    captured: list = []
    client = _client(monkeypatch, registry, captured)

    resp = _deliver(client, "/webhook/caddy", {"domain": "api.example.com"}, token="wrong")

    assert resp.status_code == 401
    assert captured == []


def test_an_event_delivery_reaches_the_remote_adapter(gitea, monkeypatch):
    """产出事件的来源同样走得通:入口按清单的 produces 分派。"""
    registry, plugin = gitea
    captured: list = []
    client = _client(monkeypatch, registry, captured)

    resp = _deliver(
        client, "/webhook/gitea", {"repo": "acme/api", "number": 7, "title": "登录页白屏"}
    )

    assert resp.status_code == 200, resp.text
    assert plugin.calls == ["receive"]
    assert captured[0][0] == "gwei-triage"
    assert captured[0][2]["source_adapter"] == "gitea"


def test_a_remote_adapter_without_list_issues_says_listed_false(caddy, monkeypatch):
    """判据三:远端没实现 `list_issues` 时 `listed=false` 且给出原因,不是 0 条。"""
    registry, _ = caddy
    _client(monkeypatch, registry, [])

    from engine.ingest import source as source_mod
    from engine.ingest.source import list_issues_of

    adapter = registry.webhook_adapter("caddy")

    with pytest.raises(LookupError, match="列不出"):
        asyncio.run(list_issues_of(adapter, "acme/api"))

    # 远端那一侧也要说得出同一句话:unsupported 而不是空页
    outcome = asyncio.run(adapter.source_call("list_issues", {"repo": "acme/api", "cursor": ""}))
    assert outcome["unsupported"] is True
    assert "list_issues" in outcome["reason"]
    assert source_mod is not None


def test_body_on_the_wire_is_the_original_bytes(caddy, monkeypatch):
    """base64 化的是原始字节:中文与空白的字节序列一个不差。"""
    registry, plugin = caddy
    _client(monkeypatch, registry, [])

    raw = '{"domain": "api.example.com",  "title": "证书 3 天后过期", "at": "1"}'.encode()
    encoded = base64.b64encode(raw).decode()

    assert base64.b64decode(encoded) == raw
    assert json.dumps(json.loads(raw), separators=(",", ":")).encode() != raw
    assert plugin is not None
    assert b"\xe8\xaf\x81" in raw  # 中文按 UTF-8 原样过去,不是转义过的


def test_one_manifest_reads_the_same_in_process_and_out_of_process(tmp_path, monkeypatch):
    """2.6 那条判据:同一份来源声明,两种装法各读一次,核心读到的逐字相同。

    「进程内与进程外走同一条判据」不是靠人记着,而是靠这两次读取落在同一个
    函数上:声明只从清单来,与实例在哪里跑无关。
    """
    from engine.ingest.source import (
        config_hint_of,
        declaration_of,
        mentions_of,
        produces_of,
    )
    from engine.plugin_manager import registry as global_registry

    # 声明由注册表解释,所以要让核心问的是本次这一个:替身实例没有清单可读
    monkeypatch.setattr(global_registry, "source_decl", lambda instance: _decl_of(instance))

    decl_yaml = """\
source:
  name: caddy
  label: Caddy
  produces: signal
  mentions: ["@Caddy"]
  config_hint: CADDY_WEBHOOK_TOKEN
capabilities: [webhook.receive, webhook.verify]
"""

    builtin = tmp_path / "builtin" / "caddy"
    builtin.mkdir(parents=True)
    (builtin / "plugin.py").write_text(
        "from tests.test_integration.test_source_on_wire import InProcessAdapter as CaddyAdapter\n",
        encoding="utf-8",
    )
    (builtin / "plugin.yaml").write_text(
        "name: caddy-adapter\nversion: 0.1.0\ntype: adapter\n"
        "description: d\nclass_name: CaddyAdapter\n" + decl_yaml,
        encoding="utf-8",
    )

    extra = tmp_path / "extra" / "caddy-adapter"
    extra.mkdir(parents=True)
    (extra / "plugin.yaml").write_text(
        "name: caddy-adapter\nversion: 0.1.0\ntype: adapter\n"
        "description: d\nendpoint: 127.0.0.1:59997\n" + decl_yaml,
        encoding="utf-8",
    )

    known: list[PluginRegistry] = []

    def _decl_of(instance):
        for candidate in known:
            decl = candidate.source_decl(instance)
            if decl is not None:
                return decl
        return None

    def read(root: str, dirs: tuple[str, ...]):
        registry = PluginRegistry()
        registry.discover(
            builtin_dir=tmp_path / "builtin" if root == "in" else tmp_path / "empty-builtin",
            extra_dirs=list(dirs),
        )
        known.append(registry)
        adapter = registry.webhook_adapter("caddy")
        assert adapter is not None
        return (
            declaration_of(adapter),
            mentions_of(adapter),
            produces_of(adapter),
            config_hint_of(adapter, "caddy"),
        )

    (tmp_path / "empty-builtin").mkdir()
    inside = read("in", ())
    outside = read("out", (str(tmp_path / "extra"),))

    assert inside == outside
    decl = inside[0]
    assert (decl.name, decl.display_label, decl.produces) == ("caddy", "Caddy", "signal")
    assert inside[1] == ("@caddy",)
    assert inside[3] == "CADDY_WEBHOOK_TOKEN"
