# engine/plugin_manager/grpc_server.py
"""给进程外插件作者用的服务端骨架 —— 只实现业务方法,协议细节在这里。

缺了本包的话,每个插件都要自己:定义 servicer、把 JSON 编解码写在每个 RPC 里、
把返回值塞进对应的 protobuf 消息。这是机械劳动,而且每写一遍就多一处不一致。

用法:

    from engine.plugin_manager.grpc_server import serve

    class MyPlugin:
        async def execute_task(self, task, params):
            return {"status": "ok"}

        async def handle_event(self, event, data):
            return {"status": "ignored"}

    serve(MyPlugin(), port=50051)

任务名、能力名、Hook 订阅、要哪些配置都由 `plugin.yaml` 声明,插件只需要实现方法本身。

**效果四方法**:声明了 `effects` 的插件,`execute_task` 会被带着不同的
`params["phase"]` 调到 —— `execute` / `undo` / `window` / `verify`。四种阶段
在这里翻译成与进程内提供者同名的方法,插件写起来跟进程内一模一样:

    class MyPlugin:
        async def execute(self, task, args): ...            -> {"handle": "..."}
        async def undo(self, task, args, handle): ...
        async def window(self, effect, handle): ...          -> Window / dict
        async def verify(self, effect, handle): ...          -> (ok, facts)

不写 execute/undo/window/verify 四个方法也能用:对应阶段会退回同一个 `execute_task(task, params)`,
`params` 里带着 `phase` / `effect` / `handle`,自己分派即可。

**失败语义**:抛 `EffectNotApplied` 表示"确定没碰到下游",核心把单元记成可重试的
failed;抛别的异常记成 unknown。是否碰到下游只有插件自己知道。
"""

from __future__ import annotations

import dataclasses
import json
import logging
from concurrent import futures
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger(__name__)


class PluginHandlers(Protocol):
    """插件要实现的业务方法;没实现的按"不做"回。"""

    async def execute_task(self, task: str, params: dict) -> dict: ...

    async def handle_event(self, event: str, data: dict) -> dict: ...


def _plain(value: Any) -> Any:
    """返回值可能是 Window / tuple / pydantic 对象:先摊成 JSON 认得的形状。

    Window 摊平而不是转字符串:`{"seconds": n}` 与 `{"unbounded": true}` 是核心
    判"还能撤多久"的唯一依据,摊坏了就等于说"读不到窗口"。
    """
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _dumps(value: Any) -> bytes:
    return json.dumps(_plain(value), ensure_ascii=False, default=str).encode("utf-8")


def _is_not_applied(exc: BaseException) -> bool:
    """插件说得出"下游确定没动"吗。按类名认,免得插件为了继承它去依赖引擎。"""
    from engine.change_unit.errors import EffectNotApplied

    return isinstance(exc, EffectNotApplied)


def _task_response(exc: BaseException, plugin_pb2):
    from .grpc_loader import NOT_APPLIED

    if _is_not_applied(exc):
        return plugin_pb2.TaskResponse(success=False, error=str(exc), error_kind=NOT_APPLIED)
    return plugin_pb2.TaskResponse(success=False, error=str(exc))


def _loads(raw: bytes) -> dict:
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"载荷不是 JSON: {e}") from e
    return data if isinstance(data, dict) else {"value": data}


def _effect(payload: dict):
    """wire 上的效果 → Effect。

    远端拿到的必须是**与进程内同一个类型**,不然 window / verify 里
    `effect.capability`、`effect.args` 等属性写法才能直接复用。
    """
    from engine.change_unit.model import Effect

    return Effect(
        task=str(payload.get("task") or ""),
        args=dict(payload.get("args") or {}),
        undo_task=str(payload.get("undo_task") or ""),
        undo_kind=str(payload.get("undo_kind") or "retained"),
        label=str(payload.get("label") or ""),
        capability=str(payload.get("capability") or ""),
        verify=tuple(
            dict(rule) for rule in (payload.get("verify") or ()) if isinstance(rule, dict)
        ),
    )


