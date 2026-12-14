# tests/test_integration/test_sandbox_ssh_actions.py
"""`sandbox-ssh` 的五个动作各自跑一遍。

4.5.6 把 ssh 沙箱从核心搬成官方包时只验了"它在 catalog 里、`SANDBOX=ssh` 解析得到它"。
这里补的是行为:替身传输层把远端的根目录折成一份临时镜像,命令真的在那边跑,
文件与产物逐字节对得上,env 与工作目录也带对了。真 ssh 不在测试环境里。
"""

from __future__ import annotations

import asyncio
import importlib
import os
import shlex
from pathlib import Path

import pytest

from engine.harness import blobs
from engine.harness.adapter import REPORT_NAME
from engine.harness.sandbox import SandboxError

PLUGIN_MODULE = "plugins.builtin.actions.sandbox-ssh.plugin"
TARGET = "tester@sandbox.example"
REMOTE_ROOT = "/tmp/gwei"


class FakeSsh:
    """替身传输层:把远端路径折成 `mirror` 下的镜像目录,命令真跑、scp 真搬字节。"""

    def __init__(self, *, target, key_file, remote_root, ssh_options="", mirror: Path):
        self.target = target
        self.key_file = key_file
        self.remote_root = remote_root
        self.ssh_options = ssh_options
        self.ssh_command = "ssh"
        self.scp_command = "scp"
        self.mirror = mirror

    def opts(self):
        return []

    def home(self, handle):
        return f"{self.remote_root}/{handle}"

    def _local(self, remote_path: str) -> Path:
        prefix = self.remote_root.rstrip("/")
        assert remote_path.startswith(prefix), f"远端路径跑出了根:{remote_path}"
        return self.mirror / remote_path[len(prefix):].lstrip("/")

    async def run(self, args, timeout_s=120):
        if args[0] == self.scp_command:
            source, dest = args[-2], args[-1]
            if dest.startswith(f"{self.target}:"):
                target = self._local(dest[len(self.target) + 1:])
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(Path(source).read_bytes())
                return 0, "", ""
            remote = source[len(self.target) + 1:]
            local = self._local(remote)
            if not local.is_file():
                return 1, "", f"scp: {remote}: No such file or directory"
            Path(dest).write_bytes(local.read_bytes())
            return 0, "", ""

        assert args[0] == self.ssh_command, args
        remote_command = args[-1]
        if remote_command == "true":
            return 0, "", ""
        if remote_command.startswith("mkdir -p $(dirname "):
            path = shlex.split(remote_command[len("mkdir -p $(dirname "):-1])[0]
            self._local(os.path.dirname(path)).mkdir(parents=True, exist_ok=True)
            return 0, "", ""
        if remote_command.startswith("mkdir -p "):
            self._local(shlex.split(remote_command)[2]).mkdir(parents=True, exist_ok=True)
            return 0, "", ""
        if remote_command.startswith("cd "):
            home = shlex.split(remote_command)[1]
            body = remote_command.split(" && ", 1)[1]
            proc = await asyncio.create_subprocess_shell(
                body,
                cwd=str(self._local(home)),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=dict(os.environ),
            )
            out, err = await proc.communicate()
            return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")
        raise AssertionError(f"没预料到的 ssh 命令:{remote_command}")


def _configured_plugin(monkeypatch, tmp_path, *, session_cls=None):
    module = importlib.import_module(PLUGIN_MODULE)

    def factory(*, target, key_file, remote_root, ssh_options=""):
        cls = session_cls or FakeSsh
        return cls(
            target=target,
            key_file=key_file,
            remote_root=remote_root,
            ssh_options=ssh_options,
            mirror=tmp_path / "mirror",
        )

    monkeypatch.setattr(module, "SshSession", factory)
    plugin = module.SandboxSshPlugin()
    plugin.configure("sandbox-ssh", {"target": TARGET, "root": REMOTE_ROOT}, [])
    return plugin


