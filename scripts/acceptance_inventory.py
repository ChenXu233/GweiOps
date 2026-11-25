# scripts/acceptance_inventory.py
"""真实双机验收:离线 OCI -> gRPC -> SSH/Docker -> Resource -> 断连过期。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import uuid
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from engine.db.base import Base
from engine.db.models import Tenant
from engine.plugin_manager.manifest import Manifest
from engine.plugin_manager.oci import LocalOCIInstaller, build_offline_package
from engine.plugin_manager.registry import PluginRegistry
from engine.resources import apply_inventory, list_resources, mark_inventory_stale

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "var" / "inventory-acceptance"
PLUGIN = ROOT / "plugins" / "builtin" / "agents" / "inventory-discovery"
RELEASE = "inventory-discovery@1.0.0"
CONTAINERS = ("gwei-917-server-a", "gwei-917-server-b")


def call(*args: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        list(args), cwd=ROOT, env=env, text=True, capture_output=True, timeout=300
    )
    if result.returncode:
        raise RuntimeError(f"{args[0]} failed({result.returncode}):{result.stderr[-1200:]}")
    return result.stdout.strip()


def clear_work() -> None:
    key = WORK / "id_ed25519"
    if os.name == "nt" and key.exists():
        subprocess.run(["icacls", str(key), "/grant:r", f"{call('whoami')}:F"], check=True)
    if WORK.exists():
        shutil.rmtree(WORK)


def wait_port(port: int, timeout: int = 60) -> None:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.5)
    raise RuntimeError(f"端口 {port} 未就绪")


def prepare_offline() -> tuple[LocalOCIInstaller, Path]:
    private = Ed25519PrivateKey.generate()
    package = build_offline_package(
        [PLUGIN],
        WORK / "server-fleet.oci",
        root=RELEASE,
        private_key_pem=private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
        key_id="acceptance",
    )
    installer = LocalOCIInstaller(WORK / "install", {"acceptance": private.public_key()})
    assert installer.install(package)["status"] == "installed"
    release_dir = installer.releases / hashlib.sha256(RELEASE.encode()).hexdigest()
    assert Manifest.from_yaml(release_dir / "plugin.yaml").endpoint == "127.0.0.1:50061"
    return installer, release_dir


async def persist(inventories, errors):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with sessions() as session:
        acme, beta = uuid.uuid4(), uuid.uuid4()
        session.add_all([Tenant(id=acme, slug="acme", name="Acme"), Tenant(id=beta, slug="beta", name="Beta")])
        for inventory in inventories:
            await apply_inventory(session, acme, inventory)
        for error in errors:
            await mark_inventory_stale(
                session,
                acme,
                scope=error["scope"],
                target=error["target"],
                reason=error["error"],
            )
        await session.commit()
        return engine, session, acme, beta


async def main() -> None:
    process = None
    engine = None
    try:
        for name in CONTAINERS:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        clear_work()
        WORK.mkdir(parents=True)
        key = WORK / "id_ed25519"
        call("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key))
        if os.name == "nt":
            call("icacls", str(key), "/inheritance:r", "/grant:r", f"{call('whoami')}:F")
        public = key.with_suffix(".pub").read_text(encoding="utf-8").strip()
        call("docker", "build", "-t", "gwei-inventory-acceptance:local", "deploy/inventory-acceptance")
        for name, port in zip(CONTAINERS, (22221, 22222), strict=True):
            call(
                "docker", "run", "-d", "--name", name,
                "-v", "/var/run/docker.sock:/var/run/docker.sock",
                "-e", f"SSH_PUBLIC_KEY={public}", "-p", f"{port}:22",
                "gwei-inventory-acceptance:local",
            )
            wait_port(port, 90)

        _installer, release_dir = prepare_offline()
        os.environ["INVENTORY_SSH_TARGETS"] = "root@127.0.0.1:22221,root@127.0.0.1:22222"
        os.environ["INVENTORY_SSH_KEY_FILE"] = str(key)
        os.environ["INVENTORY_SSH_TIMEOUT_S"] = "10"
        plugin_env = dict(
            os.environ,
            INVENTORY_GRPC_PORT="50061",
            INVENTORY_SSH_TARGETS="root@127.0.0.1:22221,root@127.0.0.1:22222",
            INVENTORY_SSH_KEY_FILE=str(key),
            INVENTORY_SSH_TIMEOUT_S="10",
            PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""),
        )
        process = subprocess.Popen(
            [sys.executable, str(release_dir / "server.py")],
            cwd=ROOT,
            env=plugin_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            wait_port(50061, 30)
        except RuntimeError:
            out, err = process.communicate(timeout=5)
            raise RuntimeError(f"插件进程启动失败:{err[-2000:]} {out[-500:]}") from None
        registry = PluginRegistry()
        registry.discover(builtin_dir=release_dir.parent)
        assert registry.resolve("inventory.read", tenant="", binding="local") is not None
        await registry.launch()
        result = await registry.run_capability(
            "inventory.read", {"scope": "inventory-ssh"}, tenant="default", binding="local"
        )
        assert result["errors"] == [], result["errors"]
        assert len(result["inventories"]) == 2
        identities = set()
        for inventory in result["inventories"]:
            identities.add(inventory["server_external_id"])
            kinds = {item["kind"] for item in inventory["resources"]}
            assert {"server", "process", "service", "container", "port"} <= kinds
            assert any(item["kind"] == "container" for item in inventory["resources"])
            ports = {item["attributes"]["port"] for item in inventory["resources"] if item["kind"] == "port"}
            assert {22, 8000} <= ports
            assert all(item["attributes"].get("automation_level", "L0") == "L0" for item in inventory["resources"])
        assert len(identities) == 2

        engine, session, acme, beta = await persist(result["inventories"], [])
        assert len(await list_resources(session, acme)) > 10
        assert await list_resources(session, beta) == []

        call("docker", "stop", "gwei-917-server-b")
        disconnected = await registry.run_capability(
            "inventory.read", {"scope": "inventory-ssh"}, tenant="default", binding="local"
        )
        assert len(disconnected["inventories"]) == 1
        assert len(disconnected["errors"]) == 1
        error = disconnected["errors"][0]
        stale_count = await mark_inventory_stale(
            session, acme, scope=error["scope"], target=error["target"], reason=error["error"]
        )
        await session.commit()
        assert stale_count > 0
        stale = [item for item in await list_resources(session, acme) if item.attributes.get("target") == error["target"]]
        assert stale and all(item.attributes.get("stale") for item in stale)
        print(json.dumps({
            "status": "ok",
            "offline_install": True,
            "servers": 2,
            "identities": sorted(identities),
            "stale_after_disconnect": stale_count,
            "cross_workspace_visible": 0,
        }, ensure_ascii=False))
    finally:
        if process is not None:
            process.terminate()
            try:
                process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
        if engine is not None:
            await engine.dispose()
        for name in CONTAINERS:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        clear_work()


if __name__ == "__main__":
    asyncio.run(main())