def _dispatch_phase(plugin: Any, phase: str, task: str, params: dict) -> Any:
    """按阶段找插件的方法;没有就交回 execute_task 自己分派。

    window / verify 拿到的是 effect(整条声明)与 handle,不是散装参数:进程内
    提供者的签名就是这样,远端照抄一份,迁移过来不用改逻辑。
    """
    method = getattr(plugin, phase, None) if phase else None
    if phase == "execute" and method is not None:
        return method(task, params.get("args") or params)
    if phase == "undo" and method is not None:
        return method(task, params.get("args") or {}, params.get("handle") or "")
    if phase in ("window", "verify") and method is not None:
        return method(_effect(params.get("effect") or {}), params.get("handle"))
    return plugin.execute_task(task, params)


_SOURCE_METHODS = {
    # wire 名 → (插件方法名, 参数名)
    "status": ("webhook_configured", ()),
    "verify": ("verify_webhook", ("headers", "body")),
    "receive": ("parse_webhook", ("headers", "body")),
    "signals": ("parse_signals", ("headers", "body")),
    "workspace": ("workspace_source", ("repo",)),
    "read_pull": ("read_pull", ("repo", "number")),
    "list_issues": ("list_issues", ("repo", "cursor")),
}


def _source_params(method: str, params: dict) -> dict:
    """wire 参数 → 插件方法的实参。

    这里把 `body_b64` 解回原始字节:验签是对原始字节算的 HMAC,拿一份解码后
    再编回去的字节去比对,只会静默地永远失败。插件看到的就是它自己那份签名。
    """
    import base64

    out = dict(params)
    if "body_b64" in out:
        try:
            out["body"] = base64.b64decode(str(out.pop("body_b64") or ""))
        except (ValueError, TypeError) as e:
            raise ValueError(f"body_b64 不是合法的 base64:{e}") from e
    return out


def _source_result(method: str, value: Any) -> dict:
    """插件方法的返回值 → wire 上的形状(见 `engine/ingest/source.py`)。

    `null` 与空列表是两个答案:前者是"这条投递我不关心",后者是"这次没查出
    什么"。入口靠这两者分开 `ignored` 与 `queued: 0`,wire 上不能塌成一个空对象。
    """
    if method == "status":
        return {"configured": bool(value)}
    if method == "verify":
        return {"ok": bool(value)}
    if method == "receive":
        return {"event": _plain(value) if value is not None else None}
    if method == "signals":
        return {"signals": [_plain(item) for item in (value or [])]}
    if method == "workspace":
        return _plain(value) or {}
    if method == "read_pull":
        return {"pull": _plain(value) if value is not None else None}
    if method == "list_issues":
        # IssuePage 摊成 {"issues": [...], "cursor": ""}
        return _plain(value) or {"issues": [], "cursor": ""}
    return _plain(value) or {}


_SANDBOX_METHODS = ("prepare", "handshake", "invoke", "fetch", "entries")


def _sandbox_params(method: str, params: dict) -> dict:
    """wire 参数 → 沙箱方法的实参。

    文件与产物过 wire 是 base64 的原始字节:`prepare` 要把它们解回 bytes,
    `fetch` 的返回值要再 base64 回去。与来源协议同一个口径。
    """
    import base64

    out = dict(params)
    if method == "prepare":
        files = out.get("files") or {}
        out["files"] = {
            str(name): base64.b64decode(str(data or "")) for name, data in dict(files).items()
        }
        name = str(out.pop("workspace_name", "") or out.get("workspace", "") or "workspace")
        out["workspace"] = Path(name)
    return out


def _sandbox_result(method: str, value: Any) -> dict:
    """插件方法的返回值 → wire 上的形状(见 `engine/harness/sandbox.py`)。"""
    import base64
    import dataclasses

    def plain(raw: Any) -> Any:
        if dataclasses.is_dataclass(raw) and not isinstance(raw, type):
            return dataclasses.asdict(raw)
        if isinstance(raw, (list, tuple)):
            return [plain(item) for item in raw]
        return _plain(raw) if hasattr(raw, "model_dump") else raw

    if method == "prepare":
        return {"handle": plain(value)}
    if method == "handshake":
        return {"ok": bool(value)}
    if method == "invoke":
        result = plain(value)
        if not isinstance(result, dict):
            return {"report": {}, "exit_code": None, "output": "", "error": "", "timed_out": False}
        entry = result.get("entry")
        if dataclasses.is_dataclass(entry) and not isinstance(entry, type):
            result["entry"] = dataclasses.asdict(entry)
        return result
    if method == "fetch":
        files = dict(value or {})
        return {
            "files": {
                str(name): base64.b64encode(bytes(data)).decode("ascii")
                for name, data in files.items()
            }
        }
    if method == "entries":
        return {"entry": plain(value)}
    return _plain(value) or {}


