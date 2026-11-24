# tests/test_integration/test_compose_grpc_demo.py
"""默认开发编排与多语言协议生成的静态/本地验收。"""

from __future__ import annotations

from pathlib import Path

import shutil

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_default_dev_compose_starts_and_discovers_external_demo():
    compose = yaml.safe_load((ROOT / "docker-compose.override.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    demo = services["grpc-plugin-demo"]
    engine = services["engine"]
    assert demo["entrypoint"][0] == "python"
    assert "0.0.0.0" in demo["entrypoint"]
    assert demo["healthcheck"]["test"][0] == "CMD"
    assert engine["depends_on"]["grpc-plugin-demo"]["condition"] == "service_healthy"
    assert engine["environment"]["PLUGINS_EXTRA_DIRS"] == "/plugins-extra"
    assert engine["environment"]["PLUGINS_GRPC"] == "demo-remote-scan=grpc-plugin-demo:50055"
    assert "./deploy/grpc-plugin-demo:/plugins-extra/grpc-plugin-demo:ro" in engine["volumes"]
    assert "grpc-demo-data" in compose["volumes"]


def test_demo_manifest_is_discoverable_without_python_entrypoint():
    manifest = yaml.safe_load(
        (ROOT / "deploy/grpc-plugin-demo/plugin.yaml").read_text(encoding="utf-8")
    )
    assert manifest["default_enabled"] is True
    assert manifest["endpoint"]
    assert "class_name" not in manifest
    assert manifest["effects"]["scan.todos"]["verify"]


def test_compose_endpoint_override_applies_to_named_manifest_only():
    from types import SimpleNamespace
    from engine.plugin_manager.grpc_loader import resolve_manifest_endpoint

    manifest = SimpleNamespace(name="demo-remote-scan", endpoint="127.0.0.1:50055")
    assert resolve_manifest_endpoint(
        manifest, "demo-remote-scan=grpc-plugin-demo:50055,other=other:50051"
    ) == "grpc-plugin-demo:50055"
    other = SimpleNamespace(name="unrelated", endpoint="127.0.0.1:50051")
    assert resolve_manifest_endpoint(other, "demo-remote-scan=grpc-plugin-demo:50055") == "127.0.0.1:50051"


def test_proto_generates_python_cpp_java_and_language_neutral_descriptor(tmp_path):
    pytest.importorskip("grpc_tools", reason="协议生成验收需要 grpcio-tools")
    if shutil.which("protoc") is None:
        pytest.skip("C++/Java 生成验收需要完整 protoc")
    from scripts.check_proto_languages import generate

    evidence = generate(tmp_path)
    assert evidence["python_grpc"] is True
    assert evidence["cpp_header"] is True
    assert evidence["cpp_source"] is True
    assert evidence["java_sources"] >= 1
    assert set(evidence["descriptor_methods"]) == {
        "Startup", "Shutdown", "HealthCheck", "Configure",
        "HandleEvent", "ExecuteTask", "HandleHook",
    }
