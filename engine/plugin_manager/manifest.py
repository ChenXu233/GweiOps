# engine/plugin_manager/manifest.py
"""插件清单(Manifest v2)——插件与外界唯一的声明式合同。

清单是插件与平台之间的唯一契约:名称、类型、事件订阅、能力(含覆盖优先级
与任务名映射)、Hook 订阅与发布。加载期全部校验,坏清单拒绝注册。

清单里出现不认识的顶层键同样拒绝:写错的 `source:` 被静默丢掉时,插件装得上、
页面上显示启用、投递却永远进不来——那种状态比没装更费解。
"""

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any

import yaml

from .base import PluginType
from .slots import known_slot, slot_hint

# 来源名的词法只有一份:与信号归一化用同一个正则。写两份不一致的正则,同一个
# 名字会先在清单里通过、再到入队那一步被拒。
from engine.ingest.signal import SOURCE_NAME as SOURCE_NAME_FULL

HOOK_MODES = ("observe", "transform", "veto")
HOOK_FAILURE_MODES = ("fail_open", "fail_closed")


class ManifestError(ValueError):
    """清单缺失必填字段或含非法值。"""


EFFECT_UNDO_KINDS = ("retained", "symmetric")


@dataclass(frozen=True)
class EffectDecl:
    """一个效果声明:谁能改什么、怎么撤、怎么验。

    声明权在清单,执行权在插件。核心在加载期解析并校验,坏的直接拒绝注册——
    不让它拖到真去执行时才炸。
    """

    capability: str
    execute_task: str
    undo_task: str
    undo_kind: str = "retained"
    window_read: str = ""
    verify: tuple[dict[str, Any], ...] = ()
    label: str = ""
    execute_args: tuple[str, ...] = ()  # 这次效果认识的参数名,给 intent 提供者当菜单

    def to_effect(self, args: dict[str, Any]):
        """按声明构造一次待执行的效果(引用,不含实现)。"""
        from engine.change_unit.model import Effect

        return Effect(
            task=self.execute_task,
            args=dict(args),
            undo_task=self.undo_task,
            undo_kind=self.undo_kind,
            label=self.label,
            capability=self.capability,
            verify=tuple(dict(rule) for rule in self.verify),
        )


@dataclass(frozen=True)
class ScopeDecl:
    """清单里声明的一块配置:插件要哪些键、从哪个前缀读。

    进程内插件用自己的代码 `config.register_scope(...)` 声明,核心导入它之后才知道
    它要什么;进程外插件没有代码可导入,声明只能落在清单里。两边要的东西是同一组
    事实(字段名、前缀、必填与否),所以形状也照抄一份。
    """

    name: str
    prefix: str = ""
    required: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()


SCHEDULE_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


@dataclass(frozen=True)
class ScheduleDecl:
    """清单里的一条周期声明:到点跑哪个能力。

    周期写成 `every`(如 "6h"),不收 cron:cron 的 * 与步长读不出"多久一次",
    也读不出"会不会漏"。核心里只保留秒数,换算成调度器认的表达式是调度层的事。
    """

    capability: str
    every_s: int


@dataclass(frozen=True)
class SourceDecl:
    """一个来源的声明:它是谁、产出什么、触发词是什么。

    与效果声明同形——声明在清单,执行在插件,核心在加载期解释。声明权在清单的
    理由是控制台:对面进程没起来时,页面也要讲得清它是什么。

    同名实例属性(`source` / `mentions` / `produces`)不再各说一套:清单写了就以
    清单为准,实例属性只在清单没写时兜底。两处都写且不一致时加载期拒绝——两处
    声明就是两处会漂移。
    """

    name: str
    label: str = ""
    produces: str = "event"  # event | signal
    mentions: tuple[str, ...] = ()
    config_hint: str = ""

    @property
    def display_label(self) -> str:
        """页面上给人看的名字。没写就用来源名,不编一个更好看的。"""
        return self.label or self.name


SOURCE_PRODUCES = ("event", "signal")
SOURCE_KEYS = frozenset({"name", "label", "produces", "mentions", "config_hint"})

@dataclass(frozen=True)
class SandboxDecl:
    """一个执行面的声明:这个插件提供哪个沙箱。

    与 `SourceDecl` 同形——声明在清单,执行在插件,核心在加载期解释。`name` 就是
    配置里 `SANDBOX=<name>` 写的那个词;同名只能有一个提供者,不猜。
    """

    name: str
    label: str = ""
    config_hint: str = ""

    @property
    def display_label(self) -> str:
        """页面上给人看的名字。没写就用沙箱名,不编一个更好看的。"""
        return self.label or self.name

