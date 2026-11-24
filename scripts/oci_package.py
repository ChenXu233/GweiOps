# scripts/oci_package.py
"""GweiOps OCI 离线包命令行。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.plugin_manager.oci import LocalOCIInstaller, build_offline_package  # noqa: E402


def trusted(values: list[str]) -> dict[str, bytes]:
    result = {}
    for value in values:
        key_id, separator, path = value.partition("=")
        if not separator or not key_id.strip():
            raise ValueError("--trusted-key 需要 key-id=/path/to/public.pem")
        result[key_id.strip()] = Path(path).read_bytes()
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="签名 OCI 插件离线包")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build")
    build.add_argument("--plugin-dir", action="append", required=True, type=Path)
    build.add_argument("--output", required=True, type=Path)
    build.add_argument("--root", required=True)
    build.add_argument("--private-key", required=True, type=Path)
    build.add_argument("--key-id", required=True)

    install = sub.add_parser("install")
    install.add_argument("--package", required=True, type=Path)
    install.add_argument("--install-root", required=True, type=Path)
    install.add_argument("--slot", default="")
    install.add_argument("--trusted-key", action="append", required=True)

    for command in ("rollback", "uninstall"):
        action = sub.add_parser(command)
        action.add_argument("--install-root", required=True, type=Path)
        action.add_argument("--slot", required=True)

    state = sub.add_parser("state")
    state.add_argument("--install-root", required=True, type=Path)
    args = parser.parse_args()
    if args.command == "build":
        output = build_offline_package(
            args.plugin_dir,
            args.output,
            root=args.root,
            private_key_pem=args.private_key.read_bytes(),
            key_id=args.key_id,
        )
        result = {"package": str(output), "root": args.root}
    else:
        keys = trusted(args.trusted_key) if args.command == "install" else {}
        installer = LocalOCIInstaller(args.install_root, keys)
        if args.command == "install":
            result = installer.install(args.package, slot=args.slot)
        elif args.command == "rollback":
            result = installer.rollback(args.slot)
        elif args.command == "uninstall":
            result = installer.uninstall(args.slot)
        else:
            result = installer.state()
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
