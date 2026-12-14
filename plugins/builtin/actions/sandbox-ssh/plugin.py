# plugins/builtin/actions/sandbox-ssh/plugin.py
"""常开的 ssh 会话 —— 一个 `sandbox.provide` 的官方包。

代码由平台压成一份包 `scp` 上去,任务书与凭据单独落。地址与钥匙在手,就不用
每一场都重新孵一次。传输层在 `engine/harness/ssh.py`(核心的 `SshSession`),
这里只负责"这一场怎么跑"的五件事。

**这把钥匙不是生产凭据**:它开的是沙箱。沙箱里能做的事仍然只有一件——
调出口。改世界不靠它。
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from engine.harness import blobs
from engine.harness.sandbox import Entry, SandboxError, SandboxResult
from engine.harness.ssh import SshSession
from engine.plugin_manager.base import PluginBase

from .config import SandboxSshConfig, SandboxSshSettings

PLUGIN_NAME = "sandbox-ssh"


class SandboxSshPlugin(PluginBase):
    name = "ssh"
    binding = ""
    tenant = ""

    def __init__(self) -> None:
        self._pushed: dict[str, Any] = {}
        self._session: SshSession | None = None

    def configure(self, scope: str, values: dict[str, Any], missing: list[str]) -> None:
        if scope != SandboxSshConfig.SCOPE_NAME:
            return
        self._pushed = dict(values)
        self._session = None

    async def on_startup(self) -> None:
        self._session = None

    async def on_shutdown(self) -> None:
        return None

    async def health_check(self) -> bool:
        """配了目标才算能用。没配不是"坏了",是这个部署不用它。"""
        try:
            if not self._settings().target.strip():
                return False
            self.session()
        except SandboxError:
            return False
        return True

    async def handle_event(self, event: str, data: dict[str, Any]) -> dict[str, Any]:
        return {"status": "ignored", "event": event}

    async def execute_task(self, task: str, params: dict[str, Any]) -> dict[str, Any]:
        return {"status": "error", "message": f"Unknown task: {task}"}

    def _settings(self) -> SandboxSshSettings:
        if self._pushed:
            return SandboxSshSettings(**{k: v for k, v in self._pushed.items() if v != ""})
        return SandboxSshConfig().settings()

    def session(self) -> SshSession:
        if self._session is not None:
            return self._session
        settings = self._settings()
        self._session = SshSession(
            target=settings.target,
            key_file=settings.key_file,
            remote_root=settings.root,
            ssh_options=settings.options,
        )
        return self._session

    # -- 五个动作 ---------------------------------------------------

    async def prepare(self, *, workspace: Path, files: dict[str, bytes]) -> str:
        session = self.session()
        handle = Path(workspace).name
        home = session.home(handle)
        code, _out, err = await session.run(
            [session.ssh_command, *session.opts(), session.target, f"mkdir -p {_quote(home)}"]
        )
        if code != 0:
            raise SandboxError(f"连不上沙箱 {session.target}:{err.strip()[-300:]}")

        archive = blobs.pack(workspace)
        with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as tmp:
            tmp.write(archive)
            local = tmp.name
        try:
            code, _out, err = await session.run(
                [session.scp_command, *session.opts(), local, f"{session.target}:{home}/workspace.tar.gz"],
                timeout_s=600,
            )
            if code != 0:
                raise SandboxError(f"代码送不进沙箱:{err.strip()[-300:]}")
        finally:
            Path(local).unlink(missing_ok=True)

        code, _out, err = await session.run(
            [
                session.ssh_command, *session.opts(), session.target,
                f"cd {_quote(home)} && tar xzf workspace.tar.gz && rm -f workspace.tar.gz",
            ],
            timeout_s=600,
        )
        if code != 0:
            raise SandboxError(f"代码在沙箱里解不开:{err.strip()[-300:]}")

        if files:
            for name, data in files.items():
                target = f"{home}/{name}"
                code, _out, err = await session.run(
                    [session.ssh_command, *session.opts(), session.target,
                     f"mkdir -p $(dirname {_quote(target)})"]
                )
                if code != 0:
                    raise SandboxError(f"沙箱里建不出目录:{err.strip()[-300:]}")
                with tempfile.NamedTemporaryFile(delete=False) as tmp:
                    tmp.write(data)
                    local = tmp.name
                try:
                    code, _out, err = await session.run(
                        [session.scp_command, *session.opts(), local, f"{session.target}:{target}"],
                        timeout_s=120,
                    )
                finally:
                    Path(local).unlink(missing_ok=True)
                if code != 0:
                    raise SandboxError(f"{name} 写不进沙箱:{err.strip()[-300:]}")
        return handle

    async def handshake(self, handle: str) -> bool:
        session = self.session()
        code, _out, _err = await session.run(
            [session.ssh_command, *session.opts(), session.target, "true"], timeout_s=30
        )
        return code == 0

    async def invoke(
        self, handle: str, *, command: str, env: dict[str, str], timeout_s: int
    ) -> SandboxResult:
        session = self.session()
        home = session.home(str(handle))
        exports = " ".join(f"{k}={_quote(v)}" for k, v in sorted(env.items()))
        remote = (
            f"cd {_quote(home)} && env {exports} {command}"
            if exports
            else f"cd {_quote(home)} && {command}"
        )
        code, out, err = await session.run(
            [session.ssh_command, *session.opts(), session.target, remote], timeout_s=timeout_s
        )
        return SandboxResult(
            report={},
            exit_code=code,
            output=out,
            error=err,
            timed_out=code == -1 and "超时" in err,
            entry=Entry(provider=self.name, id=str(handle), url=f"ssh://{session.target}", home=home),
        )

    async def fetch(self, handle: str, paths: list[str]) -> dict[str, bytes]:
        session = self.session()
        home = session.home(str(handle))
        out: dict[str, bytes] = {}
        for path in paths:
            with tempfile.NamedTemporaryFile(delete=False) as tmp:
                local = tmp.name
            try:
                code, _out, _err = await session.run(
                    [session.scp_command, *session.opts(), f"{session.target}:{home}/{path}", local],
                    timeout_s=120,
                )
                if code == 0:
                    out[path] = Path(local).read_bytes()
            finally:
                Path(local).unlink(missing_ok=True)
        return out

    async def entries(self, handle: str) -> Entry:
        session = self.session()
        return Entry(
            provider=self.name,
            id=str(handle),
            url=f"ssh://{session.target}",
            home=session.home(str(handle)),
        )


def _quote(value: str) -> str:
    import shlex

    return shlex.quote(value)


__all__ = ["PLUGIN_NAME", "SandboxSshPlugin"]