# 沙箱提供者的声明,与 `source` 同形:一个插件宣布"我是哪个名字的执行面",
# 核心按 `SANDBOX` 里的名字找它。名字词法与来源名共用一份正则(两处不一致时,
# 同一个名字会先在清单里通过、再到解析那一步被拒)。
SANDBOX_KEYS = frozenset({"name", "label", "config_hint"})
# 清单能声明的顶层键。不在这里的一律拒绝——静默忽略比报错贵得多。
MANIFEST_KEYS = frozenset(
    {
        "apiVersion",
        "name",
        "version",
        "type",
        "description",
        "class_name",
        "endpoint",
        "binding",
        "bindings",
        "tenant",
        "default_enabled",
        "deployments",
        "triggers",
        "capabilities",
        "capabilities_priority",
        "tasks",
        "hooks",
        "ui",
        "effects",
        "scopes",
        "data",
        "requires",
        "permission_ceiling",
        "permissions",
        "children",
        "exports",
        "setup",
        "workflows",
        "source",
        "sandbox",
    }
)


@dataclass
class HookSubscription:
    """对某扩展点的一次订阅。"""

    point: str
    mode: str = "observe"  # observe | transform | veto
    priority: int = 0
    failure_mode: str = "fail_open"  # fail_open | fail_closed
    handler: str = "handle_hook"  # 插件实例上的方法名


@dataclass
class UiPage:
    """插件经 iframe 沙箱提供的完整页面(静态资产由 engine 服务)。"""

    title: str
    entry: str = "index.html"

    def to_dict(self) -> dict[str, Any]:
        return {"title": self.title, "entry": self.entry}


# 插件要读哪些库数据。三级,按"泄露后果"分,不按表分:
# - read:own —— 本租户只读,走核心给的视图,不碰基表;
# - write:own —— 本租户内写,只到插件自己的命名空间;
# - host —— 跨租户。只有核心能发,第三方插件声明它就是加载期错误。
DATA_SCOPES = ("read:own", "write:own", "host")
# 本仓库内置插件的导入根。外部插件(root 里的单级目录)不是 builtin。
BUILTIN_PACKAGE_PREFIX = "plugins.builtin."

UI_WIDGET_KINDS = ("metric", "list", "dock")
UI_VARIANTS = ("default", "green", "yellow", "red")
PERMISSION_GROUPS = ("data", "effects", "network", "credentials", "runtime")
SEMVER = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


@dataclass
class UiWidget:
    """声明式 UI 卡片——由核心前端按 schema 渲染,插件不注入代码。"""

    slot: str
    kind: str = "metric"  # metric | list
    span: int = 1  # 1..4(BentoGrid 列跨度)
    title: str = ""
    metrics: list[dict[str, Any]] = field(default_factory=list)  # {label,value,sub?,variant?}
    items: list[dict[str, Any]] = field(default_factory=list)  # {text}
    source: dict[str, Any] | None = None  # {capability: *.read, args: {...}}

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "kind": self.kind,
            "span": self.span,
            "title": self.title,
            "metrics": self.metrics,
            "items": self.items,
            "source": self.source,
        }


@dataclass(frozen=True)
class BindingDecl:
    """一个下游目标的固定参数与必须由意图补足的参数。"""

    constants: dict[str, Any] = field(default_factory=dict)
    required: tuple[str, ...] = ()


@dataclass(frozen=True)
class BundleChild:
    """一个不可变子插件引用。"""
    id: str
    release: str
    digest: str
    required: bool = True


