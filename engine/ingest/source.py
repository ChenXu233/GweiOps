# engine/ingest/source.py
"""来源适配器的契约 —— 核心对一个来源只问这几件事。

一个来源(代码托管、告警系统)由适配器插件提供,核心不认识任何一家的字段名。
适配器要能被 `POST /webhook/{source}` 接进来、被工作流当成"这条投递来自谁"来用,
必须给出下面这几样:

| 名字 | 核心拿它做什么 | 在哪声明 |
| --- | --- | --- |
| `source` | `/webhook/<source>` 按它分发;回评按同名 binding 解析效果提供者 | 清单 `source` 块 |
| `mentions` | 这个来源上人叫平台用的触发词(CNB 上是 `@CodeBuddy`,不是 `@gwei`) | 清单 `source` 块 |
| `produces` | 产出归一化事件还是信号 | 清单 `source` 块 |
| `webhook_configured()` / `verify_webhook()` / `parse_webhook()` | 验签与归一化 | 插件实现 |
| `workspace_source(repo)` | 把哪份代码、哪条分支放进工作区 | 插件实现 |
| `list_issues(repo)` | 接进来的那一刻,这个仓库上已经有哪些议题(可选能力) | 插件实现 |

前三行是**声明**,落在清单里:控制台在对面进程没起来时也要讲得清它是什么,
加载期也才能校验。实例属性(`source` / `mentions` / `produces`)只在清单没写时
兜底;两处都写且不一致时加载期拒绝(见 `plugin_manager/manifest.py`)。

后三行是**方法**。进程内插件就是同名方法;进程外插件没有实例属性可读,方法是经
既有 `ExecuteTask` 的一条 wire(见本文末「进程外:同一份方法的 wire 形状」)。
本模块的 `webhook_configured_of` / `verify_webhook_of` / `parse_webhook_of` /
`parse_signals_of` / `workspace_source_of` / `read_pull_of` / `list_issues_of`
是核心唯一的调用面:调用方不必知道对面在哪个进程里。

`list_issues` 是**可选**的:不声明就是"这个来源列不出来",入口照原样说"列不了",
不去猜、不兜底。声明了就要一次返回本页的所有议题,由 `since` 给出下一页的继续点
(见 `IssuePage`)—— 分页是"这个来源怎么翻页"的事,核心不知道任何一家的游标。

**不拿某一个适配器兜底**:把 GitHub 的仓库名发给 CNB,要么 404,要么在另一个
仓库里留下一条评论。所以解析只有一种"找不到"的表达 —— `LookupError`,调用方
据此如实报错,不猜。
"""

from __future__ import annotations

import base64
import inspect
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # 只为注解:运行期按需导入,免得来源契约依赖插件管理器
    from engine.harness.workspace import Source as WorkspaceSource
    from engine.plugin_manager.manifest import SourceDecl

# 一条评论要平台动起来,得有人用这些词叫它。空元组 = 这个来源不接评论触发。
DEFAULT_MENTIONS: tuple[str, ...] = ()


@dataclass(frozen=True)
class IssueRef:
    """来源上的一个议题,已经归一化成平台这一侧的形状。

    只有这几栏:`repo` / `source` 由调用方补(它才知道自己在接哪个仓库),
    `number` 每一条都必须有 —— 议题号是仓库内唯一的那个键,别的都可能缺。
    """

    number: int
    title: str
    body: str = ""
    action: str = "opened"
    is_pull: bool = False


@dataclass(frozen=True)
class IssuePage:
    """一页议题 + 下一页的继续点。

    `cursor` 为空 = 没有下一页。它是不透明的:核心只把它原样交还给同一个适配器,
    不解释、不拼装 —— 游标是"这个来源怎么翻页"的事。
    """

    issues: list[IssueRef] = field(default_factory=list)
    cursor: str = ""


