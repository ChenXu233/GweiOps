# plugins/builtin/actions/sandbox-cnb/cnb.py
"""CNB 托管执行面 —— 代码送进去,命令在它的容器里跑,产物取回来。

不用一种"隔着网络跑命令"的通道,原因很实在:

- **云开发环境没有免登通道**。`get-workspace-detail` 交回来的是一串 `ssh user@host`,
  没有凭据就一步也走不了;要让平台拿着一把钥匙连进去,那是另一个运维问题,
  而且每一场都要孵一次环境。这条路留着,但不在默认配置里。
- **`api_trigger` 构建没有这些问题**:令牌就是凭据,配置随请求走(不用往仓库里
  写 `.cnb.yml`),退出码、日志、编号都从 API 拿得到,而且它天然会把仓库的代码
  检出到 `/workspace`。

代价有一处,必须说清:**容器的文件系统是它的,不是平台的,而且跑完就没了。**
所以这一场的字节要来回一趟:

- 进去:平台把这一场的目录树压成一份包,`base64` 挂在环境变量里交进去;
- 出来:平台取回**改动过的文件**,在本地对着基线算出"改了哪些、多少行"。

"改了什么由平台数"这件事不能含糊:让沙箱自己数,平台就只能信一句话。所以
改动包是这条通道的必要组成部分,不是优化。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import shlex
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote, urlencode, urlsplit, urlunsplit
from pathlib import Path
from typing import Any

import httpx

from engine.harness import blobs
from engine.harness.adapter import REPORT_NAME
from engine.harness.sandbox import Entry, SandboxError, SandboxResult

logger = logging.getLogger(__name__)

# 一次构建里,平台的产物落在哪。容器是干净的,这个目录只属于这一场。
INBOX = ".gwei"
# 挂在环境变量里交进去的上限。超过它就不是"省事",是给构建环境塞了一个大对象。
MAX_INLINE_BYTES = 96 * 1024 * 1024
# 代码进来、改动出去,两份包的名字。
CODE_ARCHIVE = "code.tar.gz"
CHANGES_ARCHIVE = "changes.tar.gz"

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# 日志行前面是 CNB 自己加的 "[+12ms  00:00:04] ";剥掉它,剩下的才是命令说的话。
_LOG_PREFIX = re.compile(r"^\[\s*[^\]]*\]\s?")

PENDING = "pending"


@dataclass
class CnbHandles:
    """这一场在 CNB 上的位置。构建号是唯一的把手,其余都是它的附属。"""

    sn: str
    artifact_id: str = ""
    cache_hit: bool = False
    created_at: float = 0
    retention_s: int = 0
    pipeline_id: str = ""
    branch: str = ""
    repo: str = ""


def script(
    *,
    command: str,
    home: str,
    files: dict[str, str],
    env_names: list[str],
    upload: bool = False,
) -> str:
    """下载或解开输入,执行命令,再按需上传报告与真实改动包。"""
    lines = [
        "set -u",
        f"GWEI_HOME={shlex.quote(home)}",
        'mkdir -p "$GWEI_HOME"',
        'export GWEI_HOME',
        'export GWEI_WORKSPACE="$GWEI_HOME/workspace"',
        'mkdir -p "$GWEI_WORKSPACE"',
        'if [ -d /workspace ] && [ -n "$(ls -A /workspace 2>/dev/null)" ]; then '
        '(cd /workspace && tar -cf - . 2>/dev/null) | (cd "$GWEI_WORKSPACE" && tar -xf - '
        '--skip-old-files 2>/dev/null) || true; fi',
        'mkdir -p "$GWEI_HOME/.gwei"',
        'case "$STAGE0" in',
        '  http://*|https://*) curl -fsSL "$STAGE0" -o "$GWEI_HOME/.stage0.json" ;;',
        '  *) printf "%s" "$STAGE0" | base64 -d > "$GWEI_HOME/.stage0.json" ;;',
        'esac',
        "python3 - <<'GWEI_STAGE0'",
        "import base64, json, pathlib, sys",
        'root = pathlib.Path(sys.argv[1])',
        'data = json.load(open(root / ".stage0.json", encoding="utf-8"))',
        "for name, value in data.items():",
        "    target = root / name",
        "    target.parent.mkdir(parents=True, exist_ok=True)",
        "    target.write_bytes(base64.b64decode(value))",
        'print("staged", len(data))',
        "GWEI_STAGE0",
        'rm -f "$GWEI_HOME/.stage0.json"',
        'if [ -n "${GWEI_CODE_GET_URL:-}" ]; then '
        'curl -fsSL "$GWEI_CODE_GET_URL" -o "$GWEI_HOME/code.tar.gz"; fi',
        'chmod 600 "$GWEI_HOME/.harness-env" 2>/dev/null || true',
    ]
    if upload:
        lines.append('cp "$GWEI_HOME/code.tar.gz" "$GWEI_HOME/.gwei/baseline.tar.gz"')
    lines += [
        'if [ -f "$GWEI_HOME/code.tar.gz" ]; then '
        'tar -xzf "$GWEI_HOME/code.tar.gz" -C "$GWEI_WORKSPACE" '
        '&& rm -f "$GWEI_HOME/code.tar.gz"; fi',
    ]
    if env_names:
        names = " ".join(shlex.quote(name) for name in env_names)
        lines.append(
            f'for name in {names}; do printf "%s=%s\\n" "$name" "${{!name:-}}" '
            '>> "$GWEI_HOME/.harness-env"; done'
        )
    lines.append('cd "$GWEI_WORKSPACE"')
    if not command and not upload:
        return chr(10).join(lines)
    lines.append("status=0")
    if command:
        lines += [command, "status=$?"]
    if upload:
        lines += [
            'if [ -f report.json ]; then cp report.json "$GWEI_HOME/.gwei/report.json"; fi',
            "python3 - <<'GWEI_CHANGES'",
            "import hashlib, os, pathlib, tarfile",
            "home = pathlib.Path(os.environ['GWEI_HOME'])",
            "root = pathlib.Path(os.environ['GWEI_WORKSPACE'])",
            "ignored = {'task.md', 'report.json', '.harness-env'}",
            "baseline = {}",
            "with tarfile.open(home / '.gwei/baseline.tar.gz', 'r:gz') as tar:",
            "    for member in tar.getmembers():",
            "        if not member.isfile():",
            "            continue",
            "        stream = tar.extractfile(member)",
            "        baseline[member.name] = hashlib.sha256(stream.read() if stream else b'').hexdigest()",
            "seen = set()",
            "with tarfile.open(home / '.gwei/changes.tar.gz', 'w:gz') as out:",
            "    for path in sorted(root.rglob('*')):",
            "        if not path.is_file():",
            "            continue",
            "        name = path.relative_to(root).as_posix()",
            "        if name in ignored or '.git' in pathlib.PurePosixPath(name).parts:",
            "            continue",
            "        seen.add(name)",
            "        digest = hashlib.sha256(path.read_bytes()).hexdigest()",
            "        if baseline.get(name) != digest:",
            "            out.add(path, arcname=name, recursive=False)",
            "    for name in sorted(set(baseline) - seen):",
            "        info = tarfile.TarInfo(name)",
            "        info.size = 0",
            "        out.addfile(info)",
            "GWEI_CHANGES",
            'if [ -f "$GWEI_HOME/.gwei/report.json" ] && [ -n "${GWEI_REPORT_PUT_URL:-}" ]; then '
            'curl -fsS -X PUT --data-binary "@$GWEI_HOME/.gwei/report.json" "$GWEI_REPORT_PUT_URL"; fi',
            'if [ -f "$GWEI_HOME/.gwei/changes.tar.gz" ] && [ -n "${GWEI_CHANGES_PUT_URL:-}" ]; then '
            'curl -fsS -X PUT --data-binary "@$GWEI_HOME/.gwei/changes.tar.gz" "$GWEI_CHANGES_PUT_URL"; fi',
        ]
    lines.append('exit "$status"')
    return chr(10).join(lines)


def build_config(
    *,
    env_name: str,
    run_script: str,
    image: str,
    event: str,
    extra_env_names: list[str] | None = None,
) -> str:
    """随请求提交的流水线配置;签名 URL 也按环境变量名引用。"""
    extra = "".join(
        f"        {name}: ${name}" + chr(10) for name in (extra_env_names or [])
    )
    return (
        "master:" + chr(10)
        + f"  {event}:" + chr(10)
        + "    - docker:" + chr(10)
        + f"        image: {image}" + chr(10)
        + "      env:" + chr(10)
        + f"        STAGE0: ${env_name}" + chr(10)
        + extra
        + "      stages:" + chr(10)
        + "        - name: gwei harness" + chr(10)
        + "          script: |" + chr(10)
        + chr(10).join(f"            {line}" for line in run_script.splitlines())
        + chr(10)
    )


def _adapter_token() -> str:
    """没有单独的沙箱令牌时,回落到同一台 CNB 的那把 `CNB_TOKEN`。

    这里曾经 `from plugins.builtin.adapters.cnb.config import CNBConfig` 去取它。
    方向是反的,后果不是美观问题:**核心要靠一个可以被停掉的插件才能起来**,而那个
    插件装不上时这条回落会静默变成"没有令牌",人得从头查为什么 CNB 沙箱不认账。

    改成问配置表:插件加载过,它的 scope 就在表里,取值路径(库里存的值 → Settings
    → 环境变量 → .env)一处不改;插件没加载过,这里就说没有,不假装有。
    """
    from engine.shared.config import config

    scope = "adapter-cnb"
    try:
        values = config.get_scope_config(scope, config.settings.default_tenant_slug)
        token = str(values.get("token") or "").strip()
        if token:
            return token
    except KeyError:  # 声明没登记:插件被停用或没装
        pass
    # 最后一步直接读那个环境变量。它与 scope 的 prefix + 字段名是同一个键,所以
    # 两条路读的是同一件事;区别只在于这一条**不要求插件先装上**。CNB 沙箱一旦
    # 因为"适配器被停用"而没有令牌,人要去翻的是一份填得好好的 .env。
    return str(os.environ.get("CNB_TOKEN") or "").strip()


class CnbSandbox:
    """CNB 的托管执行面。一场 = 一次 `api_trigger` 构建。"""

    name = "cnb"

    def __init__(
        self,
        *,
        token: str,
        repo: str = "",
        branch: str = "",
        image: str = "cnbcool/default-npc:latest",
        event: str = "api_trigger_harness",
        base_url: str = "https://api.cnb.cool",
        poll_s: float = 5.0,
        home: str = "/tmp/gwei-harness",
        command: str = "",
        env_names: list[str] | None = None,
        handoff: Any = None,
        object_storage: CnbObjectStorage | None = None,
        cache_enabled: bool = False,
        cache_ttl_s: int = 3600,
        artifact_retention_s: int = 604800,
    ) -> None:
        if not token.strip():
            raise SandboxError("cnb 沙箱缺令牌:填 CNB_TOKEN(需要 repo-cnb-trigger:rw)")
        self.token = token.strip()
        self.repo = repo.strip()
        self.branch = branch.strip()
        self.image = image
        self.event = event
        self.base_url = base_url.rstrip("/")
        self.poll_s = poll_s
        self.home = home.rstrip("/") or "/tmp/gwei-harness"
        # 空 = 只把代码与任务书交进去,谁来做由镜像自己决定(CNB 的 NPC 角色)。
        self.command = command.strip()
        self.env_names = list(env_names or [])
        self.handoff = handoff
        self.object_storage = object_storage
        self.cache_enabled = cache_enabled
        self.cache_ttl_s = cache_ttl_s
        if cache_ttl_s < 0:
            raise SandboxError("sandbox_cache_ttl_s 不能为负数")
        if artifact_retention_s < 0:
            raise SandboxError("sandbox_artifact_retention_s 不能为负数")
        self.artifact_retention_s = artifact_retention_s

    # -- 构造 ---------------------------------------------------------

    @classmethod
    def from_settings(cls) -> "CnbSandbox":
        from engine.shared.config import config

        settings = config.settings
        token = (settings.sandbox_cnb_token or "").strip()
        if not token:
            token = _adapter_token()
        storage_values = {
            "endpoint": settings.sandbox_object_storage_endpoint,
            "bucket": settings.sandbox_object_storage_bucket,
            "access_key": settings.sandbox_object_storage_access_key,
            "secret_key": settings.sandbox_object_storage_secret_key,
        }
        storage = None
        if any(str(value).strip() for value in storage_values.values()):
            missing = [name for name, value in storage_values.items() if not str(value).strip()]
            if missing:
                raise SandboxError(
                    "对象存储配置不完整,缺 "
                    + ", ".join(f"GWEI_SANDBOX_OBJECT_STORAGE_{name.upper()}" for name in missing)
                )
            storage = CnbObjectStorage(
                **storage_values,
                region=settings.sandbox_object_storage_region,
                expires_s=settings.sandbox_object_storage_url_expiry_s,
            )
        return cls(
            token=token,
            repo=settings.sandbox_cnb_repo,
            branch=settings.sandbox_cnb_branch,
            image=settings.sandbox_cnb_image,
            event=settings.sandbox_cnb_event,
            base_url=settings.sandbox_cnb_base_url,
            poll_s=settings.sandbox_cnb_poll_s,
            object_storage=storage,
            cache_enabled=settings.sandbox_cache_enabled,
            cache_ttl_s=settings.sandbox_cache_ttl_s,
            artifact_retention_s=settings.sandbox_artifact_retention_s,
        )

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}

    # -- 接口 ---------------------------------------------------------

    async def _code_url(self, archive: bytes, artifact_id: str) -> tuple[str, bool]:
        """内容相同才可复用;元数据过期或不可读都重新上传当前包。"""
        if self.object_storage is None:
            if self.cache_enabled:
                raise SandboxError("远程代码缓存需要 object_storage,不能用进程内内存代替")
            raise SandboxError("对象存储未配置")
        if not self.cache_enabled:
            return await self.object_storage.put(f"{artifact_id}/code.tar.gz", archive), False
        digest = hashlib.sha256(archive).hexdigest()
        key = f"cache/{digest}/code.tar.gz"
        meta_key = f"cache/{digest}/meta.json"
        now = time.time()
        cached = await self.object_storage.get(meta_key)
        if cached:
            try:
                meta = json.loads(cached.decode("utf-8"))
                created = float(meta["created_at"])
                if (
                    meta.get("sha256") == digest
                    and 0 <= now - created <= self.cache_ttl_s
                ):
                    return self.object_storage.download_url(key), True
            except (ValueError, KeyError, TypeError, UnicodeDecodeError):
                pass
        await self.object_storage.put(key, archive)
        await self.object_storage.put(
            meta_key,
            json.dumps({"sha256": digest, "created_at": now}).encode("utf-8"),
        )
        return self.object_storage.download_url(key), False


    async def prepare(self, *, workspace: Path, files: dict[str, bytes]) -> CnbHandles:
        """把这一场送上去:一份构建配置 + 一份代码包 + 几份要落进去的文件。

        `handoff` 给了就交给它,由它决定这些字节怎么到那边去(第三方存储、平台
        自己的对象桶);没给就挂在环境变量里 —— `api_trigger` 的 `env` 支持任意
        长度的值,小仓库走这一条最省事。
        """

        if not self.repo:
            raise SandboxError("cnb 沙箱缺仓库:填 GWEI_SANDBOX_CNB_REPO(形如 org/repo)")

        if self.cache_enabled and self.object_storage is None:
            raise SandboxError("远程代码缓存需要 object_storage,请先配置对象存储")
        artifact_id = uuid.uuid4().hex
        archive = blobs.pack(workspace)
        stage: dict[str, str] = {}
        for name, data in files.items():
            stage[name] = base64.b64encode(data).decode("ascii")
        if self.object_storage is None:
            stage[f"{INBOX}/{CODE_ARCHIVE}"] = base64.b64encode(archive).decode("ascii")

        if (
            self.object_storage is None
            and self.handoff is None
            and len(json.dumps(stage)) > MAX_INLINE_BYTES
        ):
            raise SandboxError(
                "这一场的代码太大,挂在环境变量里交不进去;"
                "配上 object_storage(第三方存储)走整包上传这条路"
            )

        env: dict[str, str] = {}
        cache_hit = False
        if self.object_storage is not None:
            code_url, cache_hit = await self._code_url(archive, artifact_id)
            env["GWEI_CODE_GET_URL"] = code_url
            env["STAGE0"] = await self.object_storage.put(
                f"{artifact_id}/stage0.json", json.dumps(stage).encode("utf-8")
            )
            env["GWEI_REPORT_PUT_URL"] = self.object_storage.upload_url(
                f"{artifact_id}/{INBOX}/{REPORT_NAME}"
            )
            env["GWEI_CHANGES_PUT_URL"] = self.object_storage.upload_url(
                f"{artifact_id}/{INBOX}/{CHANGES_ARCHIVE}"
            )
        elif self.handoff is None:
            env["STAGE0"] = base64.b64encode(json.dumps(stage).encode("utf-8")).decode("ascii")
        else:
            env["STAGE0"] = await self.handoff.handoff(stage)

        run_script = script(
            command=self.command,
            home=self.home,
            files={name: "STAGE0" for name in files},
            env_names=list(self.env_names),
            upload=self.object_storage is not None,
        )
        body: dict[str, Any] = {
            "event": self.event,
            "config": build_config(
                env_name="STAGE0",
                run_script=run_script,
                image=self.image,
                event=self.event,
                extra_env_names=(
                    ["GWEI_CODE_GET_URL", "GWEI_REPORT_PUT_URL", "GWEI_CHANGES_PUT_URL"]
                    if self.object_storage is not None
                    else []
                ),
            ),
            "env": env,
        }
        if self.branch:
            body["branch"] = self.branch

        data = await self._request("POST", f"/{self.repo}/-/build/start", json=body)
        sn = str(data.get("sn") or "")
        if not sn:
            raise SandboxError(f"CNB 没给出构建号:{data}")
        logger.info("cnb sandbox %s: %s", sn, data.get("buildLogUrl") or "")
        return CnbHandles(
            sn=sn,
            artifact_id=artifact_id,
            cache_hit=cache_hit,
            created_at=time.time(),
            retention_s=self.artifact_retention_s,
            branch=self.branch,
            repo=self.repo,
        )


    async def handshake(self, handle: CnbHandles) -> bool:
        """构建到终态了没有。没到就是还在跑。"""
        try:
            data = await self._request("GET", f"/{self.repo}/-/build/status/{handle.sn}")
        except SandboxError:
            return False
        status = str(data.get("status") or "")
        return status not in ("", PENDING, "running", "start")

    async def invoke(
        self, handle: CnbHandles, *, command: str, env: dict[str, str], timeout_s: int
    ) -> SandboxResult:
        """等这一场跑完,再把它的日志读回来当输出。"""

        deadline = asyncio.get_event_loop().time() + timeout_s
        status = PENDING
        while asyncio.get_event_loop().time() < deadline:
            data = await self._request("GET", f"/{self.repo}/-/build/status/{handle.sn}")
            status = str(data.get("status") or "")
            if status and status not in (PENDING, "running", "start"):
                pipeline = (data.get("pipelinesStatus") or {})
                if pipeline:
                    handle.pipeline_id = str(next(iter(pipeline)))
                break
            await asyncio.sleep(self.poll_s)
        else:
            return SandboxResult(
                report={},
                exit_code=None,
                error=f"等了 {timeout_s}s 还没跑完({status})",
                timed_out=True,
                entry=await self.entries(handle),
            )

        output = await self._log(handle)
        return SandboxResult(
            report={},
            exit_code=0 if status == "success" else 1,
            output=output,
            error="" if status == "success" else f"构建 {status}",
            timed_out=False,
            entry=await self.entries(handle),
        )

    async def fetch(self, handle: CnbHandles, paths: list[str]) -> dict[str, bytes]:
        """把这一场的产物取回来。

        只取平台认得的两个位置:`report.json` 与改动包。其余东西再怎么取也没有
        第二个人看,不如不取 —— 少一次搬运就少一次"它在沙箱外动了什么"的机会。
        """

        out: dict[str, bytes] = {}
        report = await self._file(handle, f"{INBOX}/{REPORT_NAME}")
        if report is not None and REPORT_NAME in paths:
            out[REPORT_NAME] = report
        archive = await self._file(handle, f"{INBOX}/{CHANGES_ARCHIVE}")
        if archive is not None:
            out[CHANGES_ARCHIVE] = archive
        return out

    @staticmethod
    def _expiry(handle: CnbHandles) -> float | None:
        if handle.created_at and handle.retention_s > 0:
            return handle.created_at + handle.retention_s
        return None

    async def entries(self, handle: CnbHandles) -> Entry:
        expiry = self._expiry(handle)
        if expiry is not None:
            expires_at = datetime.fromtimestamp(expiry, timezone.utc).isoformat()
            if time.time() > expiry:
                return Entry(
                    provider=self.name,
                    id=handle.sn,
                    home=f"{self.home}/workspace",
                    expired=True,
                    expires_at=expires_at,
                    extra={"event": self.event, "repo": self.repo, "reason": "artifact_expired"},
                )
            return Entry(
                provider=self.name,
                id=handle.sn,
                url=f"https://cnb.cool/{self.repo}/-/build/logs/{handle.sn}",
                home=f"{self.home}/workspace",
                expires_at=expires_at,
                extra={"event": self.event, "repo": self.repo},
            )
        return Entry(
            provider=self.name,
            id=handle.sn,
            url=f"https://cnb.cool/{self.repo}/-/build/logs/{handle.sn}",
            home=f"{self.home}/workspace",
            extra={"event": self.event, "repo": self.repo},
        )


    # -- 与 CNB 说话 ---------------------------------------------------

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.request(method, url, headers=self._headers(), **kwargs)
        if response.status_code >= 400:
            raise SandboxError(
                f"CNB {path} 返回 {response.status_code}:{response.text[:300]}"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise SandboxError(f"CNB {path} 回的不是 JSON:{exc}") from exc

    async def _log(self, handle: CnbHandles) -> str:
        """构建日志。剥掉时间戳与颜色码,剩下的才是这一场里命令说了什么。"""

        if not handle.pipeline_id:
            data = await self._request("GET", f"/{self.repo}/-/build/status/{handle.sn}")
            pipelines = data.get("pipelinesStatus") or {}
            if pipelines:
                handle.pipeline_id = str(next(iter(pipelines)))
        if not handle.pipeline_id:
            return ""
        url = f"{self.base_url}/{self.repo}/-/build/logs/{handle.pipeline_id}/download"
        async with httpx.AsyncClient(timeout=120) as client:
            response = await client.get(url, headers=self._headers())
        if response.status_code >= 400:
            return ""
        text = _ANSI.sub("", response.text)
        lines = []
        for line in text.splitlines():
            stripped = _LOG_PREFIX.sub("", line)
            if stripped.strip():
                lines.append(stripped)
        return "\n".join(lines)

    async def _file(self, handle: CnbHandles, name: str) -> bytes | None:
        """产物取回。

        构建容器是临时的,跑完就没了;CNB 的构建产物也不在本仓库的制品库里。
        所以产物必须先落到一个两边都够得着的地方:那就是 `object_storage`。
        没配的时候如实返回空 —— 不假装取到了,也不悄悄把"没交报告"说成"跑完了"。
        """

        expiry = self._expiry(handle)
        if expiry is not None and time.time() > expiry:
            logger.info("cnb %s: %s 已过保留期,不再取回", handle.sn, name)
            return None
        if self.object_storage is None:
            logger.info("cnb %s: 没配 object_storage,%s 取不回来", handle.sn, name)
            return None
        key = f"{handle.artifact_id or handle.sn}/{name}"
        return await self.object_storage.get(key)


class CnbObjectStorage:
    """S3 兼容对象存储;平台签 URL,沙箱只拿 URL,不拿桶凭据。"""

    def __init__(
        self,
        *,
        endpoint: str,
        bucket: str,
        prefetch_url: str = "",
        access_key: str,
        secret_key: str,
        region: str = "us-east-1",
        session_token: str = "",
        expires_s: int = 900,
    ) -> None:
        if not all((endpoint.strip(), bucket.strip(), access_key.strip(), secret_key.strip())):
            raise SandboxError("对象存储配置不完整:需要 endpoint/bucket/access_key/secret_key")
        if not 1 <= expires_s <= 604800:
            raise SandboxError("对象存储签名有效期必须在 1..604800 秒之间")
        self.endpoint = endpoint.rstrip("/")
        self.bucket = bucket.strip("/")
        self.prefetch_url = prefetch_url.rstrip("/")
        self.access_key = access_key
        self.secret_key = secret_key
        self.region = region
        self.session_token = session_token
        self.expires_s = expires_s

    @staticmethod
    def _sign(key: bytes, value: str) -> bytes:
        return hmac.new(key, value.encode("utf-8"), hashlib.sha256).digest()

    def url_for(self, key: str, method: str) -> str:
        """按 AWS Signature V4 签一个只允许单键、单方法和限时访问的 URL。"""
        method = method.upper()
        if method not in ("GET", "PUT"):
            raise ValueError("对象存储只允许签 GET/PUT")
        parsed = urlsplit(self.endpoint)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise SandboxError("对象存储 endpoint 必须是 http(s) URL")
        now = datetime.now(timezone.utc)
        day = now.strftime("%Y%m%d")
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        scope = f"{day}/{self.region}/s3/aws4_request"
        path = f"{parsed.path.rstrip('/')}/{self.bucket}/{key}"
        canonical_uri = quote(path, safe="/-_.~")
        query = {
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-Credential": f"{self.access_key}/{scope}",
            "X-Amz-Date": stamp,
            "X-Amz-Expires": str(self.expires_s),
            "X-Amz-SignedHeaders": "host",
        }
        if self.session_token:
            query["X-Amz-Security-Token"] = self.session_token
        canonical_query = urlencode(sorted(query.items()))
        canonical = chr(10).join(
            (
                method,
                canonical_uri,
                canonical_query,
                f"host:{parsed.netloc}" + chr(10),
                "host",
                "UNSIGNED-PAYLOAD",
            )
        )
        to_sign = chr(10).join(
            (
                "AWS4-HMAC-SHA256",
                stamp,
                scope,
                hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
            )
        )
        date_key = self._sign(f"AWS4{self.secret_key}".encode("utf-8"), day)
        region_key = self._sign(date_key, self.region)
        service_key = self._sign(region_key, "s3")
        signing_key = self._sign(service_key, "aws4_request")
        signature = hmac.new(signing_key, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        return urlunsplit(
            (
                parsed.scheme,
                parsed.netloc,
                canonical_uri,
                f"{canonical_query}&X-Amz-Signature={signature}",
                "",
            )
        )

    def download_url(self, key: str) -> str:
        return self.url_for(key, "GET")

    def upload_url(self, key: str) -> str:
        return self.url_for(key, "PUT")

    async def put(self, key: str, data: bytes) -> str:
        """平台上传输入包,返回沙箱可 GET 的签名地址。"""
        url = self.upload_url(key)
        async with httpx.AsyncClient(timeout=300) as client:
            response = await client.put(url, content=data)
        if response.status_code >= 400:
            raise SandboxError(f"对象存储 PUT 失败({response.status_code}):{response.text[:200]}")
        return self.download_url(key)

    async def get(self, key: str) -> bytes | None:
        url = self.download_url(key)
        async with httpx.AsyncClient(timeout=120) as client:
            response = await client.get(url)
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise SandboxError(f"对象存储 GET 失败({response.status_code}):{response.text[:200]}")
        return response.content


__all__ = [
    "CHANGES_ARCHIVE",
    "CnbObjectStorage",
    "CODE_ARCHIVE",
    "CnbHandles",
    "CnbSandbox",
    "INBOX",
    "MAX_INLINE_BYTES",
    "build_config",
    "script",
]