@dataclass
class Manifest:
    name: str
    version: str
    type: PluginType
    description: str
    api_version: int = 2
    # 进程内插件的类名。进程外插件(endpoint 非空)不导入代码,可以省掉。
    class_name: str = ""
    # 进程外插件的 gRPC 地址(host:port)。声明留在清单里:控制台在进程没连上时
    # 也能说明它是什么,加载期就能校验,两边走同一条注册路径。
    endpoint: str = ""
    # 实例服务哪个下游目标 / 哪个租户。进程内插件通常用实例属性声明,
    # 进程外插件没有实例属性可读,声明只能落在清单里。
    binding: str = ""
    bindings: dict[str, BindingDecl] = field(default_factory=dict)
    tenant: str = ""
    default_enabled: bool = True  # 部署未显式选择时是否加载;false 表示备选项
    # 这个插件属于哪种部署档位(saas / self-hosted)。空 = 哪一档都装,
    # 非空时不在列表里的档位不加载,而不是加载后再靠权限挡住。
    deployments: tuple[str, ...] = ()
    triggers: list[dict[str, Any]] = field(default_factory=list)  # 原样保留,索引见下
    schedules: tuple[ScheduleDecl, ...] = ()  # triggers 里 type: schedule 的解析结果
    capabilities: list[str] = field(default_factory=list)
    hooks_offered: list[str] = field(default_factory=list)
    hooks_subscribed: list[HookSubscription] = field(default_factory=list)
    capabilities_priority: dict[str, int] = field(default_factory=dict)
    tasks: dict[str, str] = field(default_factory=dict)  # capability -> execute_task 任务名
    ui_widgets: list[UiWidget] = field(default_factory=list)
    ui_pages: list[UiPage] = field(default_factory=list)
    effects: dict[str, EffectDecl] = field(default_factory=dict)
    # 插件要的配置块。进程内插件在代码里注册;进程外插件只能在清单里说,
    # 核心据此把 scope 注册进配置表并把值推下去。
    scopes: dict[str, ScopeDecl] = field(default_factory=dict)
    # 插件要的库数据级别(`data.scopes`)。空 = 不读库。
    data_scopes: tuple[str, ...] = ()
    requires_core: str = ""
    permission_ceiling: dict[str, tuple[str, ...]] = field(default_factory=dict)
    permissions: dict[str, tuple[str, ...]] = field(default_factory=dict)
    children: tuple[BundleChild, ...] = ()
    exports: dict[str, tuple[str, ...]] = field(default_factory=dict)
    setup: dict[str, Any] = field(default_factory=dict)
    workflows: dict[str, Any] = field(default_factory=dict)
    # 这块清单声明自己是一个来源:`/webhook/<name>` 按它分发。
    source: SourceDecl | None = None
    # 这块清单声明自己是一个沙箱:`SANDBOX=<name>` 按它解析。
    sandbox: SandboxDecl | None = None

    @property
    def release(self) -> str:
        return f"{self.name}@{self.version}"

    @property
    def event_subscriptions(self) -> list[str]:
        """triggers 中声明的事件订阅(event 类型)。"""
        return [
            event
            for trigger in self.triggers
            if trigger.get("type") == "event"
            for event in trigger.get("events", [])
        ]

    def is_builtin(self, module_name: str) -> bool:
        """是不是本仓库自带的插件。

        判据是模块名,不是目录:builtin 走 `plugins.builtin.<类别>.<目录>.plugin`,
        外部根 (`PLUGINS_EXTRA_DIRS`) 走 `<包>.plugin`。进程外插件没有模块名可判,
        它本来就不在核心进程里跑,权限由 `endpoint` 那一条单独收口。
        """
        return not module_name or module_name.startswith(BUILTIN_PACKAGE_PREFIX)

    @classmethod
    def from_yaml(cls, path: Path) -> "Manifest":
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ManifestError(f"{path}: 清单必须是 YAML 映射")
        unknown = sorted(str(key) for key in raw if str(key) not in MANIFEST_KEYS)
        if unknown:
            raise ManifestError(
                f"{path}: 清单里有核心不认识的顶层键:{', '.join(unknown)}。"
                "写错的声明会被静默丢掉,插件装得上却不起作用,所以在加载期就拒"
            )

        for key in ("name", "version", "type", "description"):
            if not raw.get(key):
                raise ManifestError(f"{path}: 缺少必填字段 {key}")
        api_raw = str(raw.get("apiVersion") or "v2")
        if api_raw not in ("v2", "v3"):
            raise ManifestError(f"{path}: 不支持的 apiVersion {api_raw}")
        api_version = int(api_raw[1:])
        is_bundle = raw["type"] == "bundle"
        class_name = str(raw.get("class_name") or "").strip()
        endpoint = str(raw.get("endpoint") or "").strip()
        if is_bundle and (class_name or endpoint):
            raise ManifestError(f"{path}: Bundle 只组合子插件,不能声明 class_name/endpoint")
        if not is_bundle and not class_name and not endpoint:
            raise ManifestError(f"{path}: 缺少必填字段 class_name(或进程外插件的 endpoint)")
        if class_name and endpoint:
            raise ManifestError(f"{path}: class_name 与 endpoint 只能给一个")
        if not is_bundle and any(key in raw for key in ("children", "permission_ceiling")):
            raise ManifestError(f"{path}: children/permission_ceiling 只用于 Bundle")
        try:
            plugin_type = PluginType(raw["type"])
        except ValueError:
            raise ManifestError(f"{path}: 非法插件类型 {raw['type']}") from None

        hooks_raw = raw.get("hooks") or {}
        subscriptions: list[HookSubscription] = []
        for sub in hooks_raw.get("subscribe", []):
            if sub.get("mode", "observe") not in HOOK_MODES:
                raise ManifestError(f"{path}: 非法 hook mode {sub.get('mode')}")
            if sub.get("failure_mode", "fail_open") not in HOOK_FAILURE_MODES:
                raise ManifestError(
                    f"{path}: 非法 hook failure_mode {sub.get('failure_mode')}"
                )
            if not sub.get("point"):
                raise ManifestError(f"{path}: hook 订阅缺少 point")
            subscriptions.append(
                HookSubscription(
                    point=sub["point"],
                    mode=sub.get("mode", "observe"),
                    priority=int(sub.get("priority", 0)),
                    failure_mode=sub.get("failure_mode", "fail_open"),
                    handler=sub.get("handler", "handle_hook"),
                )
            )
        for point in hooks_raw.get("offered", []):
            if not point:
                raise ManifestError(f"{path}: hooks.offered 含空扩展点")

        ui_raw = raw.get("ui") or {}
        widgets: list[UiWidget] = []
        for w in ui_raw.get("widgets", []):
            if not w.get("slot"):
                raise ManifestError(f"{path}: ui.widget 缺少 slot")
            # 槽位由核心声明:写错的名字不会在页面上"什么都不显示",而是当场被拒。
            if not known_slot(str(w["slot"])):
                raise ManifestError(
                    f"{path}: ui.widget 的槽位 {w['slot']!r} 不存在;已知槽位:{slot_hint()}"
                )
            if w.get("kind", "metric") not in UI_WIDGET_KINDS:
                raise ManifestError(f"{path}: 非法 widget kind {w.get('kind')}")
            span = int(w.get("span", 1))
            if not 1 <= span <= 4:
                raise ManifestError(f"{path}: widget span 超出 1-4: {span}")
            for metric in w.get("metrics", []):
                variant = metric.get("variant", "default")
                if variant not in UI_VARIANTS:
                    raise ManifestError(f"{path}: 非法 widget variant {variant}")
            source = w.get("source")
            if source is not None:
                if not isinstance(source, dict) or not source.get("capability"):
                    raise ManifestError(f"{path}: widget.source 必须声明 capability")
                capability = str(source["capability"])
                if not capability.endswith(".read"):
                    raise ManifestError(f"{path}: widget.source 只允许 .read 能力:{capability}")
                if capability not in list(raw.get("capabilities") or []):
                    raise ManifestError(f"{path}: widget.source 能力不在本插件 capabilities 里:{capability}")
                if not isinstance(source.get("args") or {}, dict):
                    raise ManifestError(f"{path}: widget.source.args 必须是映射")
                source = {"capability": capability, "args": dict(source.get("args") or {})}
            widgets.append(
                UiWidget(
                    slot=w["slot"],
                    kind=w.get("kind", "metric"),
                    span=span,
                    title=w.get("title", ""),
                    metrics=list(w.get("metrics") or []),
                    items=list(w.get("items") or []),
                    source=source,
                )
            )
        pages_raw = ui_raw.get("pages") or []
        pages: list[UiPage] = []
        for p in pages_raw:
            if not p.get("title"):
                raise ManifestError(f"{path}: ui.page 缺少 title")
            entry = p.get("entry", "index.html")
            # 路径安全:禁绝对路径、.. 段与反斜杠,防 iframe 资产穿越
            if (
                not entry
                or "\\" in entry
                or entry.startswith("/")
                or any(seg == ".." for seg in entry.split("/"))
            ):
                raise ManifestError(f"{path}: 非法 ui.page entry {entry!r}")
            pages.append(UiPage(title=p["title"], entry=entry))

        effects = _parse_effects(path, raw.get("effects") or {})
        scopes = _parse_scopes(path, raw.get("scopes") or {})
        source = _parse_source(path, raw.get("source"), list(raw.get("capabilities") or []))
        sandbox = _parse_sandbox(path, raw.get("sandbox"), list(raw.get("capabilities") or []))
        data_scopes = _parse_data_scopes(path, raw.get("data") or {})
        schedules = _parse_schedules(
            path, list(raw.get("triggers") or []), list(raw.get("capabilities") or [])
        )
        requires = raw.get("requires") or {}
        if not isinstance(requires, dict):
            raise ManifestError(f"{path}: requires 必须是映射")
        setup = raw.get("setup") or {}
        if not isinstance(setup, dict):
            raise ManifestError(f"{path}: setup 必须是映射")
        children = _parse_children(path, raw.get("children") or [])
        ceiling = _parse_string_groups(path, raw.get("permission_ceiling"), "permission_ceiling")
        permissions = _parse_string_groups(path, raw.get("permissions"), "permissions")
        exports = _parse_string_groups(path, raw.get("exports"), "exports")
        if is_bundle and (
            raw.get("capabilities") or raw.get("effects") or raw.get("data") or permissions
            or raw.get("tasks") or raw.get("hooks") or raw.get("triggers")
        ):
            raise ManifestError(f"{path}: Bundle 不直接持有能力、Effect、数据或运行时权限")
        if is_bundle and not children:
            raise ManifestError(f"{path}: Bundle 至少需要一个子引用")
        if not is_bundle and exports:
            raise ManifestError(f"{path}: exports 只用于 Bundle")
        if api_version == 3:
            if not SEMVER.fullmatch(str(raw["version"])):
                raise ManifestError(f"{path}: v3 version 必须是精确 SemVer")
            if not requires.get("core"):
                raise ManifestError(f"{path}: v3 必须声明 requires.core")
        for field_name, groups in (("permission_ceiling", ceiling), ("permissions", permissions)):
            unknown = sorted(set(groups) - set(PERMISSION_GROUPS))
            if unknown:
                raise ManifestError(f"{path}: {field_name} 含未知权限类别:{', '.join(unknown)}")

        return cls(
            name=raw["name"],
            version=str(raw["version"]),
            type=plugin_type,
            description=raw["description"],
            api_version=api_version,
            class_name=class_name,
            endpoint=endpoint,
            binding=str(raw.get("binding") or "").strip(),
            bindings=_parse_bindings(path, raw.get("bindings")),
            tenant=str(raw.get("tenant") or "").strip(),
            default_enabled=bool(raw.get("default_enabled", True)),
        deployments=tuple(str(item).strip() for item in (raw.get("deployments") or []) if str(item).strip()),
            triggers=list(raw.get("triggers") or []),
            schedules=schedules,
            capabilities=list(raw.get("capabilities") or []),
            hooks_offered=list(hooks_raw.get("offered") or []),
            hooks_subscribed=subscriptions,
            capabilities_priority={
                str(k): int(v) for k, v in (raw.get("capabilities_priority") or {}).items()
            },
            tasks={str(k): str(v) for k, v in (raw.get("tasks") or {}).items()},
            ui_widgets=widgets,
            ui_pages=pages,
            effects=effects,
            scopes=scopes,
            data_scopes=data_scopes,
            requires_core=str(requires.get("core") or ""),
            permission_ceiling=ceiling,
            permissions=permissions,
            children=children,
            exports=exports,
            setup=setup,
            workflows=raw.get("workflows") or {},
            source=source,
            sandbox=sandbox,
        )


