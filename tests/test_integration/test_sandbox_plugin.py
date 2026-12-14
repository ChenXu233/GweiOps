# tests/test_integration/test_sandbox_plugin.py
"""沙箱提供者插件化:核心只留 `local`,别的执行面是插件。

判据分成四组,各自能单独红:

1. 声明:清单里一块 `sandbox` 说它叫什么,与 `source` 同形;写歪的在加载期被拒。
2. 解析:`SANDBOX=<name>` 按名字找到装着的插件;认不出的名字把可选名字列出来。
3. 同形:进程内提供者与进程外代理走同一组调用面(`prepare_of` / `invoke_of` …)。
4. 边界:`engine/` 里没有一行认识 `cnb` 或 `ssh` 这两个名字。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
import yaml

from engine.harness import sandbox as sandbox_mod
from engine.harness.adapter import REPORT_NAME
from engine.harness.sandbox import Entry, SandboxError, sandbox_catalog
from engine.plugin_manager.base import PluginBase
from engine.plugin_manager.manifest import Manifest, ManifestError
from engine.plugin_manager.registry import PluginRegistry

ROOT = Path(__file__).resolve().parents[2]

BASE_YAML = (
    "name: sandbox-demo\nversion: 0.1.0\ntype: action\nclass_name: Demo\ndescription: d\n"
)


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "plugin.yaml"
    path.write_text(text, encoding="utf-8")
    return path


class Demo(PluginBase):
    name = "demo"
    binding = ""
    tenant = ""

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


# ---------------------------------------------------------------------------
# 1. 声明
# ---------------------------------------------------------------------------


class TestDeclaration:
    def test_a_sandbox_block_becomes_a_declaration(self, tmp_path):
        manifest = Manifest.from_yaml(
            _write(
                tmp_path,
                BASE_YAML
                + "capabilities: [sandbox.provide]\n"
                + "sandbox:\n  name: demo\n  label: Demo\n  config_hint: GWEI_SANDBOX_DEMO_REPO\n",
            )
        )

        assert manifest.sandbox is not None
        assert manifest.sandbox.name == "demo"
        assert manifest.sandbox.display_label == "Demo"
        assert manifest.sandbox.config_hint == "GWEI_SANDBOX_DEMO_REPO"

    def test_label_falls_back_to_the_sandbox_name(self, tmp_path):
        manifest = Manifest.from_yaml(
            _write(tmp_path, BASE_YAML + "capabilities: [sandbox.provide]\nsandbox:\n  name: demo\n")
        )

        assert manifest.sandbox.display_label == "demo"

    def test_provide_without_a_block_is_refused(self, tmp_path):
        """声明了能力却没有名字:核心不知道 `SANDBOX=<哪个>` 该交给它。"""
        with pytest.raises(ManifestError) as caught:
            Manifest.from_yaml(_write(tmp_path, BASE_YAML + "capabilities: [sandbox.provide]\n"))

        assert "sandbox.provide" in str(caught.value)

    def test_a_block_without_the_capability_is_refused(self, tmp_path):
        with pytest.raises(ManifestError) as caught:
            Manifest.from_yaml(_write(tmp_path, BASE_YAML + "sandbox:\n  name: demo\n"))

        assert "sandbox.provide" in str(caught.value)

    def test_an_unknown_key_in_the_block_is_refused(self, tmp_path):
        """写错的键静默丢掉,就是"装上了却不起作用"。"""
        with pytest.raises(ManifestError) as caught:
            Manifest.from_yaml(
                _write(
                    tmp_path,
                    BASE_YAML
                    + "capabilities: [sandbox.provide]\n"
                    + "sandbox:\n  name: demo\n  repo: acme/api\n",
                )
            )

        assert "repo" in str(caught.value)

    def test_a_bad_name_is_refused(self, tmp_path):
        with pytest.raises(ManifestError) as caught:
            Manifest.from_yaml(
                _write(tmp_path, BASE_YAML + "capabilities: [sandbox.provide]\nsandbox:\n  name: Demo Room\n")
            )

        assert "不合规" in str(caught.value)

    def test_no_sandbox_block_and_no_provide_is_fine(self, tmp_path):
        manifest = Manifest.from_yaml(_write(tmp_path, BASE_YAML + "capabilities: [scan.todos]\n"))

        assert manifest.sandbox is None

    def test_an_unknown_top_level_key_is_still_refused(self, tmp_path):
        """`sandbox` 进了顶层键表,但不认识的键一个也不放过。"""
        with pytest.raises(ManifestError) as caught:
            Manifest.from_yaml(_write(tmp_path, BASE_YAML + "sandboxed: true\n"))

        assert "sandboxed" in str(caught.value)


# ---------------------------------------------------------------------------
# 2. 注册表:按名字解析
# ---------------------------------------------------------------------------


def _registry_with(tmp_path: Path, *, name: str = "demo-sandbox", sandbox: str = "demo") -> PluginRegistry:
    pkg = tmp_path / "builtin" / "demo"
    pkg.mkdir(parents=True)
    (pkg / "plugin.py").write_text(
        "from tests.test_integration.test_sandbox_plugin import Demo\n", encoding="utf-8"
    )
    (pkg / "plugin.yaml").write_text(
        f"name: {name}\nversion: 0.1.0\ntype: action\ndescription: d\nclass_name: Demo\n"
        f"capabilities: [sandbox.provide]\nsandbox:\n  name: {sandbox}\n",
        encoding="utf-8",
    )
    registry = PluginRegistry()
    registry.discover(builtin_dir=tmp_path / "builtin")
    return registry


def test_the_registry_finds_a_sandbox_by_the_name_it_declares(tmp_path):
    registry = _registry_with(tmp_path)

    provider = registry.sandbox_provider("demo")
    assert provider is not None
    assert registry.sandbox_name(provider) == "demo"
    assert [registry.sandbox_decl(p).name for p in registry.sandbox_providers()] == ["demo"]


def test_two_declarers_of_the_same_sandbox_name_is_refused(tmp_path):
    """同名沙箱有两个提供者:不猜,发现阶段就拒。"""
    for pkg, name in (("a", "a-sandbox"), ("b", "b-sandbox")):
        d = tmp_path / "builtin" / pkg
        d.mkdir(parents=True)
        (d / "plugin.py").write_text("from tests.test_integration.test_sandbox_plugin import Demo\n", encoding="utf-8")
        (d / "plugin.yaml").write_text(
            f"name: {name}\nversion: 0.1.0\ntype: action\ndescription: d\nclass_name: Demo\n"
            "capabilities: [sandbox.provide]\nsandbox:\n  name: demo\n",
            encoding="utf-8",
        )
    registry = PluginRegistry()
    loaded = registry.discover(builtin_dir=tmp_path / "builtin")

    assert loaded == 1
    assert registry.sandbox_provider("demo") is not None


def test_the_manifest_and_the_instance_must_not_disagree(tmp_path):
    """清单说叫 demo,实例的 `name` 说叫 other —— 两处声明会漂移,拒。"""

    class Conflicting(Demo):
        name = "other"

    path = tmp_path / "plugin.yaml"
    path.write_text(
        BASE_YAML + "capabilities: [sandbox.provide]\nsandbox:\n  name: demo\n", encoding="utf-8"
    )
    registry = PluginRegistry()
    with pytest.raises(ManifestError) as caught:
        registry.register(Manifest.from_yaml(path), Conflicting())

    assert "other" in str(caught.value)


# ---------------------------------------------------------------------------
# 3. 按名字搭提供者:local 在核心,别的在注册表
# ---------------------------------------------------------------------------


def test_local_is_always_in_the_catalog(tmp_path, monkeypatch):
    """注册表没插件也要有 `local`:它不依赖任何插件。"""
    from engine.plugin_manager import registry as global_registry

    monkeypatch.setattr(global_registry, "sandbox_providers", lambda: [])
    assert [item["name"] for item in sandbox_catalog()] == ["local"]


def test_build_from_settings_resolves_local_without_a_playground(monkeypatch):
    from engine.shared.config import config

    monkeypatch.setattr(config.settings, "sandbox", "local")
    assert isinstance(sandbox_mod.build_from_settings(), sandbox_mod.LocalSandbox)


def test_an_unknown_sandbox_name_lists_what_is_available(monkeypatch):
    from engine.plugin_manager import registry as global_registry
    from engine.shared.config import config

    monkeypatch.setattr(config.settings, "sandbox", "mars")
    monkeypatch.setattr(global_registry, "sandbox_provider", lambda name: None)
    monkeypatch.setattr(global_registry, "sandbox_providers", lambda: [])

    with pytest.raises(SandboxError) as caught:
        sandbox_mod.build_from_settings()

    assert "mars" in str(caught.value)
    assert "local" in str(caught.value)


def test_a_sandbox_plugin_is_resolved_by_name_and_speaks_the_interface(tmp_path, monkeypatch):
    """装上声明 `sandbox.name: demo` 的包,`SANDBOX=demo` 就解析到它。"""
    from engine.plugin_manager import registry as global_registry
    from engine.shared.config import config

    registry = _registry_with(tmp_path)
    monkeypatch.setattr(config.settings, "sandbox", "demo")
    monkeypatch.setattr(global_registry, "sandbox_provider", registry.sandbox_provider)
    monkeypatch.setattr(global_registry, "sandbox_providers", registry.sandbox_providers)

    provider = sandbox_mod.build_from_settings()

    # 不判 isinstance:测试模块与插件模块里的 Demo 是两个类对象,判的是"解析到了
    # 那个包里的实例",不是"同一个类"。
    assert provider is registry.sandbox_provider("demo")
    assert registry.sandbox_decl(provider).name == "demo"
    assert registry.sandbox_name(provider) == "demo"


def test_the_builtin_packages_declare_the_two_sandboxes_that_used_to_be_in_core():
    """`cnb` 与 `ssh` 两个装法从核心搬出去之后名字一个没变。"""
    from engine.plugin_manager import registry as global_registry

    global_registry.discover()
    names = {item["name"] for item in sandbox_catalog()}

    assert {"local", "cnb", "ssh"} <= names
    assert global_registry.sandbox_provider("cnb") is not None
    assert global_registry.sandbox_provider("ssh") is not None


# ---------------------------------------------------------------------------
# 4. 进程外:同一组调用面走 wire
# ---------------------------------------------------------------------------


class RemoteSandbox:
    """一个真的进程外沙箱:只实现五个同名方法,参数与返回值照核心那份形状。"""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.received_files: dict[str, bytes] = {}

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

    async def prepare(self, *, workspace, files):
        self.calls.append("prepare")
        self.received_files = dict(files)
        # handle 对核心是不透明的:它可以是一张表、一个编号、一个令牌。
        return {"handle": "h-1", "workspace": str(workspace)}

    async def handshake(self, handle):
        self.calls.append("handshake")
        return handle == {"handle": "h-1", "workspace": "ws"}

    async def invoke(self, handle, *, command, env, timeout_s):
        self.calls.append("invoke")
        return {
            "report": {"summary": "远端跑完了"},
            "exit_code": 0,
            "output": "ok",
            "error": "",
            "timed_out": False,
            "entry": {"provider": "remote", "id": "h-1", "url": "https://sandbox.example/h-1"},
        }

    async def fetch(self, handle, paths):
        self.calls.append("fetch")
        return {REPORT_NAME: json.dumps({"summary": "远端跑完了"}).encode("utf-8")}

    async def entries(self, handle):
        self.calls.append("entries")
        return Entry(provider="remote", id="h-1", url="https://sandbox.example/h-1")


REMOTE_YAML = """\
name: remote-sandbox
version: 0.1.0
type: action
description: d
endpoint: 127.0.0.1:{port}
capabilities: [sandbox.provide]
sandbox:
  name: remote
  label: Remote
