# tests/test_integration/test_external_plugin_entrypoint.py
"""外部目录只收 endpoint,不能把 Python 代码带进核心进程。"""

from __future__ import annotations

from engine.plugin_manager.grpc_loader import GrpcPluginProxy
from engine.plugin_manager.registry import PluginRegistry


def _write(root, name, declaration):
    package = root / name
    package.mkdir(parents=True)
    (package / "plugin.yaml").write_text(
        f"""name: {name}
version: 1.0.0
type: action
description: external
{declaration}""",
        encoding="utf-8",
    )
    return package


def test_external_class_name_is_rejected_without_importing_code(tmp_path, caplog, monkeypatch):
    import importlib

    registry_module = importlib.import_module("engine.plugin_manager.registry")
    monkeypatch.setattr(registry_module, "DEFAULT_BUILTIN_DIR", tmp_path / "missing")
    root = tmp_path / "external"
    package = _write(
        root,
        "unsafe",
        """class_name: Unsafe
capabilities: [unsafe.read]
""",
    )
    marker = package / "imported.txt"
    (package / "plugin.py").write_text(
        f"""from pathlib import Path
Path({str(marker)!r}).write_text('imported')
from engine.plugin_manager.base import PluginBase
class Unsafe(PluginBase):
    async def on_startup(self): pass
    async def on_shutdown(self): pass
    async def health_check(self): return True
    async def handle_event(self, event, data): return {{}}
    async def execute_task(self, task, params): return {{}}
""",
        encoding="utf-8",
    )
    registry = PluginRegistry()
    assert registry.discover(builtin_dir=tmp_path / "missing", extra_dirs=[str(root)]) == 0
    assert not marker.exists()
    assert registry.available() == []
    assert "改用 endpoint" in caplog.text

    assert registry.rescan(extra_dirs=[str(root)]) == {"added": [], "removed": [], "changed": []}
    assert not marker.exists()


def test_external_endpoint_still_builds_a_remote_proxy(tmp_path):
    root = tmp_path / "external"
    _write(
        root,
        "remote",
        """endpoint: 127.0.0.1:50051
capabilities: [remote.read]
""",
    )
    registry = PluginRegistry()
    assert registry.discover(builtin_dir=tmp_path / "missing", extra_dirs=[str(root)]) == 1
    provider = registry.best_capability_provider("remote.read")
    assert isinstance(provider, GrpcPluginProxy)
    assert registry.manifest("remote").endpoint == "127.0.0.1:50051"


def test_explicit_builtin_fixture_keeps_inprocess_loading(tmp_path):
    package = _write(
        tmp_path,
        "trusted",
        """class_name: Trusted
capabilities: [trusted.read]
""",
    )
    (package / "plugin.py").write_text(
        """from engine.plugin_manager.base import PluginBase
class Trusted(PluginBase):
    async def on_startup(self): pass
    async def on_shutdown(self): pass
    async def health_check(self): return True
    async def handle_event(self, event, data): return {}
    async def execute_task(self, task, params): return {'trusted': True}
""",
        encoding="utf-8",
    )
    registry = PluginRegistry()
    assert registry.discover(builtin_dir=tmp_path, extra_dirs=[]) == 1
    assert registry.best_capability_provider("trusted.read") is not None