# ---------------------------------------------------------------------------
# 进程外:同一份方法的 wire 形状
# ---------------------------------------------------------------------------
#
# 这七个方法都经既有的 `ExecuteTask` 走,不新增 rpc。任务名来自清单的 `tasks`
# 块(与能力名映射同一套规则),`metadata["source"]` 说明这是七件事里的哪一件——
# 远端据此把参数直接交给自己的同名方法,不必认识核心的内部名字。
#
#   方法            任务名(缺省)             参数                        返回
#   status          source.status             {}                          {"configured": bool}
#   verify          tasks.webhook.verify      {"headers", "body_b64"}     {"ok": bool, "reason": ""}
#   receive         tasks.webhook.receive     {"headers", "body_b64"}     {"event": {...}|null}
#   signals         tasks.webhook.receive     {"headers", "body_b64"}     {"signals": [...]}
#   workspace       source.workspace          {"repo"}                    {"archive_url", "token", "branch"}
#   read_pull       source.read_pull          {"repo", "number"}          {"pull": {...}|null}
#   list_issues     source.list_issues        {"repo", "cursor"}          {"issues": [...], "cursor": ""}
#
# 三处形状上的决定:
#
# - **body 过 wire 是 base64 的原始字节**。验签是对原始字节算的 HMAC,先 JSON 化
#   再解析回来的字节已经不是同一串,验签会静默地永远失败。
# - **`null` 要能表达**。`{"event": null}` 是"这条投递我不关心",`{"signals": []}`
#   是"这次没查出什么"。入口本来就分得开(`ignored` 与 `queued: 0`),wire 上
#   不能塌成一个空对象。
# - **缺方法说得出"我不知道"**。远端回 `{"unsupported": true, "reason": ...}`,
#   核心据此抛 `LookupError`——与进程内插件"没有这个方法"同一句话。
SOURCE_METHODS = (
    "status",
    "verify",
    "receive",
    "signals",
    "workspace",
    "read_pull",
    "list_issues",
)


def wire_adapter(adapter: Any) -> Any | None:
    """这个实例的 wire 面;进程内插件没有,返回 None。

    只有一处判断:进程外代理用它自己的 `source_call` 说话,别人不经过这里。
    方法名与进程内的同名方法**刻意不同**——进程外的这几个是协程,同名会让
    `if adapter.verify_webhook(...)` 拿到一个恒真的协程,验签就被静默跳过了。
    """
    return getattr(adapter, "source_call", None)


async def _maybe_await(value: Any) -> Any:
    """进程内插件的方法有同步有异步,这里只看返回的是不是可等待对象。"""
    if inspect.isawaitable(value):
        return await value
    return value


def _encoded_body(body: bytes) -> str:
    return base64.b64encode(body or b"").decode("ascii")


async def _wire(adapter: Any, method: str, params: dict) -> dict:
    outcome = await adapter.source_call(method, params)
    if not isinstance(outcome, dict):
        raise LookupError(f"{type(adapter).__name__} 的 {method} 回的不是对象")
    if outcome.get("unsupported"):
        raise LookupError(str(outcome.get("reason") or f"{method}:远端没实现这一格"))
    return outcome


# 缺一格时那句话要能被人读懂,而不是读成一个类名。与 `LookupError` 一起给出。
MISSING_PHRASE: dict[str, str] = {
    "webhook_configured": "说不出自己配没配",
    "verify_webhook": "验不了签",
    "parse_webhook": "把投递翻译不成事件",
    "parse_signals": "把投递翻译不成信号",
    "workspace_source": "代码进不了工作区",
    "read_pull": "读不了合并请求",
    "list_issues": "列不出仓库里已有的议题",
}


async def _local(adapter: Any, name: str, *args: Any) -> Any:
    """进程内适配器:打同名方法。没有这个方法就抛 `LookupError`,由调用方如实说。"""
    fn = getattr(adapter, name, None)
    if fn is None:
        phrase = MISSING_PHRASE.get(name, f"没有实现 {name}")
        raise LookupError(f"{type(adapter).__name__} {phrase}:这个来源缺这一格")
    return await _maybe_await(fn(*args))


async def webhook_configured_of(adapter: Any) -> bool:
    """这个来源配齐了接投递要的东西吗。进程外问它的 wire,进程内问它自己。"""
    if wire_adapter(adapter) is not None:
        return bool((await _wire(adapter, "status", {})).get("configured"))
    return bool(await _local(adapter, "webhook_configured"))