def _dispatch_sandbox(plugin: Any, method: str, params: dict, run) -> dict:
    """沙箱五动作之一:调插件上的同名方法,形状对不上的如实说"没实现"。

    与来源七方法同一个口径:方法名直呼(`prepare` / `invoke`),wire 上的分派靠
    `metadata["sandbox"]`,插件不必认识核心的内部名字。
    """
    if method not in _SANDBOX_METHODS:
        return {"unsupported": True, "reason": f"不认识的沙箱方法 {method!r}"}
    handler = getattr(plugin, method, None)
    if handler is None:
        from engine.harness.sandbox import MISSING_PHRASE

        phrase = MISSING_PHRASE.get(method, f"没有实现 {method}")
        return {"unsupported": True, "reason": f"这个沙箱{phrase}:远端没有实现 {method}"}
    values = _sandbox_params(method, params)
    if method == "prepare":
        outcome = run(
            handler(workspace=values.get("workspace"), files=values.get("files") or {})
        )
    elif method == "handshake":
        outcome = run(handler(params.get("handle")))
    elif method == "invoke":
        outcome = run(
            handler(
                params.get("handle"),
                command=str(params.get("command") or ""),
                env=dict(params.get("env") or {}),
                timeout_s=int(params.get("timeout_s") or 0),
            )
        )
    elif method == "fetch":
        outcome = run(handler(params.get("handle"), list(params.get("paths") or [])))
    else:
        outcome = run(handler(params.get("handle")))
    return _sandbox_result(method, outcome)


def _dispatch_source(plugin: Any, method: str, params: dict, run) -> dict:
    """来源七方法之一:调插件上的同名方法,形状对不上的方法如实说"没实现"。

    `run` 是 servicer 里那个把协程跑完的闭包:来源方法在本仓库里既可能是同步的
    (验签、解析)也可能是异步的(取代码、翻页),插件不该为了这条 wire 改签名。
    """
    spec = _SOURCE_METHODS.get(method)
    if spec is None:
        return {"unsupported": True, "reason": f"不认识的来源方法 {method!r}"}
    name, arg_names = spec
    handler = getattr(plugin, name, None)
    if handler is None:
        # 说"哪一格没有"的那句话只有一处(核心那份),远端不自造一句近义的
        from engine.ingest.source import MISSING_PHRASE

        phrase = MISSING_PHRASE.get(name, f"没有实现 {name}")
        return {"unsupported": True, "reason": f"这个来源{phrase}:远端没有实现 {name}"}
    values = _source_params(method, params)
    args = [values.get(arg, "" if arg != "number" else 0) for arg in arg_names]
    return _source_result(method, run(handler(*args)))


