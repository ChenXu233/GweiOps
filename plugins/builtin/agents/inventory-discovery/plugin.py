# plugins/builtin/agents/inventory-discovery/plugin.py
"""SSH 只读发现:没有 shell 模板由模型生成,只有固定的只读命令。"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any

from engine.harness.sandbox import SshSandbox
from engine.plugin_manager.base import PluginBase

ENV_PREFIX = "INVENTORY_SSH_"
REQUIRED = ("targets", "key_file")


class InventoryError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _brief(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:300]


def split_target(raw: str) -> tuple[str, str]:
    """`user@host:port` → (`user@host`, `-p port`);ssh/scp 本身不认 host:port 写法。"""
    if raw.count(":") == 1:
        host, port = raw.rsplit(":", 1)
        if port.isdigit():
            return host, f"-p {port}"
    return raw, ""


class InventoryDiscovery(PluginBase):
    binding = "local"
    tenant = ""

    def __init__(self):
        self._scope_values: dict[str, Any] = {}

    def configure(self, scope: str, values: dict[str, Any], missing: list[str]) -> None:
        if scope != "inventory-ssh":
            return
        if missing:
            self._scope_values = {}
            raise InventoryError("SSH 配置缺项:" + ", ".join(missing))
        self._scope_values = dict(values)

    async def on_startup(self):
        return None

    async def on_shutdown(self):
        return None

    def _values(self) -> tuple[dict[str, Any], list[str]]:
        """核心推送的值优先;独立进程(验收/调试)退回自己的环境变量。"""
        if self._scope_values:
            return dict(self._scope_values), []
        values = {
            key: os.environ.get(f"{ENV_PREFIX}{key.upper()}", "")
            for key in (*REQUIRED, "timeout_s")
        }
        missing = [f"{ENV_PREFIX}{key.upper()}" for key in REQUIRED if not values.get(key)]
        return values, missing

    async def health_check(self) -> bool:
        _values, missing = self._values()
        return not missing

    async def handle_event(self, event, data):
        return {"status": "ignored"}

    async def execute_task(self, task: str, params: dict[str, Any], ctx=None) -> dict[str, Any]:
        if task != "discover":
            raise InventoryError(f"未知任务:{task}")
        values, missing = self._values()
        if missing:
            raise InventoryError("SSH 配置缺项:" + ", ".join(missing))
        targets = [item.strip() for item in str(values["targets"]).split(",") if item.strip()]
        if not targets:
            raise InventoryError("targets 至少要有一个 SSH 目标")
        timeout = int(values.get("timeout_s") or 10)
        scope = str(params.get("scope") or "inventory-ssh")
        inventories, errors = [], []
        for target in targets:
            try:
                inventories.append(await self._one(target, str(values["key_file"]), timeout, scope))
            except Exception as exc:  # noqa: BLE001 - 单台失败必须标过期,不能影响其他机器
                errors.append({"target": target, "scope": scope, "error": _brief(exc)})
        return {"inventories": inventories, "errors": errors}

    async def _one(self, raw_target: str, key_file: str, timeout: int, scope: str) -> dict[str, Any]:
        target, ssh_options = split_target(raw_target)
        sandbox = SshSandbox(
            target=target, key_file=key_file, ssh_options=ssh_options, remote_root="/tmp/gwei-inventory"
        )

        async def run(command: str, required: bool = True) -> tuple[int, str, str]:
            code, out, err = await sandbox._run(  # noqa: SLF001 - 复用沙箱既有 SSH 参数与超时
                [sandbox.ssh_command, *sandbox._opts(), sandbox.target, command],  # noqa: SLF001
                timeout_s=timeout,
            )
            if required and code != 0:
                raise InventoryError(f"只读命令失败({code}):{err.strip()[-240:]}")
            return code, out, err

        _code, identity, _err = await run(
            "cat /etc/ssh/ssh_host_ed25519_key.pub && hostname && cat /etc/os-release"
        )
        lines = identity.splitlines()
        public_key = lines[0].strip() if lines else ""
        if not public_key.startswith("ssh-"):
            raise InventoryError("读不到 SSH 主机公钥,不能只用 IP 认定服务器身份")
        hostname = lines[1].strip() if len(lines) > 1 else target
        external_id = sha256(public_key.encode("utf-8")).hexdigest()
        slug = f"server-{external_id[:12]}"
        pretty = next((line.split("=", 1)[1].strip('"') for line in lines if line.startswith("PRETTY_NAME=")), "")
        collected_at = _now()
        server = {
            "kind": "server",
            "key": external_id,
            "slug": slug,
            "name": hostname,
            "attributes": {
                "external_id": external_id,
                "fingerprint": public_key,
                "hostname": hostname,
                "addresses": [target],
                "os": pretty,
                "version": pretty,
                "health": "ok",
                "last_seen": collected_at,
                "automation_level": "L0",
            },
        }
        resources = [server]
        relations: list[dict[str, str]] = []

        _code, process_text, _err = await run("ps -o pid,comm,args")
        processes = []
        for line in process_text.splitlines():
            parts = line.strip().split(None, 2)
            if len(parts) < 3 or not parts[0].isdigit():
                continue
            pid, command, args = parts
            processes.append({"pid": int(pid), "command": command, "args": args})
            resources.append(
                {
                    "kind": "process",
                    "key": f"{external_id}:pid:{pid}",
                    "slug": f"{slug}-pid-{pid}",
                    "name": command,
                    "attributes": {"pid": int(pid), "command": command, "args": args, "health": "running"},
                }
            )

        _code, versions, _err = await run("python3 --version 2>&1; docker --version 2>&1; sshd -V 2>&1", required=False)
        version_lines = [line.strip() for line in versions.splitlines() if line.strip()]
        services: dict[str, dict[str, Any]] = {}
        for process in processes:
            command = process["command"]
            if not any(name in command for name in ("sshd", "python", "docker", "containerd")):
                continue
            service = services.setdefault(command, {"pids": [], "version": ""})
            service["pids"].append(process["pid"])
            if "python" in command:
                service["version"] = next((v for v in version_lines if v.startswith("Python")), "")
            elif "docker" in command or "containerd" in command:
                service["version"] = next((v for v in version_lines if v.startswith("Docker version")), "")
            else:
                service["version"] = next((v for v in version_lines if "OpenSSH" in v), "")
        for command, service in sorted(services.items()):
            service_slug = f"{slug}-service-{command}"
            resources.append(
                {
                    "kind": "service",
                    "key": f"{external_id}:service:{command}",
                    "slug": service_slug,
                    "name": command,
                    "attributes": {**service, "health": "running"},
                }
            )
            relations.append({"from": slug, "to": service_slug, "kind": "runs"})

        _code, container_text, container_err = await run(
            "docker ps --format '{{.ID}}|{{.Image}}|{{.Names}}|{{.Status}}'", required=False
        )
        containers_error = "" if _code == 0 else container_err.strip()[-240:]
        for line in container_text.splitlines():
            parts = line.split("|", 3)
            if len(parts) != 4:
                continue
            container_id, image, name, status = parts
            container_slug = f"{slug}-container-{container_id[:12]}"
            resources.append(
                {
                    "kind": "container",
                    "key": f"{external_id}:container:{container_id}",
                    "slug": container_slug,
                    "name": name,
                    "attributes": {"container_id": container_id, "image": image, "status": status, "version": image},
                }
            )
            relations.append({"from": slug, "to": container_slug, "kind": "runs"})

        _code, port_text, port_err = await run("netstat -tulpn", required=False)
        ports_error = "" if _code == 0 else port_err.strip()[-240:]
        for line in port_text.splitlines():
            parts = line.split()
            if len(parts) < 6 or parts[0] not in ("tcp", "tcp6", "udp", "udp6"):
                continue
            protocol, local = parts[0], parts[3]
            if ":" not in local:
                continue
            number = local.rsplit(":", 1)[1]
            if not number.isdigit():
                continue
            program = parts[-1]
            port_slug = f"{slug}-port-{protocol}-{number}"
            resources.append(
                {
                    "kind": "port",
                    "key": f"{external_id}:port:{protocol}:{number}",
                    "slug": port_slug,
                    "name": f"{protocol}/{number}",
                    "attributes": {"protocol": protocol, "port": int(number), "program": program},
                }
            )
            for service in services:
                if service in program:
                    relations.append({"from": f"{slug}-service-{service}", "to": port_slug, "kind": "listens"})
        return {
            "scope": scope,
            "target": raw_target,
            "collected_at": collected_at,
            "server_external_id": external_id,
            "resources": resources,
            "relations": relations,
            "diagnostics": {"containers_error": containers_error, "ports_error": ports_error},
        }


__all__ = ["InventoryDiscovery", "InventoryError"]
