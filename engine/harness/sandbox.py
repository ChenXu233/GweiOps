# engine/harness/sandbox.py
"""沙箱 —— agent 在哪台机器上跑,平台只认这一个接口。

一次 harness 运行只有五件事,别的什么都不需要:

1. **把这一场的目录树送进去**:代码、任务书(`task.md`)、凭据(`.harness-env`)。
2. **认一下它还在不在**:云原生开发环境要先孵化、拿到地址才谈得上跑命令;
   本地命令拉起进程那一刻就已经在跑了。
3. **跑一条命令**:退出码、超时、输出。日志只是给人的,结论从报告来。
4. **把改动拿出来**:平台自己对着基线算,不听沙箱自报。
5. **说清它是怎么跑起来的**:一个能点开的地址、一个能查的编号。人在回评里
   看到的是"它在哪干的活",而不是"它说它干完了"。

**边界是提供者决定的,不是平台决定的。** 平台不知道 `docker run` 和 CNB 流水线
的区别,也不该知道:换一个地方跑,就是换一个提供者,`run_harness` 与出口一行不改。

核心只留 `local`(一条命令,进程与工作区都在平台这台机器上,最弱但是零依赖)。
别的提供者是**插件**:一个 `sandbox.provide` 的包在清单里声明自己叫什么
(`sandbox.name`),`SANDBOX=<name>` 按名字解析到它。CNB 托管执行面是官方包
[`sandbox-cnb`](../../plugins/builtin/actions/sandbox-cnb/plugin.yaml),常开的
ssh 会话是 [`sandbox-ssh`](../../plugins/builtin/actions/sandbox-ssh/plugin.yaml)。

接口带五个动作 `prepare / handshake / invoke / fetch / entries`。两个进程之间
只走一条 `ExecuteTask` 的 wire(`metadata["sandbox"]` 说明是哪一件),与来源
适配器同一条路子:`proto/plugin.proto` 一个字节没改。核心这一侧的调用面是
`prepare_of` / `handshake_of` / `invoke_of` / `fetch_of` / `entries_of`。
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
import os
import signal
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from . import blobs
from .adapter import REPORT_NAME, build_env
from .workspace import WorkspaceError

logger = logging.getLogger(__name__)

TASK_NAME = "task.md"


@dataclass(frozen=True)
class Entry:
    """一个沙箱提供者交回的一份东西。谁交的、能不能点开,由提供者自己说。"""

    provider: str  # local | cnb | ssh ...
    id: str = ""  # 会话编号 / 构建号 / 进程号,有什么给什么
    url: str = ""  # 人能点开看的地方(构建页、容器名)
    home: str = ""  # 这一场在沙箱里的目录
    expired: bool = False
    expires_at: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """落到事故报告里的形状。空字段不写,免得界面上出现一排空表头。"""
        data: dict[str, Any] = {"provider": self.provider}
        for name in ("id", "url", "home"):
            value = getattr(self, name)
            if value:
                data[name] = value
        if self.expired:
            data["expired"] = True
        if self.expires_at:
            data["expires_at"] = self.expires_at
        if self.extra:
            data["extra"] = dict(self.extra)
        return data


@dataclass(frozen=True)
class SandboxResult:
    """一场跑完的回音。`report` 是沙箱按约定交的那份,`output` 是它说过的话。"""

    report: dict[str, Any]
    exit_code: int | None = None
    output: str = ""
    error: str = ""
    timed_out: bool = False
    entry: Entry | None = None


@runtime_checkable
class Sandbox(Protocol):
    """一个执行环境的提供者。名字是一份部署里唯一的标识,也是配置里写的那个词。"""

    name: str

    async def prepare(self, *, workspace: Path, files: dict[str, bytes]) -> Any:
        """把这一场要的文件放进沙箱,返回一个句柄(下一次调用要用)。

        平台给的是字节 + 沙箱里的相对路径。怎么落进去(本地写盘 / 隔空会话写 /
        打包成一次构建的输入)是提供者的事,平台不猜。
        """
        ...

    async def handshake(self, handle: Any) -> bool:
        """这一刻它还是不是活的。返回 False 说明这一场要么还在孵、要么已经收了。"""
        ...

    async def invoke(
        self, handle: Any, *, command: str, env: dict[str, str], timeout_s: int
    ) -> SandboxResult:
        """在沙箱里跑一条命令,等它结束。"""
        ...

    async def fetch(self, handle: Any, paths: list[str]) -> dict[str, bytes]:
        """按路径把文件取回来。取不到的路径不放键 —— 空着就是空着,不编。"""
        ...

    async def entries(self, handle: Any) -> Entry:
        """这一场跑在哪:一个编号、一个地址。"""
        ...


class SandboxError(WorkspaceError):
    """沙箱没起来、跑不了、或者临时用不了。都带一句人能读的原因。"""


def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    """杀掉整棵进程树:POSIX 上按进程组,其它平台至少杀掉直接子进程。"""
    if os.name == "posix":
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except ProcessLookupError:
        pass


async def _run_quiet(*args: str) -> bytes:
    """跑一条只读命令,失败与噪声都不要。"""
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    out, _ = await proc.communicate()
    return out or b""


async def _stop_stray_containers(incident_id: str) -> None:
    """超时收尾:停掉带着这一场事故号、还活着的 harness 容器。

    容器归 dockerd 管,不在引擎的进程组里,杀 sh 与 docker CLI 都停不掉它。
    只认平台自己写进环境的 `GWEI_INCIDENT_ID`;没有 docker、没有这个变量、
    查询失败都安静过去 —— 收尾是补刀,不是主路径。
    """
    if not incident_id:
        return
    needle = f"GWEI_INCIDENT_ID={incident_id}".encode()
    try:
        running = await _run_quiet("docker", "ps", "-q")
    except OSError:
        return
    for cid in running.decode().split():
        try:
            env = await _run_quiet("docker", "inspect", "--format", "{{json .Config.Env}}", cid)
        except OSError:
            return
        if needle not in env:
            continue
        try:
            await _run_quiet("docker", "stop", "-t", "5", cid)
        except OSError:
            return


# ---------------------------------------------------------------------------
# local —— 一条命令,就在这台机器上
# ---------------------------------------------------------------------------


class LocalSandbox:
    """一条命令,进程与工作区都在平台这台机器上。

    这是最弱的一种:它只负责"跑起来",隔离靠命令自己(`docker run` / `ssh box`)。
    当初那版 `HARNESS_COMMAND` 就是它,换成提供者之后行为一字未变 ——
    已经配好的部署不会因为多了一层接口而换个跑法。
    """

    name = "local"

    async def prepare(self, *, workspace: Path, files: dict[str, bytes]) -> Path:
        workspace.mkdir(parents=True, exist_ok=True)
        # 工作区两边都要写:引擎写 task.md,沙箱写 report.json。两边的 uid 不一样
        # (引擎 gwei / 镜像里的 node),又改不动对方镜像,所以只放开这一层。
        try:
            os.chmod(workspace, 0o777)
        except OSError:  # 卷可能挂在只读的地方;那种情况报错留给下面那次写
            pass
        for name, data in files.items():
            target = workspace / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return workspace

    async def handshake(self, handle: Path) -> bool:
        return Path(handle).is_dir()

    async def invoke(
        self, handle: Path, *, command: str, env: dict[str, str], timeout_s: int
    ) -> SandboxResult:
        root = Path(handle)
        resolved = command.replace("{workspace}", str(root))
        # 独立进程组:超时要杀的是整棵树,不只是 /bin/sh 这一层。命令常写成
        # `docker run ...`,只杀 sh 的话 docker CLI 死了、容器还在跑。
        popen_extra = {"start_new_session": True} if os.name == "posix" else {}
        proc = await asyncio.create_subprocess_shell(
            resolved,
            cwd=str(root),
            env={**os.environ, **env},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **popen_extra,
        )
        timed_out = False
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        except asyncio.TimeoutError:
            timed_out = True
            _kill_tree(proc)
            out, err = await proc.communicate()
            # 容器由 dockerd 管,不在这个进程组里;按平台自己写进环境的
            # GWEI_INCIDENT_ID 把它找出来停掉,别留一个没人收的 agent 在跑。
            await _stop_stray_containers(env.get("GWEI_INCIDENT_ID", ""))

        report_path = root / REPORT_NAME
        report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
        return SandboxResult(
            report=report if isinstance(report, dict) else {},
            exit_code=proc.returncode,
            output=(out or b"").decode("utf-8", "replace"),
            error=(err or b"").decode("utf-8", "replace"),
            timed_out=timed_out,
            entry=Entry(provider=self.name, id=str(proc.pid), home=str(root)),
        )

    async def fetch(self, handle: Path, paths: list[str]) -> dict[str, bytes]:
        out: dict[str, bytes] = {}
        for path in paths:
            target = Path(handle) / path
            if target.is_file():
                out[path] = target.read_bytes()
        return out

    async def entries(self, handle: Path) -> Entry:
        return Entry(provider=self.name, id=str(handle), home=str(handle))


# ---------------------------------------------------------------------------
# 进程外:同一份方法的 wire 形状
# ---------------------------------------------------------------------------
#
# 五个动作都经既有的 `ExecuteTask` 走,不新增 rpc。`metadata["sandbox"]` 说明这是
# 五件事里的哪一件,与来源七方法(`metadata["source"]`)同一个口径。
#
#   方法       参数                                                  返回
#   prepare    {"workspace_name": str, "files": {name: b64}}          {"handle": {...}}
#   handshake  {"handle": {...}}                                      {"ok": bool}
#   invoke     {"handle", "command", "env", "timeout_s"}              {"report", "exit_code", ...}
#   fetch      {"handle", "paths": [...]}                             {"files": {path: b64}}
#   entries    {"handle": {...}}                                      {"provider", "id", "url", ...}
#
# 三处形状上的决定:
#
# - **文件与产物过 wire 是 base64 的原始字节**。代码、任务书、改动包都是字节,
#   JSON 化一次再解析回来已经不是同一串(与来源协议同一条理由)。
# - **handle 是不透明的东西**。核心原样存、原样带回来,不解释它;远端可以把它当
#   自增 id、话柄或令牌用。它随 wire 是 JSON。
# - **`provider` 由声明给,不由远端自报**。列表里说它是谁,与清单声明的那一个一致。
SANDBOX_METHODS = ("prepare", "handshake", "invoke", "fetch", "entries")

# 缺一格时那句话要能被人读懂。与 `LookupError` 一起给出。
MISSING_PHRASE: dict[str, str] = {
    "prepare": "接不了这一场",
    "handshake": "认不出它还在不在",
    "invoke": "跑不了命令",
    "fetch": "取不回产物",
    "entries": "说不出它跑在哪",
}


def name_of(provider: Any) -> str:
    """这个提供者叫什么。清单声明优先,实例属性兜底。

    进程外代理身上**没有** `name` 属性(它只抄了清单的 binding/tenant),
    直接读 `provider.name` 会在远端那一条上炸。与 `source.py` 的
    `produces_of` 同一个口径:声明读注册表,读不到再看实例属性,不编。
    """
    try:
        from engine.plugin_manager import registry

        decl = registry.sandbox_decl(provider)
        if decl is not None:
            return decl.name
    except Exception:  # noqa: BLE001 - 注册表没起来:按实例属性兜底,不编造
        pass
    return str(getattr(provider, "name", "") or "")


def wire_sandbox(provider: Any) -> Any | None:
    """这个实例的 wire 面;进程内提供者没有,返回 None。

    方法名与进程内的 `prepare` / `invoke` **刻意不同**——进程外的那几个是协程,
    同名会让 `if provider.handshake(handle)` 拿到一个恒真的协程,那一关就被
    静默跳过了。与来源协议同一条理由。
    """
    return getattr(provider, "sandbox_call", None)


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _encoded(data: bytes) -> str:
    return base64.b64encode(data or b"").decode("ascii")


def _decoded(text: str) -> bytes:
    return base64.b64decode(str(text or "").encode("ascii"))


async def _wire(provider: Any, method: str, params: dict) -> dict:
    outcome = await provider.sandbox_call(method, params)
    if not isinstance(outcome, dict):
        raise SandboxError(f"{type(provider).__name__} 的 {method} 回的不是对象")
    if outcome.get("unsupported"):
        raise SandboxError(str(outcome.get("reason") or f"{method}:远端没实现这一格"))
    return outcome


async def _local(provider: Any, name: str, *args: Any, **kwargs: Any) -> Any:
    fn = getattr(provider, name, None)
    if fn is None:
        phrase = MISSING_PHRASE.get(name, f"没有实现 {name}")
        raise SandboxError(f"{type(provider).__name__} {phrase}:这个沙箱缺这一格")
    return await _maybe_await(fn(*args, **kwargs))


def _entry_from(raw: Any, provider_name: str) -> Entry:
    if not isinstance(raw, dict):
        return Entry(provider=provider_name)
    return Entry(
        provider=str(raw.get("provider") or provider_name),
        id=str(raw.get("id") or ""),
        url=str(raw.get("url") or ""),
        home=str(raw.get("home") or ""),
        expired=bool(raw.get("expired")),
        expires_at=str(raw.get("expires_at") or ""),
        extra=dict(raw.get("extra") or {}),
    )


def _result_from(raw: dict) -> SandboxResult:
    return SandboxResult(
        report=dict(raw.get("report") or {}),
        exit_code=raw.get("exit_code"),
        output=str(raw.get("output") or ""),
        error=str(raw.get("error") or ""),
        timed_out=bool(raw.get("timed_out")),
        entry=_entry_from(raw.get("entry"), str(raw.get("provider") or "")),
    )


async def prepare_of(provider: Any, *, workspace: Path, files: dict[str, bytes]) -> Any:
    """把这一场的目录树送进去。进程外走过去那条 wire,文件是 base64 的原始字节。"""
    if wire_sandbox(provider) is not None:
        outcome = await _wire(
            provider,
            "prepare",
            {
                "workspace_name": Path(workspace).name,
                "files": {name: _encoded(data) for name, data in files.items()},
            },
        )
        return outcome.get("handle")
    return await _local(provider, "prepare", workspace=workspace, files=files)


async def handshake_of(provider: Any, handle: Any) -> bool:
    if wire_sandbox(provider) is not None:
        return bool((await _wire(provider, "handshake", {"handle": handle})).get("ok"))
    return bool(await _local(provider, "handshake", handle))


async def invoke_of(
    provider: Any, handle: Any, *, command: str, env: dict[str, str], timeout_s: int
) -> SandboxResult:
    if wire_sandbox(provider) is not None:
        outcome = await _wire(
            provider,
            "invoke",
            {
                "handle": handle,
                "command": command,
                "env": {str(k): str(v) for k, v in env.items()},
                "timeout_s": int(timeout_s),
            },
        )
        return _result_from(outcome)
    result = await _local(
        provider, "invoke", handle, command=command, env=env, timeout_s=timeout_s
    )
    return result if isinstance(result, SandboxResult) else _result_from(dict(result or {}))


async def fetch_of(provider: Any, handle: Any, paths: list[str]) -> dict[str, bytes]:
    if wire_sandbox(provider) is not None:
        outcome = await _wire(provider, "fetch", {"handle": handle, "paths": list(paths)})
        files = outcome.get("files")
        if not isinstance(files, dict):
            return {}
        return {
            str(name): _decoded(data)
            for name, data in files.items()
            if isinstance(name, str)
        }
    return dict(await _local(provider, "fetch", handle, paths) or {})


async def entries_of(provider: Any, handle: Any) -> Entry:
    if wire_sandbox(provider) is not None:
        raw = await _wire(provider, "entries", {"handle": handle})
        return _entry_from(raw.get("entry", raw), str(getattr(provider, "name", "") or ""))
    entry = await _local(provider, "entries", handle)
    return entry if isinstance(entry, Entry) else _entry_from(entry, str(getattr(provider, "name", "") or ""))


# ---------------------------------------------------------------------------
# 提供者:按名字找装着的插件
# ---------------------------------------------------------------------------

LOCAL = "local"


def sandbox_catalog() -> list[dict[str, str]]:
    """已安装的沙箱:名字、显示名与配置提示。`local` 永远在名单里。

    读的是注册表里声明了 `sandbox.provide` 的实例。注册表没起来时只有 `local`,
    不是报错:一个还没加载插件的进程本来就只有本地这一种。
    """
    out = [{"name": LOCAL, "label": "本机", "config_hint": ""}]
    try:
        from engine.plugin_manager import registry

        for provider in registry.sandbox_providers():
            decl = registry.sandbox_decl(provider)
            if decl is None:
                continue
            out.append(
                {
                    "name": decl.name,
                    "label": decl.display_label,
                    "config_hint": decl.config_hint,
                }
            )
    except Exception:  # noqa: BLE001 - 注册表不可用不影响 local
        pass
    return sorted(out, key=lambda item: item["name"])


def build_from_settings() -> Sandbox:
    """按配置搭出这个部署用的提供者。认不出来的名字,当场说清而不是等到开工。

    `local` 是核心自己的;别的名字去注册表找声明了 `sandbox.provide` 的插件。
    找不到时把可选的名字列出来——报错要能指路,不能只说"不行"。
    """
    from engine.shared.config import config

    kind = (config.settings.sandbox or LOCAL).strip().lower()
    if kind == LOCAL:
        return LocalSandbox()

    try:
        from engine.plugin_manager import registry

        provider = registry.sandbox_provider(kind)
    except Exception as exc:  # noqa: BLE001 - 注册表不可用:如实说找不到,不回落
        raise SandboxError(f"沙箱 {kind!r} 找不到:插件注册表不可用({exc})") from exc
    if provider is None:
        names = ", ".join(item["name"] for item in sandbox_catalog())
        raise SandboxError(
            f"认不出这个沙箱:{kind!r};可选 {names}。"
            f"装上一个声明 sandbox.name: {kind} 的插件,或把 SANDBOX 改回 {LOCAL}"
        )
    return provider


__all__ = [
    "Entry",
    "LOCAL",
    "LocalSandbox",
    "MISSING_PHRASE",
    "REPORT_NAME",
    "SANDBOX_METHODS",
    "Sandbox",
    "SandboxError",
    "SandboxResult",
    "TASK_NAME",
    "blobs",
    "build_env",
    "build_from_settings",
    "entries_of",
    "fetch_of",
    "handshake_of",
    "invoke_of",
    "name_of",
    "prepare_of",
    "sandbox_catalog",
    "wire_sandbox",
]