async def verify_webhook_of(adapter: Any, headers: dict, body: bytes) -> tuple[bool, str]:
    """签名对不对。返回 (结论, 理由);理由只用于日志与 401 的说明,不含秘密。

    进程外的验签发生在核心之外:核心只能保证"没验过签就不入队",保证不了
    "对面真验了"。这是把执行面交出去的必然代价,与效果提供者同一性质。
    """
    if wire_adapter(adapter) is not None:
        outcome = await _wire(
            adapter, "verify", {"headers": dict(headers), "body_b64": _encoded_body(body)}
        )
        return bool(outcome.get("ok")), str(outcome.get("reason") or "")
    ok = bool(await _local(adapter, "verify_webhook", headers, body))
    return ok, "" if ok else "签名校验没通过"


async def parse_webhook_of(adapter: Any, headers: dict, body: bytes) -> dict | None:
    """投递 → 归一化事件。`None` 是"这条投递我不关心",不是失败。"""
    if wire_adapter(adapter) is not None:
        event = (await _wire(
            adapter, "receive", {"headers": dict(headers), "body_b64": _encoded_body(body)}
        )).get("event")
        if event is not None and not isinstance(event, dict):
            raise LookupError(f"{type(adapter).__name__} 的 receive 给的 event 不是对象")
        return event
    return await _local(adapter, "parse_webhook", headers, body)


async def parse_signals_of(adapter: Any, headers: dict, body: bytes) -> list[dict]:
    """投递 → 若干条信号。形状不合法由生产方抛(进程内 `SignalError`,进程外由对面抛)。"""
    if wire_adapter(adapter) is not None:
        signals = (await _wire(
            adapter, "signals", {"headers": dict(headers), "body_b64": _encoded_body(body)}
        )).get("signals")
        return [item for item in (signals or []) if isinstance(item, dict)]
    raw = await _local(adapter, "parse_signals", headers, body)
    return list(raw or [])


async def list_issues_of(adapter: Any, repo: str, cursor: str = "") -> IssuePage:
    """问适配器要一页议题。没声明这个能力就抛 `LookupError`,由调用方如实报告。"""
    if wire_adapter(adapter) is not None:
        raw = await _wire(adapter, "list_issues", {"repo": repo, "cursor": cursor})
        return IssuePage(
            issues=[
                IssueRef(
                    number=int(item.get("number") or 0),
                    title=str(item.get("title") or ""),
                    body=str(item.get("body") or ""),
                    action=str(item.get("action") or "opened"),
                    is_pull=bool(item.get("is_pull")),
                )
                for item in (raw.get("issues") or [])
                if isinstance(item, dict) and item.get("number") is not None
            ],
            cursor=str(raw.get("cursor") or ""),
        )
    page = await _local(adapter, "list_issues", repo, cursor)
    return page


def source_adapter(source: str) -> Any:
    """按来源名取适配器:声明了 `source` 且能收 webhook 的那一个。

    这是核心与"有哪些来源"的唯一接触面。注册表没加载、来源没装、或同名来源
    有多个提供者,一律抛 `LookupError` —— 本函数不返回 None,调用方也不必再
    判空一次"会不会拿到一个错的默认适配器"。
    """
    if not source:
        raise LookupError("没有来源名就没有适配器")
    try:
        from engine.plugin_manager import registry

        adapter = registry.webhook_adapter(source)
    except LookupError:
        raise
    except Exception as exc:  # noqa: BLE001 - 注册表没加载:当成"这个来源不可用"
        raise LookupError(f"插件注册表没起来,取不到 {source} 的适配器:{exc}") from exc
    if adapter is None:
        raise LookupError(
            f"没有为 {source} 配置 webhook 适配器:装上声明 webhook.receive 的插件再来"
        )
    return adapter


def declaration_of(adapter: Any) -> "SourceDecl | None":
    """这个适配器声明的来源。清单是唯一声明源,实例属性只在清单没写时兜底。

    注册表不认识这个实例时(单测里手工构造的替身),退回到实例属性:兜底那一半
    服务"还没搬进清单"的插件,不给它编一个来源名。
    """
    from engine.plugin_manager import registry

    try:
        return registry.source_decl(adapter)
    except Exception:  # noqa: BLE001 - 注册表没起来:按实例属性兜底,不编造声明
        return None


