# engine/harness/ssh.py
"""一条 ssh 会话的底层:`ssh` / `scp` 怎么连、怎么跑一条命令、怎么超时。

不是沙箱提供者:它只说"怎么跟一台机器说话",不说"这一场事故在哪跑"。
`local` 之外的提供者(sandbox-ssh)、服务器只读发现(inventory-discovery)都
拿它当传输层,自己决定怎么搬字节、去哪搬。

两个包都依赖它,所以它属于核心:一份实现,不各写一遍 ssh 参数与超时。
"""

from __future__ import annotations

import asyncio
import shlex


class SshSession:
    """一条连到 `target`(user@host 或 ~/.ssh/config 里的别名)的会话。"""

    def __init__(
        self,
        *,
        target: str,
        key_file: str = "",
        remote_root: str = "/tmp/gwei",
        ssh_options: str = "",
        scp_command: str = "scp",
        ssh_command: str = "ssh",
    ) -> None:
        from .sandbox import SandboxError

        if not target.strip():
            raise SandboxError("ssh 沙箱缺目标:写成 user@host 或者 ~/.ssh/config 里的别名")
        self.target = target.strip()
        self.key_file = key_file
        self.remote_root = remote_root.rstrip("/") or "/tmp/gwei"
        self.ssh_options = ssh_options
        self.scp_command = scp_command
        self.ssh_command = ssh_command

    def opts(self) -> list[str]:
        opts = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new"]
        if self.key_file:
            opts += ["-i", self.key_file]
        if self.ssh_options:
            opts += shlex.split(self.ssh_options)
        return opts

    def home(self, handle: str) -> str:
        return f"{self.remote_root}/{handle}"

    async def run(self, args: list[str], timeout_s: int = 120) -> tuple[int, str, str]:
        """跑一条命令,返回 (退出码, stdout, stderr)。超时返回 -1 与一句人话。"""
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            return -1, "", f"{args[0]} 超时({timeout_s}s)"
        return (
            int(proc.returncode or 0),
            (out or b"").decode("utf-8", "replace"),
            (err or b"").decode("utf-8", "replace"),
        )


__all__ = ["SshSession"]
