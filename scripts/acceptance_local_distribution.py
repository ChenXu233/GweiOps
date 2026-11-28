# scripts/acceptance_local_distribution.py
"""本地发行验收:档位过滤 + 目录不可达 + 离线包安装。"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from engine.plugin_manager.catalog import catalog_status
from engine.plugin_manager.manifest import Manifest
from engine.plugin_manager.oci import LocalOCIInstaller, build_offline_package
from engine.plugin_manager.registry import PluginRegistry
from engine.shared.config import config

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/builtin/agents/inventory-discovery"
RELEASE = "inventory-discovery@1.0.0"


def main() -> None:
    out = {"deployment_mode": config.settings.deployment_mode}

    # 1. 目录:不可达是这一档的常态,不是故障
    configured = catalog_status(getattr(config.settings, "catalog_url", "") or "")
    blocked = catalog_status("http://127.0.0.1:1/catalog.json", timeout_s=1.0)
    out["catalog"] = {
        "configured": configured["configured"],
        "unreachable_is_safe": blocked["configured"] and not blocked["reachable"],
        "reason": blocked["reason"],
    }

    work = Path(tempfile.mkdtemp(prefix="gwei-local-dist-"))
    try:
        # 2. 离线包:不依赖目录即可安装
        private = Ed25519PrivateKey.generate()
        package = build_offline_package(
            [PLUGIN],
            work / "official.oci",
            root=RELEASE,
            private_key_pem=private.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ),
            key_id="acceptance",
        )
        installer = LocalOCIInstaller(work / "install", {"acceptance": private.public_key()})
        record = installer.install(package)
        out["offline_install"] = {"status": record.get("status"), "release": RELEASE}

        release_dir = installer.releases / hashlib.sha256(RELEASE.encode()).hexdigest()
        manifest = Manifest.from_yaml(release_dir / "plugin.yaml")
        out["installed_manifest"] = {
            "api_version": manifest.api_version,
            "endpoint": manifest.endpoint,
            "deployments": list(manifest.deployments),
        }

        # 3. 离线装上的能力可被解析(不需要目录)
        registry = PluginRegistry()
        registry.discover(builtin_dir=release_dir.parent)
        out["resolvable_offline"] = registry.resolve("inventory.read", tenant="", binding="local") is not None
    finally:
        shutil.rmtree(work, ignore_errors=True)

    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
