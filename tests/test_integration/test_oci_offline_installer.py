# tests/test_integration/test_oci_offline_installer.py
"""断外网的签名 OCI 包安装、升级、回滚、失败保护与卸载。"""

from __future__ import annotations

import asyncio
import base64
import json
import socket
from pathlib import Path

import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from engine.change_unit import ChangeUnit, Effect, JsonlLedger
from engine.plugin_manager.bundle import BundleError, manifest_digest
from engine.plugin_manager.manifest import Manifest
from engine.plugin_manager.oci import LocalOCIInstaller, OCIError, build_offline_package

CORE = ">=0.1.0 <0.2.0"


def keys():
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private_pem, public_pem


def version_dirs(parent: Path, version: str):
    parent.mkdir(parents=True, exist_ok=True)
    leaf = parent / f"leaf-{version}"
    bundle = parent / f"bundle-{version}"
    leaf.mkdir()
    bundle.mkdir()
    (leaf / "plugin.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "leaf", "version": version, "type": "action", "description": "leaf",
                "apiVersion": "v3", "endpoint": "127.0.0.1:50051",
                "requires": {"core": CORE}, "capabilities": [],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (leaf / "payload.txt").write_text(version, encoding="utf-8")
    parsed_leaf = Manifest.from_yaml(leaf / "plugin.yaml")
    (bundle / "plugin.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "pack", "version": version, "type": "bundle", "description": "pack",
                "apiVersion": "v3", "requires": {"core": CORE},
                "permission_ceiling": {},
                "children": [
                    {
                        "id": "leaf", "release": parsed_leaf.release,
                        "digest": manifest_digest(parsed_leaf), "required": True,
                    }
                ],
                "exports": {},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return [leaf, bundle], f"pack@{version}"


def package(parent: Path, version: str, private, *, complete=True):
    dirs, root = version_dirs(parent, version)
    selected = dirs if complete else [dirs[1]]
    output = parent / f"package-{version}"
    build_offline_package(
        selected, output, root=root, private_key_pem=private, key_id="official"
    )
    return output, root


def test_offline_install_upgrade_rollback_failure_and_uninstall(tmp_path, monkeypatch):
    private, public = keys()
    first, _ = package(tmp_path, "1.0.0", private)
    second, _ = package(tmp_path, "2.0.0", private)
    broken, _ = package(tmp_path, "3.0.0", private, complete=False)
    installer = LocalOCIInstaller(tmp_path / "installed", {"official": public})

    real_socket = socket.socket

    def no_network(*args, **kwargs):
        raise AssertionError("offline install attempted network access")

    monkeypatch.setattr(socket, "socket", no_network)
    installed = installer.install(first)
    assert installed["current"] == "pack@1.0.0"
    assert installed["changed"] is True
    assert installer.install(first)["changed"] is False

    with pytest.raises(BundleError) as missing:
        installer.install(broken)
    assert missing.value.code == "release_missing"
    assert installer.registry("pack").plan("pack@1.0.0")["root"]["version"] == "1.0.0"

    upgraded = installer.install(second)
    assert upgraded["current"] == "pack@2.0.0"
    assert upgraded["previous"] == "pack@1.0.0"
    assert installer.registry("pack").plan("pack@2.0.0")["root"]["version"] == "2.0.0"
    rolled_back = installer.rollback("pack")
    assert rolled_back["current"] == "pack@1.0.0"
    assert installer.registry("pack").plan("pack@1.0.0")["root"]["version"] == "1.0.0"

    monkeypatch.setattr(socket, "socket", real_socket)
    ledger = JsonlLedger(tmp_path / "changes.jsonl")
    unit = ChangeUnit(
        intent={"summary": "keep"}, effect=Effect(task="noop", args={}, undo_task="undo")
    )
    asyncio.run(ledger.append(unit))
    before = (tmp_path / "changes.jsonl").read_bytes()
    uninstalled = installer.uninstall("pack")
    assert uninstalled["status"] == "uninstalled"
    with pytest.raises(OCIError, match="没有活动安装"):
        installer.registry("pack")
    assert (tmp_path / "changes.jsonl").read_bytes() == before
    assert asyncio.run(ledger.read())[0]["id"] == unit.id


@pytest.mark.parametrize("filename", ["docker-compose.yml", "docker-compose.override.yml", "docker-compose.prod.yml"])
def test_default_engine_compose_has_no_docker_socket(filename):
    compose = yaml.safe_load((Path(__file__).resolve().parents[2] / filename).read_text(encoding="utf-8"))
    engine = compose["services"]["engine"]
    volumes = engine.get("volumes") or []
    assert not any("docker.sock" in str(volume) for volume in volumes)
    assert "group_add" not in engine


def test_state_write_failure_keeps_old_version_active(tmp_path, monkeypatch):
    private, public = keys()
    first, _ = package(tmp_path, "1.0.0", private)
    second, _ = package(tmp_path, "2.0.0", private)
    installer = LocalOCIInstaller(tmp_path / "installed", {"official": public})
    installer.install(first)
    save = installer._save

    def fail_save(state):
        raise OSError("disk full")

    monkeypatch.setattr(installer, "_save", fail_save)
    with pytest.raises(OSError, match="disk full"):
        installer.install(second)
    monkeypatch.setattr(installer, "_save", save)
    assert installer.registry("pack").plan("pack@1.0.0")["root"]["version"] == "1.0.0"


def test_signature_and_digest_tampering_are_rejected(tmp_path):
    private, public = keys()
    signed, _ = package(tmp_path / "signed", "1.0.0", private)
    signature_path = signed / "gweiops-signature.json"
    signature = json.loads(signature_path.read_text(encoding="utf-8"))
    raw = bytearray(base64.b64decode(signature["signature"]))
    raw[0] ^= 1
    signature["signature"] = base64.b64encode(raw).decode("ascii")
    signature_path.write_text(json.dumps(signature), encoding="utf-8")
    installer = LocalOCIInstaller(tmp_path / "trust", {"official": public})
    with pytest.raises(OCIError) as invalid:
        installer.install(signed)
    assert invalid.value.code == "signature_invalid"

    clean, _ = package(tmp_path / "clean", "2.0.0", private)
    blob = next((clean / "blobs" / "sha256").iterdir())
    original = blob.read_bytes()
    blob.write_bytes(original + b"tamper")
    with pytest.raises(OCIError) as mismatch:
        installer.install(clean)
    assert mismatch.value.code in ("digest_mismatch", "signed_content_mismatch", "package_invalid")