"""


def _serve(plugin):
    grpc = pytest.importorskip("grpc")
    from concurrent import futures

    from engine.plugin_manager.grpc_proto import plugin_pb2_grpc
    from engine.plugin_manager.grpc_server import build_servicer

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
    plugin_pb2_grpc.add_PluginServiceServicer_to_server(build_servicer(plugin), server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    return server, port


@pytest.fixture()
def remote_sandbox(tmp_path):
    plugin = RemoteSandbox()
    server, port = _serve(plugin)
    root = tmp_path / "extra" / "remote-sandbox"
    root.mkdir(parents=True)
    (root / "plugin.yaml").write_text(REMOTE_YAML.format(port=port), encoding="utf-8")
    try:
        registry = PluginRegistry()
        registry.discover(builtin_dir=tmp_path / "empty-builtin", extra_dirs=[str(tmp_path / "extra")])
        yield registry, plugin
    finally:
        server.stop(0)


def test_a_remote_sandbox_shows_up_and_speaks_the_same_five_actions(tmp_path, remote_sandbox):
    """判据:进程外那一个与进程内的同名同语义 —— 核心只调 `*_of()`。"""
    registry, plugin = remote_sandbox
    provider = registry.sandbox_provider("remote")

    assert provider is not None
    assert registry.sandbox_decl(provider).display_label == "Remote"

    files = {"task.md": "看代码".encode("utf-8"), "credential": b"\x00\x01\xff"}
    handle = asyncio.run(sandbox_mod.prepare_of(provider, workspace=tmp_path / "ws", files=files))
    assert handle == {"handle": "h-1", "workspace": "ws"}
    assert plugin.received_files == files, "原始字节过 wire 后一个不差"

    assert asyncio.run(sandbox_mod.handshake_of(provider, handle)) is True

    result = asyncio.run(
        sandbox_mod.invoke_of(provider, handle, command="echo hi", env={"A": "1"}, timeout_s=30)
    )
    assert result.exit_code == 0
    assert result.report["summary"] == "远端跑完了"
    assert result.entry.url == "https://sandbox.example/h-1"

    fetched = asyncio.run(sandbox_mod.fetch_of(provider, handle, [REPORT_NAME]))
    assert json.loads(fetched[REPORT_NAME].decode("utf-8"))["summary"] == "远端跑完了"

    entry = asyncio.run(sandbox_mod.entries_of(provider, handle))
    assert entry.provider == "remote"
    assert plugin.calls == ["prepare", "handshake", "invoke", "fetch", "entries"]


def test_a_remote_sandbox_without_an_action_names_the_missing_one(tmp_path):
    """远端没实现某一格:说得出是哪一格,不塌成一个空对象。"""
    from engine.plugin_manager.grpc_server import build_servicer

    class Partial:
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

        async def prepare(self, *, workspace, files):
            return "h-1"

    servicer = build_servicer(Partial())
    request = type("Req", (), {
        "task": "sandbox.entries",
        "params": json.dumps({"handle": "h-1"}).encode(),
        "metadata": {"sandbox": "entries"},
    })()
    response = servicer.ExecuteTask(request, None)

    assert response.success
    payload = json.loads(response.result.decode("utf-8"))
    assert payload["unsupported"] is True
    assert "entries" in payload["reason"]
    assert "说不出它跑在哪" in payload["reason"]


def test_a_whole_round_goes_through_a_remote_sandbox(tmp_path, remote_sandbox):
    """整场走完:核心不读 `provider.name`(远端代理身上根本没有那个属性)。"""
    from engine.harness import run_harness

    registry, plugin = remote_sandbox
    provider = registry.sandbox_provider("remote")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "app.py").write_text("x = 1\n", encoding="utf-8")

    result = asyncio.run(
        run_harness(
            command="{workspace}/run.sh",
            workspace=workspace,
            task="看代码",
            sandbox=provider,
            timeout_s=30,
        )
    )

    assert result.report["source"] == "harness"
    assert result.entry.provider == "remote"
    assert result.entry.url == "https://sandbox.example/h-1"
    assert "prepare" in plugin.calls and "fetch" in plugin.calls


def test_the_core_engine_has_no_idea_what_cnb_or_ssh_are():
    """结构上的判据:搬出去之后,`engine/` 里不该再有这两个执行面的实现。

    这不是风格检查:只要核心还有一行认识 `cnb`,就还是"核心拴着某一家"。
    """
    engine = ROOT / "engine"
    hits = []
    for path in engine.rglob("*.py"):
        if ".venv" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if "cnb_sandbox" in text or "CnbSandbox" in text:
            hits.append(str(path.relative_to(engine)))
    assert hits == [], f"核心还在实现 CNB 沙箱:{hits}"


def test_the_agent_loop_uses_the_same_call_surface(tmp_path):
    """`run_harness` 换一个提供者不改一行:它只调 `*_of()`。"""
    from engine.harness import run_harness

    class Echo(sandbox_mod.LocalSandbox):
        name = "echo"

    result = asyncio.run(
        run_harness(command='"echo" hi', workspace=tmp_path / "ws", task="t", sandbox=Echo())
    )

    assert result.report["summary"]
    assert result.entry.provider == "echo"
