# tests/test_integration/test_inventory_discovery.py
"""离线服务器包、双机清单、稳定身份、L0 与断连过期。"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from engine.db.base import Base
from engine.db.models import Tenant
from engine.plugin_manager.manifest import Manifest
from engine.plugin_manager.oci import LocalOCIInstaller, build_offline_package
from engine.resources import apply_inventory, list_resources, mark_inventory_stale, relations_for
PLUGIN_DIR = Path(__file__).resolve().parents[2] / "plugins/builtin/agents/inventory-discovery"
_spec = importlib.util.spec_from_file_location("inventory_discovery_plugin", PLUGIN_DIR / "plugin.py")
plugin_module = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = plugin_module
_spec.loader.exec_module(plugin_module)
InventoryDiscovery = plugin_module.InventoryDiscovery


def test_offline_package_installs_endpoint_plugin(tmp_path):
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    package = build_offline_package(
        [PLUGIN_DIR], tmp_path / "server-fleet.oci", root="inventory-discovery@1.0.0",
        private_key_pem=private_pem, key_id="test",
    )
    installer = LocalOCIInstaller(tmp_path / "install", {"test": public_pem})
    record = installer.install(package)
    assert record["status"] == "installed"
    release_dir = installer.releases / hashlib.sha256(b"inventory-discovery@1.0.0").hexdigest()
    manifest = Manifest.from_yaml(release_dir / "plugin.yaml")
    assert manifest.api_version == 3
    assert manifest.endpoint == "127.0.0.1:50061"
    assert (release_dir / "server.py").is_file()
    from engine.plugin_manager.registry import PluginRegistry

    registry = PluginRegistry()
    registry.discover(builtin_dir=release_dir.parent)
    from engine.shared.config import config

    assert config.get_scope_config("inventory-ssh") is not None
    assert registry.resolve("inventory.read", tenant="", binding="local") is not None


class FakeSandbox:
    def __init__(self, target, key_file, remote_root, ssh_options=""):
        self.target = target
        self.key_file = key_file
        self.remote_root = remote_root
        self.ssh_options = ssh_options
        self.ssh_command = "ssh"

    def _opts(self):
        return []

    async def _run(self, args, timeout_s=10):
        suffix = "A" if "server-1" in self.target else "B"
        command = args[-1]
        if command.startswith("cat /etc/ssh"):
            return 0, f"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI{suffix} host-{suffix}\nhost-{suffix}\nPRETTY_NAME=Alpine Linux 3.20\n", ""
        if command == "ps -o pid,comm,args":
            return 0, "PID COMMAND COMMAND\n1 sshd /usr/sbin/sshd\n2 python3 python3 -m http.server 8000\n3 dockerd dockerd\n", ""
        if "python3 --version" in command:
            return 0, "Python 3.12.7\nDocker version 27.3.1, build fake\nOpenSSH_9.7p1\n", ""
        if command.startswith("docker ps"):
            return 0, "abc123456789|alpine:3.20|nested-acceptance|Up 2 minutes\n", ""
        if command == "netstat -tulpn":
            return 0, "tcp 0 0 0.0.0.0:22 0.0.0.0:* LISTEN 1/sshd\ntcp 0 0 0.0.0.0:8000 0.0.0.0:* LISTEN 2/python3\n", ""
        raise AssertionError(command)


def _two_inventories(monkeypatch):
    monkeypatch.setattr(plugin_module, "SshSandbox", FakeSandbox)
    plugin = InventoryDiscovery()
    plugin.configure(
        "inventory-ssh",
        {"targets": "root@server-1:22,root@server-2:22", "key_file": "/test/key", "timeout_s": 2},
        [],
    )
    result = asyncio.run(plugin.execute_task("discover", {}, SimpleNamespace(tenant="acme")))
    assert result["errors"] == []
    return result["inventories"]


def test_two_servers_have_stable_identities_and_full_inventory(monkeypatch):
    inventories = _two_inventories(monkeypatch)
    assert len(inventories) == 2
    assert inventories[0]["server_external_id"] != inventories[1]["server_external_id"]
    for inventory in inventories:
        kinds = {item["kind"] for item in inventory["resources"]}
        assert {"server", "process", "service", "container", "port"} <= kinds
        server = next(item for item in inventory["resources"] if item["kind"] == "server")
        assert server["attributes"]["fingerprint"].startswith("ssh-ed25519")
        assert server["attributes"]["automation_level"] == "L0"
        assert server["attributes"]["version"].startswith("Alpine")
        assert any(relation["kind"] == "listens" for relation in inventory["relations"])


def test_inventory_upsert_preserves_existing_level_and_disconnect_marks_stale(monkeypatch):
    inventories = _two_inventories(monkeypatch)

    async def run():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)()
        acme, beta = uuid.uuid4(), uuid.uuid4()
        session.add_all([Tenant(id=acme, slug="acme", name="Acme"), Tenant(id=beta, slug="beta", name="Beta")])
        await session.commit()
        for inventory in inventories:
            await apply_inventory(session, acme, inventory)
        await session.commit()
        resources = await list_resources(session, acme)
        assert len(resources) == 20
        assert all((item.attributes or {}).get("automation_level") == "L0" for item in resources)
        assert await list_resources(session, beta) == []
        relations = await relations_for(session, acme, [item.id for item in resources])
        assert any(item.kind == "listens" for item in relations)

        first = inventories[0]
        server = next(item for item in resources if item.key == first["server_external_id"])
        server.attributes = {**server.attributes, "automation_level": "L2"}
        await session.commit()
        await apply_inventory(session, acme, first)
        assert server.attributes["automation_level"] == "L2"

        assert await mark_inventory_stale(
            session, acme, scope=first["scope"], target=first["target"], reason="connection lost"
        ) == 10
        assert server.attributes["stale"] is True
        assert server.attributes["health"] == "stale"
        second_server = next(item for item in resources if item.key == inventories[1]["server_external_id"])
        assert "stale" not in second_server.attributes
        await engine.dispose()

    asyncio.run(run())


def test_discovery_api_returns_partial_errors_and_marks_existing_stale(monkeypatch):
    from engine.api.routes import resources as routes

    inventories = _two_inventories(monkeypatch)

    async def run():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)()
        acme = uuid.uuid4()
        session.add(Tenant(id=acme, slug="acme", name="Acme"))
        for inventory in inventories:
            await apply_inventory(session, acme, inventory)
        await session.commit()
        monkeypatch.setattr(routes, "async_session_factory", lambda: session)
        monkeypatch.setattr(routes, "require", lambda *args: None)
        monkeypatch.setattr(routes, "workspace_access", lambda _request: "acme")
        failed = {
            "scope": inventories[1]["scope"],
            "target": inventories[1]["target"],
            "error": "connection lost",
        }
        monkeypatch.setattr(
            routes.registry,
            "run_capability",
            AsyncMock(return_value={"inventories": [inventories[0]], "errors": [failed]}),
        )
        result = await routes.discover_inventory(routes.InventoryRequestDTO(), object())
        assert result.total == 10
        assert result.errors[0].target == failed["target"]
        stale = [
            item for item in await list_resources(session, acme)
            if item.attributes.get("target") == failed["target"]
        ]
        assert len(stale) == 10
        assert all(item.attributes.get("stale") for item in stale)
        resource_ids = {str(other.id) for other in await list_resources(session, acme)}
        for item in result.items:
            assert all(link.resource_id in resource_ids for link in item.relations)
        await engine.dispose()

    asyncio.run(run())