def _parse_string_groups(path: Path, raw: Any, field_name: str) -> dict[str, tuple[str, ...]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ManifestError(f"{path}: {field_name} 必须是映射")
    out: dict[str, tuple[str, ...]] = {}
    for group, values in raw.items():
        if not isinstance(values, list) or not all(
            isinstance(value, str) and value.strip() for value in values
        ):
            raise ManifestError(f"{path}: {field_name}.{group} 必须是非空字符串列表")
        out[str(group)] = tuple(dict.fromkeys(value.strip() for value in values))
    return out


def _parse_children(path: Path, raw: Any) -> tuple[BundleChild, ...]:
    if not isinstance(raw, list):
        raise ManifestError(f"{path}: children 必须是列表")
    out: list[BundleChild] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ManifestError(f"{path}: children 项必须是映射")
        child_id = str(item.get("id") or "").strip()
        release = str(item.get("release") or "").strip()
        digest = str(item.get("digest") or "").strip()
        required = item.get("required")
        if not child_id or not release or not digest:
            raise ManifestError(f"{path}: child 必须声明 id/release/digest")
        if "@" not in release or not SEMVER.fullmatch(release.rsplit("@", 1)[1]):
            raise ManifestError(f"{path}: child {child_id} 的 release 必须是 name@精确版本")
        if not DIGEST.fullmatch(digest):
            raise ManifestError(f"{path}: child {child_id} 的 digest 必须是 sha256:<64 位十六进制>")
        if child_id in seen:
            raise ManifestError(f"{path}: 重复的 child id {child_id}")
        if not isinstance(required, bool):
            raise ManifestError(f"{path}: child {child_id} 必须显式声明 required: true/false")
        seen.add(child_id)
        out.append(BundleChild(id=child_id, release=release, digest=digest, required=required))
    return tuple(out)


def _parse_bindings(path: Path, raw: Any) -> dict[str, BindingDecl]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ManifestError(f"{path}: bindings 必须是映射")
    out: dict[str, BindingDecl] = {}
    for binding, declaration in raw.items():
        name = str(binding).strip()
        if not name or not isinstance(declaration, dict):
            raise ManifestError(f"{path}: bindings.<name> 必须有映射声明")
        if set(declaration) - {"constants", "required"}:
            raise ManifestError(f"{path}: bindings.{name} 只允许 constants/required")
        constants = declaration.get("constants") or {}
        required = declaration.get("required") or []
        if not isinstance(constants, dict) or any(
            not isinstance(key, str) or not key.strip() for key in constants
        ):
            raise ManifestError(f"{path}: bindings.{name}.constants 必须是以非空字符串为键的映射")
        if (
            not isinstance(required, list)
            or any(not isinstance(item, str) or not item.strip() for item in required)
            or len(set(required)) != len(required)
        ):
            raise ManifestError(f"{path}: bindings.{name}.required 必须是不重复的非空字符串列表")
        out[name] = BindingDecl(
            constants={key.strip(): value for key, value in constants.items()},
            required=tuple(item.strip() for item in required),
        )
    return out


def _parse_every(path: Path, value: Any) -> int:
    """周期转秒数。写不清的周期在加载期就拒,不让它拖到调度器第一次点火。"""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ManifestError(f"{path}: schedule.every 必须是秒数或带单位的时长: {value!r}")

    if isinstance(value, int):
        seconds = value
    else:
        text = value.strip().lower()
        unit = text[-1:] if text else ""
        if unit in SCHEDULE_UNITS:
            number, factor = text[:-1], SCHEDULE_UNITS[unit]
        else:
            number, factor = text, 1
        try:
            seconds = int(float(number) * factor)
        except ValueError:
            raise ManifestError(f"{path}: schedule.every 读不出时长: {value!r}") from None

    if seconds <= 0:
        raise ManifestError(f"{path}: schedule.every 必须大于 0: {value!r}")
    return seconds


def _parse_schedules(
    path: Path, triggers: list[Any], capabilities: list[str]
) -> tuple[ScheduleDecl, ...]:
    """`triggers: [{type: schedule, every: 6h, capability: scan.dependencies}]`。

    周期必须整除所在档位(分钟 / 小时 / 天):不整除的"每 45 分钟"在
    任何按整点对齐的调度器上都会走成 45 分钟、15 分钟、45 分钟。与其跑出一个
    看着像均匀的假象,不如在加载期说清楚。
    """
    out: list[ScheduleDecl] = []
    for trigger in triggers:
        if not isinstance(trigger, dict) or trigger.get("type") != "schedule":
            continue

        capability = str(trigger.get("capability") or "").strip()
        if not capability:
            raise ManifestError(f"{path}: schedule 触发缺少 capability")
        if capability not in capabilities:
            raise ManifestError(
                f"{path}: schedule 声明了能力 {capability},但它不在 capabilities 里"
            )

        seconds = _parse_every(path, trigger.get("every"))
        if seconds < 60:
            fits = 60 % seconds == 0
        elif seconds < 3600:
            fits = seconds % 60 == 0 and 3600 % seconds == 0
        elif seconds == 86400:
            fits = True
        else:
            fits = seconds % 3600 == 0 and 86400 % seconds == 0
        if not fits:
            raise ManifestError(
                f"{path}: schedule.every={seconds}s 不整除分钟/小时/天,"
                "排出来的周期会忽长忽短;改成能整除的时长"
            )

        out.append(ScheduleDecl(capability=capability, every_s=seconds))
    return tuple(out)


def _parse_sandbox(path: Path, raw: Any, capabilities: list[str]) -> "SandboxDecl | None":
    """解析 `sandbox` 块,并把"声明了 sandbox.provide 却没有沙箱 / 反过来"判掉。

    判据与 `source` 那一条同一条理由:装上却跑不起来,比没装更费解——页面上它
    明明是启用的。名字词法共用 `SOURCE_NAME`,两处不一致时同一个名字会先在
    清单里通过、再到 `SANDBOX=...` 那一步被拒。
    """
    has_provide = "sandbox.provide" in capabilities
    if raw is None:
        if has_provide:
            raise ManifestError(
                f"{path}: 声明了 sandbox.provide 却没有 sandbox 块。"
                "只声明能力的话,核心不知道 SANDBOX=<哪个名字> 该交给它——"
                "装上却跑不起来,比没装更费解"
            )
        return None
    if not isinstance(raw, dict):
        raise ManifestError(f"{path}: sandbox 必须是映射")
    unknown = sorted(str(key) for key in raw if str(key) not in SANDBOX_KEYS)
    if unknown:
        raise ManifestError(
            f"{path}: sandbox 块里有不认识的键:{', '.join(unknown)};"
            f"可选:{', '.join(sorted(SANDBOX_KEYS))}"
        )
    if not has_provide:
        raise ManifestError(
            f"{path}: 声明了 sandbox 块却没有 sandbox.provide 能力;"
            "没有这个能力,核心解析不到它,配置里写了这个名字也跑不起来"
        )

    name = str(raw.get("name") or "").strip()
    if not name:
        raise ManifestError(f"{path}: sandbox 缺少 name")
    if not SOURCE_NAME_FULL.match(name):
        raise ManifestError(
            f"{path}: sandbox.name 不合规:{name!r}(小写字母、数字与 . _ -,最长 64)"
        )
    return SandboxDecl(
        name=name,
        label=str(raw.get("label") or "").strip(),
        config_hint=str(raw.get("config_hint") or "").strip(),
    )


def check_sandbox_conflict(manifest: Manifest, others: list[Manifest]) -> None:
    """同一个沙箱名只能有一个声明方。与来源名同一条判据。"""
    if manifest.sandbox is None:
        return
    for other in others:
        if other.name == manifest.name or other.sandbox is None:
            continue
        if other.sandbox.name == manifest.sandbox.name:
            raise ManifestError(
                f"{manifest.name}: 沙箱名 {manifest.sandbox.name!r} 已被 {other.name} 声明;"
                "一个沙箱只能有一个提供者"
            )


def check_sandbox_agreement(label: str, manifest: Manifest, instance: Any) -> None:
    """清单与实例属性不许同时说两种话。与 `check_source_agreement` 同一条理由。"""
    if manifest.sandbox is None:
        return
    decl = manifest.sandbox
    actual = getattr(instance, "name", "") or ""
    if actual and str(actual) != decl.name:
        raise ManifestError(
            f"{label}: sandbox.name 是 {decl.name!r},但插件的 name 属性说 {actual!r};"
            "两处声明会漂移,只留一处"
        )


def _parse_source(path: Path, raw: Any, capabilities: list[str]) -> "SourceDecl | None":
    """解析 `source` 块,并把"声明了 webhook.receive 却没有来源 / 反过来"判掉。

    两条判据说的都是同一件事:装上了却接不上,比没装更费解——页面上它明明是启用的。
    """
    has_receive = "webhook.receive" in capabilities
    if raw is None:
        if has_receive:
            raise ManifestError(
                f"{path}: 声明了 webhook.receive 却没有 source 块。"
                "只声明能力的话,核心不知道 /webhook/<哪个来源> 该交给它——"
                "装上却接不上,比没装更费解"
            )
        return None
    if not isinstance(raw, dict):
        raise ManifestError(f"{path}: source 必须是映射")
    unknown = sorted(str(key) for key in raw if str(key) not in SOURCE_KEYS)
    if unknown:
        raise ManifestError(
            f"{path}: source 块里有不认识的键:{', '.join(unknown)};"
            f"可选:{', '.join(sorted(SOURCE_KEYS))}"
        )
    if not has_receive:
        raise ManifestError(
            f"{path}: 声明了 source 块却没有 webhook.receive 能力;"
            "没有这个能力,核心里取不到它,投递也就没有地方去"
        )

    name = str(raw.get("name") or "").strip()
    if not name:
        raise ManifestError(f"{path}: source 缺少 name")
    if not SOURCE_NAME_FULL.match(name):
        raise ManifestError(
            f"{path}: source.name 不合规:{name!r}(小写字母、数字与 . _ -,最长 64)"
        )

    produces = str(raw.get("produces") or "event").strip()
    if produces not in SOURCE_PRODUCES:
        raise ManifestError(
            f"{path}: source.produces 只能是 {' / '.join(SOURCE_PRODUCES)},{produces!r} 不认识"
        )

    mentions_raw = raw.get("mentions")
    if mentions_raw is None:
        mentions: tuple[str, ...] = ()
    elif not isinstance(mentions_raw, list) or not all(
        isinstance(item, str) and item.strip() for item in mentions_raw
    ):
        raise ManifestError(f"{path}: source.mentions 必须是非空字符串列表")
    else:
        mentions = tuple(dict.fromkeys(item.strip().lower() for item in mentions_raw))

    return SourceDecl(
        name=name,
        label=str(raw.get("label") or "").strip(),
        produces=produces,
        mentions=mentions,
        config_hint=str(raw.get("config_hint") or "").strip(),
    )


def check_source_conflict(manifest: Manifest, others: list[Manifest]) -> None:
    """同一个来源名只能有一个声明方。

    运行期 `webhook_adapter()` 也会拒"拒绝猜一个",但那时投递已经到了门口;
    发现阶段就该让人看到冲突,而不是等第一条投递进来才炸。
    """
    if manifest.source is None:
        return
    for other in others:
        if other.name == manifest.name or other.source is None:
            continue
        if other.source.name == manifest.source.name:
            raise ManifestError(
                f"{manifest.name}: 来源名 {manifest.source.name!r} 已被 {other.name} 声明;"
                "一个来源只能有一个适配器"
            )


def check_source_agreement(label: str, manifest: Manifest, instance: Any) -> None:
    """清单与实例属性不许同时说两种话。

    清单是唯一声明源,实例属性只在清单没写时兜底。两边都写且不一致时——同一个
    来源名、同一组触发词、同一种产出——只能有一个是真的,而核心不该替人裁决。
    """
    if manifest.source is None:
        return
    decl = manifest.source
    actual = getattr(instance, "source", "") or ""
    if actual and str(actual) != decl.name:
        raise ManifestError(
            f"{label}: source.name 是 {decl.name!r},但插件的 source 属性说 {actual!r};"
            "两处声明会漂移,只留一处"
        )
    declared_mentions = getattr(instance, "mentions", None)
    if declared_mentions is not None and decl.mentions:
        normalized = tuple(
            dict.fromkeys(str(item).strip().lower() for item in declared_mentions if str(item).strip())
        )
        if normalized != decl.mentions:
            raise ManifestError(
                f"{label}: source.mentions 是 {list(decl.mentions)},"
                f"但插件的 mentions 属性说 {list(normalized)};只留一处"
            )
    produces = getattr(instance, "produces", "") or ""
    if produces and str(produces) != decl.produces:
        raise ManifestError(
            f"{label}: source.produces 是 {decl.produces!r},"
            f"但插件的 produces 属性说 {produces!r};只留一处"
        )


def _parse_scopes(path: Path, raw: Any) -> dict[str, ScopeDecl]:
    """解析 scopes 块。形状不对即拒绝注册——写错的声明只会在第一次推配置时才炸。"""
    if not isinstance(raw, dict):
        raise ManifestError(f"{path}: scopes 必须是映射(scope 名 -> 字段声明)")

    out: dict[str, ScopeDecl] = {}
    for name, spec in raw.items():
        scope_name = str(name or "").strip()
        if not scope_name:
            raise ManifestError(f"{path}: scope 名不能为空")
        if not isinstance(spec, dict):
            raise ManifestError(f"{path}: scope {scope_name} 必须是映射")
        required = spec.get("required") or []
        optional = spec.get("optional") or []
        for group, keys in (("required", required), ("optional", optional)):
            if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
                raise ManifestError(f"{path}: scope {scope_name} 的 {group} 必须是字符串列表")
        overlap = sorted(set(required) & set(optional))
        if overlap:
            raise ManifestError(
                f"{path}: scope {scope_name} 的 {', '.join(overlap)} 同时在 required "
                "与 optional 里:必填与可选只能挑一个"
            )
        out[scope_name] = ScopeDecl(
            name=scope_name,
            prefix=str(spec.get("prefix") or ""),
            required=tuple(required),
            optional=tuple(optional),
        )
    return out


def _parse_data_scopes(path: Path, raw: Any) -> tuple[str, ...]:
    """解析 `data: {scopes: [...]}`。写错的名字在加载期就拒,不留到第一次查询。

    `host`(跨租户)在清单里写得出、但在注册时按"是不是内置插件"再判一次——
    那一条要看模块名,清单解析这一步还看不到。
    """
    if not isinstance(raw, dict):
        raise ManifestError(f"{path}: data 必须是映射")
    scopes = raw.get("scopes") or []
    if not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes):
        raise ManifestError(f"{path}: data.scopes 必须是字符串列表")
    cleaned: list[str] = []
    for scope in scopes:
        name = scope.strip()
        if name not in DATA_SCOPES:
            raise ManifestError(
                f"{path}: 未知的 data.scopes 项 {name!r};可选:{'、'.join(DATA_SCOPES)}"
            )
        if name not in cleaned:
            cleaned.append(name)
    return tuple(cleaned)