def build_servicer(plugin: Any):
    """把一个实现了 execute_task/handle_event/handle_hook 的对象包成 gRPC servicer。

    同步调用在 grpc 的线程池里跑;插件方法若是协程,这里用一个临时事件循环跑完。
    插件不必关心自己被哪种方式调用。
    """
    import asyncio

    from .grpc_proto import plugin_pb2, plugin_pb2_grpc

    def run(value):
        if asyncio.iscoroutine(value):
            return asyncio.run(value)
        return value

    class Servicer(plugin_pb2_grpc.PluginServiceServicer):
        def Startup(self, request, context):
            info = request.plugin_info
            logger.info(
                "startup: %s v%s (%d capabilities)",
                info.name,
                info.version,
                len(info.capabilities),
            )
            hook = getattr(plugin, "on_startup", None)
            if hook is not None:
                try:
                    run(hook())
                except Exception as e:  # noqa: BLE001 - 插件自己的启动失败,如实回
                    logger.error("plugin on_startup failed: %s", e)
                    return plugin_pb2.StartupResponse(success=False, message=str(e))
            return plugin_pb2.StartupResponse(success=True, message="ok")

        def Shutdown(self, request, context):
            hook = getattr(plugin, "on_shutdown", None)
            if hook is not None:
                try:
                    run(hook())
                except Exception as e:  # noqa: BLE001
                    logger.warning("plugin on_shutdown failed: %s", e)
            return plugin_pb2.ShutdownResponse(success=True)

        def HealthCheck(self, request, context):
            hook = getattr(plugin, "health_check", None)
            if hook is None:
                return plugin_pb2.HealthResponse(healthy=True, message="ok")
            try:
                healthy = bool(run(hook()))
            except Exception as e:  # noqa: BLE001 - 探活失败只影响健康状态
                return plugin_pb2.HealthResponse(healthy=False, message=str(e))
            return plugin_pb2.HealthResponse(healthy=healthy, message="ok")

        def Configure(self, request, context):
            """核心把某个 scope 的值推下来,插件自行保存。"""
            handler = getattr(plugin, "configure", None)
            if handler is None:
                return plugin_pb2.ConfigureResponse(
                    success=True, message="插件没有实现 configure,值留在核心"
                )
            try:
                run(
                    handler(
                        request.scope,
                        dict(request.config),
                        list(request.missing),
                    )
                )
            except Exception as e:  # noqa: BLE001 - 插件拒收要说出来,不能装作收下了
                logger.warning("plugin configure(%s) failed: %s", request.scope, e)
                return plugin_pb2.ConfigureResponse(success=False, message=str(e))
            return plugin_pb2.ConfigureResponse(success=True, message="ok")

        def HandleEvent(self, request, context):
            try:
                data = _loads(request.data)
                result = run(plugin.handle_event(request.event, data))
            except Exception as e:  # noqa: BLE001 - 远端自己的错,回给核心去记
                return plugin_pb2.EventResponse(success=False, error=str(e))
            return plugin_pb2.EventResponse(success=True, result=_dumps(result or {}))

        def ExecuteTask(self, request, context):
            """能力调用与效果四方法的共同入口,靠 metadata["phase"] 分流。

            有对应方法就交给它(插件写起来与进程内一致),没有就退回 execute_task
            并把 phase 放进 params —— 老插件不必改一行。
            """
            try:
                params = _loads(request.params)
                metadata = dict(request.metadata)
                phase = metadata.get("phase", "")
                source = metadata.get("source", "")
                sandbox = metadata.get("sandbox", "")
                if phase:
                    params = {**params, "phase": phase}
                if source:
                    result = _dispatch_source(plugin, source, params, run)
                elif sandbox:
                    result = _dispatch_sandbox(plugin, sandbox, params, run)
                else:
                    result = run(_dispatch_phase(plugin, phase, request.task, params))
            except Exception as e:  # noqa: BLE001 - 远端自己的错,回给核心去记
                return _task_response(e, plugin_pb2)
            if isinstance(result, tuple):
                # verify 的两段返回值:核心要的是 ok 与 facts 分开的两样东西
                ok, facts = result
                result = {"ok": bool(ok), "facts": dict(facts or {})}
            return plugin_pb2.TaskResponse(success=True, result=_dumps(result or {}))

        def HandleHook(self, request, context):
            handler = getattr(plugin, "handle_hook", None)
            payload = _loads(request.payload)
            if handler is None:
                # 没订阅 Hook 的插件被问到:允许 + 原样返回
                return plugin_pb2.HookResponse(allowed=True, payload=_dumps(payload))
            try:
                result = run(handler(request.point, payload))
            except Exception as e:  # noqa: BLE001
                return plugin_pb2.HookResponse(allowed=False, error=str(e))
            if result is False:
                return plugin_pb2.HookResponse(allowed=False)
            if result is None:
                # observe:没有新载荷可回
                return plugin_pb2.HookResponse(allowed=True)
            return plugin_pb2.HookResponse(allowed=True, payload=_dumps(result))

    return Servicer()


def serve(plugin: Any, *, host: str = "127.0.0.1", port: int = 50051, workers: int = 4):
    """起服务并阻塞。Ctrl+C 干净退出。"""
    import grpc

    from .grpc_proto import plugin_pb2_grpc

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=workers))
    plugin_pb2_grpc.add_PluginServiceServicer_to_server(build_servicer(plugin), server)
    server.add_insecure_port(f"{host}:{port}")
    server.start()
    logger.info("plugin listening on %s:%s", host, port)
    try:
        server.wait_for_termination()
    except KeyboardInterrupt:
        logger.info("plugin stopping")
        server.stop(0)


__all__ = ["PluginHandlers", "build_servicer", "serve"]