async def source_catalog() -> list[dict[str, Any]]:
    """已启用来源的实时目录:标识、显示名、配置状态与缺项提示。

    是协程而不是普通函数:进程外的"配没配"只有对面知道,问它要一次。
    """
    from engine.plugin_manager import registry

    out: list[dict[str, Any]] = []
    for adapter in registry.webhook_adapters():
        decl = declaration_of(adapter)
        if decl is None:
            continue
        try:
            configured = await webhook_configured_of(adapter)
        except Exception:  # noqa: BLE001 - 配置读不出来按未配置,不假报已接通
            configured = False
        out.append(
            {
                "source": decl.name,
                "label": decl.display_label,
                "configured": configured,
                "config_hint": decl.config_hint or f"{decl.name.upper()}_WEBHOOK_SECRET",
            }
        )
    return sorted(out, key=lambda item: item["source"])


def mentions_of(adapter: Any) -> tuple[str, ...]:
    """来源声明的触发词。没声明就是"这个来源不接评论触发",不继承别人的名字。"""
    decl = declaration_of(adapter)
    if decl is not None:
        return decl.mentions
    raw = getattr(adapter, "mentions", DEFAULT_MENTIONS) or ()
    return tuple(str(item).lower() for item in raw if str(item).strip())


def produces_of(adapter: Any) -> str:
    """这个来源产出的是归一化事件还是信号。声明在清单,入口按它分派。"""
    decl = declaration_of(adapter)
    if decl is not None:
        return decl.produces
    return str(getattr(adapter, "produces", "event") or "event")


def config_hint_of(adapter: Any, source: str) -> str:
    """没配密钥时告诉人该去填哪个环境变量。核心不维护来源清单。"""
    decl = declaration_of(adapter)
    if decl is not None and decl.config_hint:
        return decl.config_hint
    return str(getattr(adapter, "config_hint", "") or f"{source.upper()}_WEBHOOK_SECRET")


def mentions_prompt(adapter: Any, body: str) -> bool:
    """这条评论叫到平台了吗。大小写不敏感:人写 `@CodeBuddy` 还是 `@codebuddy` 都算。"""
    text = (body or "").lower()
    return any(term in text for term in mentions_of(adapter))


async def workspace_source_of(adapter: Any, repo: str) -> "WorkspaceSource":
    """这个来源的"代码从哪来"。

    返回 `engine.harness.workspace.Source`。适配器没实现就是不知道怎么把代码交给
    这场运行 —— 抛 `LookupError`,工作流据此如实报告"没开工",而不是拿某个默认
    来源去拉一份不相干的代码。
    """
    from engine.harness.workspace import Source as WorkspaceSource

    if wire_adapter(adapter) is not None:
        raw = await _wire(adapter, "workspace", {"repo": repo})
        return WorkspaceSource(
            archive_url=str(raw.get("archive_url") or ""),
            token=str(raw.get("token") or ""),
            branch=str(raw.get("branch") or ""),
        )
    return await _local(adapter, "workspace_source", repo)


async def read_pull_of(adapter: Any, repo: str, number: int) -> dict | None:
    """这个编号的合并请求是什么。读不了就抛 `LookupError`,调用方如实说。"""
    if wire_adapter(adapter) is not None:
        pull = (await _wire(adapter, "read_pull", {"repo": repo, "number": int(number)})).get(
            "pull"
        )
        if pull is not None and not isinstance(pull, dict):
            raise LookupError(f"{type(adapter).__name__} 的 read_pull 给的 pull 不是对象")
        return pull
    return await _local(adapter, "read_pull", repo, int(number))


__all__ = [
    "DEFAULT_MENTIONS",
    "IssuePage",
    "IssueRef",
    "MISSING_PHRASE",
    "SOURCE_METHODS",
    "config_hint_of",
    "declaration_of",
    "list_issues_of",
    "mentions_of",
    "mentions_prompt",
    "parse_signals_of",
    "parse_webhook_of",
    "produces_of",
    "read_pull_of",
    "source_adapter",
    "source_catalog",
    "verify_webhook_of",
    "webhook_configured_of",
    "wire_adapter",
    "workspace_source_of",
]