def check_data_scopes(path: Path, manifest: "Manifest", *, builtin: bool, external: bool) -> None:
    """容器外的插件不许读库;`host` 只发给内置插件。

    两条都是"结构强制"里的第一条:代码跑在核心进程里、手里又有全库连接,
    分级就只剩下一句口号。这里拒掉的是声明,不是行为——声明被拒,插件装不上,
    能力也就解析不到。
    """
    if not manifest.data_scopes:
        return
    if external:
        raise ManifestError(
            f"{path}: 外部插件不能声明 data.scopes({', '.join(manifest.data_scopes)})。"
            "容器外的插件读库等于读整台机器;要读数据就走能力通道,由核心代查"
        )
    if "host" in manifest.data_scopes and not builtin:
        raise ManifestError(
            f"{path}: data.scopes 里的 host(跨租户)只发给本仓库内置插件"
        )


def _parse_effects(path: Path, raw: Any) -> dict[str, EffectDecl]:
    """解析 effects 块。形状不对即拒绝注册。"""
    if not isinstance(raw, dict):
        raise ManifestError(f"{path}: effects 必须是映射")

    out: dict[str, EffectDecl] = {}
    for capability, spec in raw.items():
        if not isinstance(spec, dict):
            raise ManifestError(f"{path}: effect {capability} 必须是映射")

        execute = spec.get("execute") or {}
        undo = spec.get("undo") or {}
        window = spec.get("window") or {}
        verify = spec.get("verify") or []

        if not execute.get("task"):
            raise ManifestError(f"{path}: effect {capability} 缺少 execute.task")
        if not undo.get("task"):
            raise ManifestError(f"{path}: effect {capability} 缺少 undo.task")
        if undo.get("kind", "retained") not in EFFECT_UNDO_KINDS:
            raise ManifestError(f"{path}: effect {capability} 的 undo.kind 非法")
        if not window.get("read"):
            raise ManifestError(f"{path}: effect {capability} 缺少 window.read")
        if not isinstance(verify, list) or not verify:
            raise ManifestError(f"{path}: effect {capability} 至少要有一条 verify")
        for rule in verify:
            if not isinstance(rule, dict) or not rule.get("query") or "expect" not in rule:
                raise ManifestError(
                    f"{path}: effect {capability} 的 verify 必须是 {{query, expect}}"
                )
        args = execute.get("args") or []
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise ManifestError(
                f"{path}: effect {capability} 的 execute.args 必须是字符串列表"
            )

        out[capability] = EffectDecl(
            capability=capability,
            execute_task=execute["task"],
            undo_task=undo["task"],
            undo_kind=undo.get("kind", "retained"),
            window_read=window["read"],
            verify=tuple(verify),
            label=spec.get("label", ""),
            execute_args=tuple(args),
        )
    return out