def _workspace(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")
    (root / "pkg").mkdir()
    (root / "pkg" / "mod.py").write_text("y = 2\n", encoding="utf-8")
    return root


def test_prepare_sends_the_tree_and_the_extra_files_byte_for_byte(monkeypatch, tmp_path):
    plugin = _configured_plugin(monkeypatch, tmp_path)
    files = {"task.md": "看代码".encode("utf-8"), "cred.bin": b"\x00\x01\xff"}

    handle = asyncio.run(plugin.prepare(workspace=_workspace(tmp_path), files=files))

    assert handle == "ws"
    home = tmp_path / "mirror" / "ws"
    assert (home / "app.py").read_text(encoding="utf-8") == "x = 1\n"
    assert (home / "pkg" / "mod.py").read_text(encoding="utf-8") == "y = 2\n"
    assert (home / "task.md").read_bytes() == files["task.md"]
    assert (home / "cred.bin").read_bytes() == b"\x00\x01\xff"
    # 代码包送完就删,不留一份临时 tarball 在远端
    assert not (home / "workspace.tar.gz").exists()


def test_prepare_refuses_when_the_session_cannot_connect(monkeypatch, tmp_path):
    class Dead(FakeSsh):
        async def run(self, args, timeout_s=120):
            return 255, "", "ssh: connect to host sandbox.example port 22: Connection refused"

    plugin = _configured_plugin(monkeypatch, tmp_path, session_cls=Dead)

    with pytest.raises(SandboxError) as caught:
        asyncio.run(plugin.prepare(workspace=_workspace(tmp_path), files={}))
    assert "连不上沙箱" in str(caught.value)


def test_handshake_is_true_when_the_session_answers(monkeypatch, tmp_path):
    plugin = _configured_plugin(monkeypatch, tmp_path)
    assert asyncio.run(plugin.handshake("ws")) is True

    class Down(FakeSsh):
        async def run(self, args, timeout_s=120):
            return 255, "", "ssh: Could not resolve hostname"

    down = _configured_plugin(monkeypatch, tmp_path, session_cls=Down)
    assert asyncio.run(down.handshake("ws")) is False


def test_invoke_runs_in_the_remote_home_with_the_env_it_was_given(monkeypatch, tmp_path):
    plugin = _configured_plugin(monkeypatch, tmp_path)
    asyncio.run(plugin.prepare(workspace=_workspace(tmp_path), files={}))

    result = asyncio.run(
        plugin.invoke(
            "ws",
            command=(
                'python3 -c "import os;print(os.getcwd());'
                "print(os.environ.get('GWEI_X',''));print(os.environ.get('ODD',''))\""
            ),
            env={"GWEI_X": "hello world", "ODD": "a'b"},
            timeout_s=30,
        )
    )

    assert result.exit_code == 0, result.error
    lines = result.output.strip().splitlines()
    assert lines[0].endswith("/ws")
    assert lines[1] == "hello world"
    assert lines[2] == "a'b"
    assert result.entry.provider == "ssh"
    assert result.entry.id == "ws"
    assert result.entry.url == f"ssh://{TARGET}"
    assert result.entry.home == f"{REMOTE_ROOT}/ws"


def test_invoke_reports_a_nonzero_exit_rather_than_pretending(monkeypatch, tmp_path):
    plugin = _configured_plugin(monkeypatch, tmp_path)
    asyncio.run(plugin.prepare(workspace=_workspace(tmp_path), files={}))

    failed = asyncio.run(
        plugin.invoke("ws", command="python3 -c 'raise SystemExit(3)'", env={}, timeout_s=30)
    )
    assert failed.exit_code == 3
    assert failed.timed_out is False


def test_a_timed_out_command_is_marked_as_such(monkeypatch, tmp_path):
    class Slow(FakeSsh):
        async def run(self, args, timeout_s=120):
            if args[0] == self.ssh_command and args[-1].startswith("cd "):
                return -1, "", "ssh 超时(1s)"
            return await super().run(args, timeout_s)

    plugin = _configured_plugin(monkeypatch, tmp_path, session_cls=Slow)
    timed_out = asyncio.run(plugin.invoke("ws", command="sleep 999", env={}, timeout_s=1))
    assert timed_out.timed_out is True
    assert timed_out.exit_code == -1


def test_fetch_brings_back_the_report_and_the_changes_archive(monkeypatch, tmp_path):
    plugin = _configured_plugin(monkeypatch, tmp_path)
    asyncio.run(plugin.prepare(workspace=_workspace(tmp_path), files={}))
    report = b'{"summary": "ok", "steps": []}'
    archive = b"not-really-a-tarball"
    home = tmp_path / "mirror" / "ws"
    (home / REPORT_NAME).write_bytes(report)
    (home / blobs.CHANGES_ARCHIVE).write_bytes(archive)

    got = asyncio.run(plugin.fetch("ws", [REPORT_NAME, blobs.CHANGES_ARCHIVE, "missing.txt"]))

    assert got[REPORT_NAME] == report
    assert got[blobs.CHANGES_ARCHIVE] == archive
    assert "missing.txt" not in got, "取不到就不放这个键,不编一个空文件"


def test_entries_says_where_it_ran(monkeypatch, tmp_path):
    plugin = _configured_plugin(monkeypatch, tmp_path)
    entry = asyncio.run(plugin.entries("ws"))
    assert entry.provider == "ssh"
    assert entry.id == "ws"
    assert entry.url == f"ssh://{TARGET}"
    assert entry.home == f"{REMOTE_ROOT}/ws"
