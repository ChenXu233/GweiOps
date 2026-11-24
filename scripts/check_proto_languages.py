# scripts/check_proto_languages.py
"""Python 桩始终可生成;C++/Java 验收显式要求完整 protoc。"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from pathlib import Path

from google.protobuf import descriptor_pb2
from grpc_tools import protoc

ROOT = Path(__file__).resolve().parents[1]
PROTO_DIR = ROOT / "proto"
PROTO = PROTO_DIR / "plugin.proto"
METHODS = {
    "Startup", "Shutdown", "HealthCheck", "Configure",
    "HandleEvent", "ExecuteTask", "HandleHook",
}


def _check_descriptor(path: Path) -> list[str]:
    files = descriptor_pb2.FileDescriptorSet()
    files.ParseFromString(path.read_bytes())
    services = [service for item in files.file for service in item.service]
    if len(services) != 1 or services[0].name != "PluginService":
        raise RuntimeError("描述符里没有唯一的 PluginService")
    methods = [method.name for method in services[0].method]
    if set(methods) != METHODS:
        raise RuntimeError(f"PluginService 方法不完整:{methods}")
    return methods


def generate(out: Path, *, python_only: bool = False) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    targets = {name: out / name for name in ("python", "cpp", "java")}
    for directory in targets.values():
        directory.mkdir(parents=True, exist_ok=True)
    descriptor = out / "plugin.pb"
    common = ["grpc_tools.protoc", f"-I{PROTO_DIR}", str(PROTO)]
    python_result = protoc.main(
        common
        + [
            f"--python_out={targets['python']}",
            f"--grpc_python_out={targets['python']}",
            f"--descriptor_set_out={descriptor}",
        ]
    )
    if python_result != 0:
        raise RuntimeError(f"Python 协议生成失败:{python_result}")
    methods = _check_descriptor(descriptor)
    evidence = {
        "python_grpc": (targets["python"] / "plugin_pb2_grpc.py").is_file(),
        "cpp_header": False,
        "cpp_source": False,
        "java_sources": 0,
        "descriptor_methods": methods,
    }
    if not evidence["python_grpc"]:
        raise RuntimeError("Python gRPC 桩没有生成")
    if python_only:
        return evidence
    compiler = shutil.which("protoc")
    if compiler is None:
        raise RuntimeError("C++/Java 验收需要完整 protoc;只装 grpcio-tools 不够")
    for language in ("cpp", "java"):
        subprocess.run(
            [compiler, f"-I{PROTO_DIR}", f"--{language}_out={targets[language]}", str(PROTO)],
            check=True,
        )
    evidence.update(
        {
            "cpp_header": (targets["cpp"] / "plugin.pb.h").is_file(),
            "cpp_source": (targets["cpp"] / "plugin.pb.cc").is_file(),
            "java_sources": len(list(targets["java"].rglob("*.java"))),
        }
    )
    if not evidence["cpp_header"] or not evidence["cpp_source"] or not evidence["java_sources"]:
        raise RuntimeError(f"多语言生成产物缺失:{evidence}")
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--python-only", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            generate(args.out.resolve(), python_only=args.python_only),
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
