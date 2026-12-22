# engine/api/schemas.py
"""控制台 API 的响应契约。

这里是 **唯一** 的接口形状定义:
- FastAPI 用它们生成 OpenAPI(/openapi.json);
- 前端用生成的 openapi.json 生成 TypeScript 类型与调用点;
- 两边都不再手抄字段名。
改这里的字段等于改接口,必须同步跑 `python scripts/dump_openapi.py`,
否则前端的 `pnpm gen:api` 拿到的是旧形状。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# failed = 确定没动(可重试);unknown = 不知道动没动(要人核);irreversible = 确实动了且撤不回来。
Verdict = Literal[
    "pending", "kept", "rolled_back", "blocked", "vetoed", "failed", "unknown", "irreversible"
]


class HealthDTO(BaseModel):
    # healthy | unhealthy。库不通时是 unhealthy —— 探针不说实话比没有探针更糟。
    status: str
    version: str
    # 探针问到的那一项:ok | unreachable
    database: str = "ok"
    # 不健康时的一句人话(哪一步不通);健康时为空
    detail: str = ""


# ---------------------------------------------------------------------------
# 仓库 / 设置 / 执行记录
# ---------------------------------------------------------------------------


class RepoDTO(BaseModel):
    id: str
    name: str
    icon: str
    status: str
    issueCount: int
    activeAgents: int
    lastSyncAt: str
    # 这个仓库来自哪个平台(github / cnb / gitlab …):同名仓库在不同平台上不是同一个
    source: str = "github"
    # 它在这棵树上的名字,也是范围闸里的那一档(`来源-仓库全名`,`/` 也是 `-`)
    slug: str = ""
    # 所属项目。空串 = 还没归到任何项目
    project: str = ""
    projectName: str = ""


class RepoSourceDTO(BaseModel):
    """这个部署能接的来源。

    清单由装着的适配器答(`registry.webhook_adapters()`):加一个新平台是装一个
    插件的事,核心里没有一张写死 github / cnb / gitlab 的表。
    """

    source: str
    label: str = ""


class RepoSyncDTO(BaseModel):
    """读一次仓库已有议题的结果。

    `listed=False` 是"这个来源列不出来",不是失败:适配器没声明 `list_issues`、
    或者本次读取被来源拒了,原因在 `reason` 里。别把它读成"这个仓库没有议题"。
    """

    listed: bool = False
    added: int = 0
    seen: int = 0
    truncated: bool = False
    reason: str = ""


class RepoConnectDTO(BaseModel):
    """接入的结果。`created=False` 表示这个仓库早就在这个工作区里了。

    `issue_sync` 是接进来那一刻顺带读的那一次:已经发生的议题补进板子,不等下一次
    投递。它是读,不是替人跑一次工作流。
    """

    slug: str
    source: str
    name: str
    created: bool = False
    issue_sync: RepoSyncDTO = RepoSyncDTO()


class ProjectDTO(BaseModel):
    """一个项目 —— 仓库上面那一级。

    项目是资源也是范围:项目级的可见性、默认动作、凭据都摆在这里,而不是全堆在
    工作区级。它和仓库同一张表(`parent_id` 空的那一行),所以这里的 `slug` 就是
    行自己的 slug。
    """

    id: str
    slug: str
    name: str
    repos: int = 0
    issues: int = 0
    # workspace 谁看得见谁看见;restricted 的项目连同它下面的仓库不列给外人。
    # 它管"列不列出来",不替代权限判定 —— 见 docs/reference/runtime.md
    visibility: str = "workspace"


class ProjectListDTO(BaseModel):
    items: list[ProjectDTO] = []


class WorkspaceDTO(BaseModel):
    """一个工作区 = 一个租户。

    界面上"工作区"就是租户在控制台的名字。它是所有数据的边界:议题、变更账本、
    配置、密钥、成员都落在它里面,跨工作区不共享一条账。
    """

    slug: str
    name: str
    repos: int = 0
    sources: list[str] = []


class WorkspaceListDTO(BaseModel):
    items: list[WorkspaceDTO] = []
    current: str = ""


class BootstrapInstanceDTO(BaseModel):
    status: str
    version: str


class BootstrapFeatureDTO(BaseModel):
    key: str
    label: str
    route: str


class BootstrapRecommendedActionDTO(BaseModel):
    key: str
    label: str
    route: str
    reason: str = ""


class BootstrapCurrentWorkspaceDTO(BaseModel):
    slug: str = ""
    resource_scopes: list[str] = []
    setup: dict[str, Any] | None = None
    setup_error: str = ""


class BootstrapDTO(BaseModel):
    actor: dict[str, Any]
    instance: BootstrapInstanceDTO
    workspaces: WorkspaceListDTO
    workspace: BootstrapCurrentWorkspaceDTO
    features: list[BootstrapFeatureDTO] = []
    recommended_action: BootstrapRecommendedActionDTO


class SettingsDTO(BaseModel):
    teamName: str
    memberCount: int
    adminCount: int
    plan: str
    planPrice: str
    issueQuota: str
    notificationChannels: list[str]
    ssoProvider: str


class MetricDTO(BaseModel):
    name: str
    labels: dict[str, str] = {}
    value: float


class PluginPageDTO(BaseModel):
    title: str = ""
    entry: str = ""


class PluginWidgetMetricDTO(BaseModel):
    """插件声明的指标条目。插件可以带额外键,一律放过。"""

    model_config = ConfigDict(extra="allow")

    label: str = ""
    value: str | int | float = ""
    sub: str | None = None
    variant: str | None = None


class PluginWidgetItemDTO(BaseModel):
    model_config = ConfigDict(extra="allow")

    text: str = ""


class PluginWidgetDTO(BaseModel):
    model_config = ConfigDict(extra="allow")

    slot: str
    kind: str
    span: int
    title: str
    metrics: list[PluginWidgetMetricDTO] = []
    items: list[PluginWidgetItemDTO] = []
    plugin: str | None = None
    source: dict[str, Any] | None = None
    source_state: str | None = None
    source_message: str | None = None
    stale: bool | None = None


class BundleNodeDTO(BaseModel):
    release: str
    name: str
    version: str
    kind: str
    digest: str
    child_id: str = ""
    required: bool = True
    permissions: dict[str, list[str]] = {}
    exports: dict[str, list[str]] = {}
    state: str
    error: str = ""
    children: list["BundleNodeDTO"] = []
    activations: list[str] = []


class BundlePlanDTO(BaseModel):
    root: BundleNodeDTO
    releases: list[str] = []
    activation_order: list[str] = []


class PluginBindingDTO(BaseModel):
    binding: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")


class PluginHealthCheckDTO(BaseModel):
    instance: str
    ok: bool
    error: str = ""


class PluginTestResultDTO(BaseModel):
    ok: bool
    checks: list[PluginHealthCheckDTO] = []


class PluginLogDTO(BaseModel):
    id: int
    actor_name: str = ""
    action: str
    target: str = ""
    detail: dict[str, Any] = {}
    created_at: str = ""


class PluginDetailDTO(BaseModel):
    plugin: PluginDTO
    scopes: list[dict[str, Any]] = []
    configuration_error: str = ""
    logs: list[PluginLogDTO] = []
    logs_error: str = ""
    bundle: BundlePlanDTO | None = None
    bundle_error: str = ""
    releases: list[str] = []


class BundleInstallDTO(BaseModel):
    release: str = Field(..., min_length=3, max_length=255)


class PluginLifecycleObjectDTO(BaseModel):
    kind: str
    plugin: str
    scope: str
    workspace: str = ""
    resource: str = ""
    state: str
    attributes: dict[str, Any] = {}
    updated_at: str = ""


class PluginLifecycleDTO(BaseModel):
    release: PluginLifecycleObjectDTO | None = None
    installation: PluginLifecycleObjectDTO | None = None
    activation: PluginLifecycleObjectDTO | None = None
    grant: PluginLifecycleObjectDTO | None = None
    bindings: list[PluginLifecycleObjectDTO] = []
    runtime: PluginLifecycleObjectDTO | None = None
    status: str
    blocking_issues: list[str] = []
    next_action: str = ""


class PluginDTO(BaseModel):
    """一个被发现过的插件。

    启停是两层,DTO 也分两层给:`platform_available` 是部署级(这个部署提供不提供),
    `tenant_enabled` 是租户级(调用者所在租户选没选它),`enabled` = 两者都真。
    一个开关表达不了两件事,所以这里不合并成一个布尔。
    """

    name: str
    version: str
    type: str
    description: str
    capabilities: list[str] = []
    widgets: list[PluginWidgetDTO] = []
    pages: list[PluginPageDTO] = []
    enabled: bool = False
    platform_available: bool = True
    tenant_enabled: bool = True
    instances: list[str] = []
    reason: str = ""
    error: str = ""
    lifecycle: PluginLifecycleDTO | None = None
    release: str | None = None
    activation_id: str | None = None


# ---------------------------------------------------------------------------
# 变更账本
# ---------------------------------------------------------------------------


class ChangeEffectDTO(BaseModel):
    model_config = ConfigDict(extra="allow")

    task: str = ""
    args: dict[str, Any] = {}
    undo_task: str = ""
    undo_kind: str = ""
    label: str = ""
    capability: str = ""


class ChangeIntentDTO(BaseModel):
    """意图。引擎只保证 summary 在,其余键由提供者自己加。"""

    model_config = ConfigDict(extra="allow")

    summary: str = ""


class ChangeRowDTO(BaseModel):
    """账本一行。字段与 ChangeUnit.to_dict() 对齐,缺省值兜住旧行。"""

    model_config = ConfigDict(extra="allow")

    id: str
    created_at: str = ""
    verdict: Verdict = "pending"
    reason: str = ""
    binding: str = ""
    tenant: str = ""
    incident_id: str = ""  # 同一次事故的变更共用它;空 = 不属于任何一次
    handle: str | None = None
    idempotency_key: str = ""
    intent: ChangeIntentDTO = ChangeIntentDTO()
    effect: ChangeEffectDTO = ChangeEffectDTO()
    facts: dict[str, Any] = {}
    window: dict[str, Any] | None = None
    # 以这一行为当前状态时,还撤不撤得回来。历史行按它自己那一刻算。
    undoable: bool = False
    undo_reason: str = ""
    undo_expires_at: str = ""  # 空字符串 = 不会过期(对称撤销)


class ChangeListDTO(BaseModel):
    items: list[ChangeRowDTO]
    total: int


class WorkflowStepDTO(BaseModel):
    id: str
    capability: str
    args: dict[str, Any] = {}


class WorkflowDefinitionDTO(BaseModel):
    id: str
    version: str
    triggers: list[str]
    steps: list[WorkflowStepDTO]
    tenant: str = ""
    binding: str = ""
    priority: int = 0
    plugin: str = ""
    plugin_version: str = ""


class WorkflowDefinitionListDTO(BaseModel):
    items: list[WorkflowDefinitionDTO]
    total: int


class WorkflowRunDTO(BaseModel):
    id: str
    tenant: str
    binding: str
    delivery: str
    payload: dict[str, Any]
    definition: WorkflowDefinitionDTO
    status: str
    context: dict[str, Any] = {}
    current_step: int
    unit_ids: list[str] = []
    events: list[dict[str, Any]] = []
    created_at: str
    updated_at: str


class WorkflowRunListDTO(BaseModel):
    items: list[WorkflowRunDTO]
    total: int


class AIStepCreateDTO(BaseModel):
    id: str = ""
    capability: str = Field(..., min_length=1)
    args: dict[str, Any] = {}
    risk: str = "reversible"
    resource_id: str = ""
    bundle_ceiling: str = ""


class AIStepDTO(BaseModel):
    id: str
    capability: str
    args: dict[str, Any] = {}
    risk: str
    status: str
    result: dict[str, Any] = {}
    usage: dict[str, Any] = {}
    plugin: str = ""
    plugin_version: str = ""
    started_at: str = ""
    finished_at: str = ""
    resource_id: str = ""
    bundle_ceiling: str = ""
    risk_assessment: dict[str, Any] = {}


class AIRunEventDTO(BaseModel):
    at: str
    kind: str
    detail: dict[str, Any] = {}


class AIRunDTO(BaseModel):
    id: str
    tenant: str
    actor: str
    goal: str
    session_id: str
    steps: list[AIStepDTO]
    status: str
    # 等人的那一步 id;空 = 没有检查点在等
    pending_step: str = ""
    model: str
    # 「当前对象」:页面把它一起交给计划者,回看时也在这里
    context: dict[str, Any] = {}
    permissions: list[str] = []
    # 这次执行落在哪个下游目标上:持续自动化的覆盖按它对齐
    binding: str = ""
    bindings: list[str] = []
    tools: list[str] = []
    events: list[AIRunEventDTO] = []
    usage: dict[str, Any] = {}
    created_at: str
    updated_at: str


class AIRunCreateDTO(BaseModel):
    goal: str = Field(..., min_length=1, max_length=1000)
    steps: list[AIStepCreateDTO] | None = None
    # 「当前对象」:在哪个页面、看的是哪一条。由页面给,引擎不猜。
    context: dict[str, Any] = {}
    binding: str = ""
    permissions: list[str] | None = None
    bindings: list[str] | None = None
    tools: list[str] | None = None
    model: str = ""


class AIRunListDTO(BaseModel):
    items: list[AIRunDTO]
    total: int


class AutomationEventDTO(BaseModel):
    at: str
    kind: str
    detail: dict[str, Any] = {}


class AutomationDTO(BaseModel):
    """一份持续自动化。`remaining` 是这个窗口里还剩几次,窗口过了就回满。"""

    id: str
    tenant: str
    capabilities: list[str]
    reason: str
    binding: str = ""
    status: str
    proposed_by: str = ""
    # 从哪一次「交给 AI」提出来的;空 = 直接提的
    origin_run: str = ""
    approved_by: str = ""
    max_actions: int
    window_hours: int
    used: int = 0
    window_started_at: str = ""
    remaining: int = 0
    events: list[AutomationEventDTO] = []
    created_at: str
    updated_at: str


class AutomationCreateDTO(BaseModel):
    """提议。capabilities 是愿意放权的全部范围;写理由是因为以后没人守在旁边。"""

    capabilities: list[str] = Field(..., min_length=1)
    reason: str = Field(..., min_length=1, max_length=500)
    binding: str = ""
    origin_run: str = ""
    max_actions: int = Field(20, ge=1, le=200)
    window_hours: int = Field(24, ge=1, le=720)


class AutomationListDTO(BaseModel):
    items: list[AutomationDTO]
    total: int


class SetupActionDTO(BaseModel):
    key: str
    label: str
    route: str
    reason: str = ""


class SetupStepDTO(BaseModel):
    id: str
    title: str
    status: str
    reason: str = ""
    requires: list[str] = []
    form: dict[str, Any] = {}
    check: dict[str, Any] = {}
    admin_permission: str = ""
    action: dict[str, Any] = {}


class SetupGoalDTO(BaseModel):
    """启用插件声明的一条 Goal;向导用它决定默认读哪一条。"""

    goal: str
    title: str


class SetupPlanDTO(BaseModel):
    goal: str
    title: str
    steps: list[SetupStepDTO]
    complete: bool
    recommended_action: SetupActionDTO | None = None
    checked_at: str
    stale: bool = False


class AdminRequestDTO(BaseModel):
    id: str
    goal: str
    step: str
    permission: str
    status: str
    payload: dict[str, Any] = {}
    created_at: str
    updated_at: str


class AdminRequestListDTO(BaseModel):
    items: list[AdminRequestDTO]
    total: int


class ResourceLinkDTO(BaseModel):
    kind: str
    direction: str
    resource_id: str
    attributes: dict[str, Any] = {}


class ResourceNodeDTO(BaseModel):
    id: str
    kind: str
    key: str
    slug: str
    name: str
    attributes: dict[str, Any] = {}
    created_at: str = ""
    relations: list[ResourceLinkDTO] = []


class ResourceCreateDTO(BaseModel):
    kind: str = Field(..., min_length=1, max_length=63)
    key: str = Field(..., min_length=1, max_length=255)
    slug: str = Field(..., min_length=1, max_length=255)
    name: str = Field(..., min_length=1, max_length=255)
    attributes: dict[str, Any] = {}
    parent_id: str = ""
    relation_kind: str = "contains"


class ResourceRelationCreateDTO(BaseModel):
    to_resource_id: str
    kind: str = "contains"
    attributes: dict[str, Any] = {}


class ResourceListDTO(BaseModel):
    items: list[ResourceNodeDTO]
    total: int


class InventoryRequestDTO(BaseModel):
    scope: str = "inventory-ssh"


class InventoryErrorDTO(BaseModel):
    target: str
    scope: str
    error: str


class InventoryResultDTO(BaseModel):
    items: list[ResourceNodeDTO]
    total: int
    errors: list[InventoryErrorDTO] = []


class CanaryItemDTO(BaseModel):
    id: str
    incident_id: str = ""
    status: str
    stage: int
    total: int
    completed_stages: int
    binding: str = ""
    summary: str = ""
    updated_at: str = ""


class CanaryListDTO(BaseModel):
    items: list[CanaryItemDTO]
    total: int


class ChangeDetailDTO(BaseModel):
    latest: ChangeRowDTO
    history: list[ChangeRowDTO]


# ---------------------------------------------------------------------------
# 事故
# ---------------------------------------------------------------------------


class IncidentDTO(BaseModel):
    """一次事故。status 停在 open 说明那一场开了没收口。"""

    model_config = ConfigDict(extra="allow")

    id: str
    tenant: str = ""
    signal_source: str = ""
    signal_title: str = ""
    status: Literal["open", "closed"] = "open"
    source: str = ""
    started_at: str = ""
    finished_at: str = ""
    summary: str = ""
    counts: dict[str, int] = {}
    steps: list[dict[str, Any]] = []
    # 这一轮改了哪些文件,以及本打算做什么(一个候选都没落下时,只有它说得清经过)。
    diff: list[dict[str, Any]] = []
    intent: dict[str, Any] = {}
    verification: dict[str, Any] = {}
    exhausted: bool = False
    # 筛选用的三个维度:多严重、谁负责、在哪个环境。
    severity: str = ""
    owner: str = ""
    environment: str = ""
    # 告警处理前对到哪、采到了什么,以及撤销或转人工后通知了谁。
    location: dict[str, Any] = {}
    evidence: list[dict[str, Any]] = []
    notifications: list[dict[str, Any]] = []


class IncidentListDTO(BaseModel):
    items: list[IncidentDTO]
    total: int


# ---------------------------------------------------------------------------
# 议题时间线
# ---------------------------------------------------------------------------

# 用户只看到这三个。七种结论仍原样待在的账本里,列表上不出现原词。
IssueState = Literal["waiting", "running", "landed"]
# 一段一件事:哪来的信号、看到了什么、打算做什么、动了什么、验证、结论。
TimelineSegmentKind = Literal[
    "signal", "diagnosis", "intent", "change", "verify", "conclusion"
]


class TimelineEvidenceDTO(BaseModel):
    """证据:存下来的原文。前端不加工,截断了要标出来。"""

    label: str = ""
    kind: str = "json"  # json | text | url
    content: Any = None
    truncated: bool = False


class TimelineSegmentDTO(BaseModel):
    """时间线上的一段。summary 是一句人话,detail 是工程决策要点,evidence 是原文。"""

    model_config = ConfigDict(extra="allow")

    id: str
    kind: TimelineSegmentKind
    at: str = ""
    summary: str = ""
    detail: dict[str, Any] = {}
    evidence: list[TimelineEvidenceDTO] = []


class TimelineBranchDTO(BaseModel):
    """话题上此刻打开着的 PR(话题已开 PR 时返回它的分支信息)。没有就是没有,不编造分支。"""

    repo: str = ""
    head: str = ""
    pull: str = ""
    url: str = ""


class RoundDiffDTO(BaseModel):
    """一轮里一个文件的改动。行数是平台从工作区数的,不是 agent 自报的。"""

    path: str
    added: int = 0
    removed: int = 0
    status: Literal["added", "modified", "deleted"] = "modified"


class TimelineRoundDTO(BaseModel):
    """一轮 = 一次执行。轮次不覆盖,上一轮的结论留在上一轮里。"""

    round: int
    key: str = ""
    at: str = ""
    finished_at: str = ""
    summary: str = ""
    verdicts: dict[str, int] = {}
    diff: list[RoundDiffDTO] = []
    segments: list[TimelineSegmentDTO] = []


class IssueTimelineDTO(BaseModel):
    """一个议题:头部结论 + 轮次。没有变更时 rounds 为空,不是 404。"""

    id: str
    number: int = 0
    title: str = ""
    topic: str = ""
    repo: str = ""
    state: IssueState
    state_reason: str = ""
    branch: TimelineBranchDTO | None = None
    rounds: list[TimelineRoundDTO] = []
    truncated: bool = False

# 等你做什么:每条都钉在具体的变更单元上
IssueAction = Literal["approve", "investigate", ""]


class IssueCardDTO(BaseModel):
    """列表上的一行。三个状态由后端给,与详情页同一套判定。"""

    id: str
    number: int = 0
    title: str = ""
    repo: str = ""
    topic: str = ""
    state: IssueState
    state_reason: str = ""
    action: IssueAction = ""
    unit_id: str = ""
    rounds: int = 0
    waiting_since: str = ""
    updated_at: str = ""
    conclusion: str = ""
    # 空串 = 还没有任何变更
    verdict: Verdict | Literal[""] = ""
    undoable: bool = False
    undo_reason: str = ""
    branch: str = ""
    pull: str = ""


class IssueBoardDTO(BaseModel):
    """议题板:三段、三个数。首页就是它。"""

    items: list[IssueCardDTO] = []
    counts: dict[str, int] = {}
    total: int = 0


class ContinueRoundDTO(BaseModel):
    """人要求接着这条线再改一轮。

    上限 500:事故只存 signal_title(String(512)),再长会被悄悄截断——宁可在这里
    就说"太长了",也不要让人写下的话在时间线上少一截。
    """

    instruction: str = Field(..., min_length=1, max_length=500)


class ContinuedDTO(BaseModel):
    """已经开始排这一轮。轮次本身要等它跑起来才存在,所以这里不给轮号。"""

    workflow_id: str
    status: str = "queued"


# ---------------------------------------------------------------------------
# 密钥(MCP 接入用的凭据)
# ---------------------------------------------------------------------------


class KeyCreateDTO(BaseModel):
    """签一把。permissions 不给 = 空权限,一把只能认路的钥匙。

    tools 是可选的第二层收窄:权限够、但这里没点名的工具不给。
    """

    name: str = Field(..., min_length=1, max_length=64)
    permissions: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    # 这把密钥能在哪些资源(下游目标)上动手。空 = 不限。
    bindings: list[str] = Field(default_factory=list)
    expires_at: str = Field("", max_length=40)


class KeyDTO(BaseModel):
    """一把密钥的事实。没有明文 —— 它只在签发那一次的响应里。"""

    id: str
    tenant: str = ""
    name: str = ""
    hint: str = ""
    permissions: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    bindings: list[str] = Field(default_factory=list)
    created_at: str = ""
    created_by: str = ""
    last_used_at: str = ""
    expires_at: str = ""
    status: str = "active"


class KeyIssuedDTO(KeyDTO):
    """签发那一刻的响应:多了明文。之后再也拿不到。"""

    key: str = ""


class KeyListDTO(BaseModel):
    items: list[KeyDTO]
    total: int


class ResourceDTO(BaseModel):
    """一个可选的下游目标。签密钥时给人挑,不是权限目录的一部分。"""

    key: str
    capabilities: list[str] = Field(default_factory=list)


class KeyResourceListDTO(BaseModel):
    """这个部署里出现过的资源,以及每个资源上有哪些能力。"""

    resources: list[ResourceDTO]
    default: str = ""


class KeyToolDTO(BaseModel):
    """一个可以被授予的工具:它要什么权限、能作用在哪些资源上。"""

    name: str
    label: str = ""
    permission: str = ""
    resources: list[str] = Field(default_factory=list)
    mutating: bool = False


class KeyToolListDTO(BaseModel):
    tools: list[KeyToolDTO]


class ConsoleToolDTO(BaseModel):
    """控制台助手可见的一个工具;判据与密钥那一栏相同。"""

    name: str
    description: str = ""
    permission: str = ""
    mutating: bool = False


class ConsoleSessionDTO(BaseModel):
    """一次会话:谁在用、权限与白名单、已用改动次数。"""

    id: str
    tenant: str = ""
    actor: str = ""
    permissions: list[str] = Field(default_factory=list)
    bindings: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    confirm: bool = True
    model: str = ""
    binding: str = ""
    actions: int = 0
    max_actions: int = 0
    created_at: float = 0
    last_used_at: float = 0
    available: list[ConsoleToolDTO] = Field(default_factory=list)


class ConsolePendingDTO(BaseModel):
    """待批准的改世界调用;没有时为 null。"""

    pending: dict | None = None


# ---------------------------------------------------------------------------
# 成员身份:人是全局的,角色是某个工作区给的
# ---------------------------------------------------------------------------
#
# 一个人的身份不再等于"某一行 users"。users 那一行只说明"这个人能登录",
# 他属于哪个工作区、在那里是什么角色,由成员关系说明。响应里因此没有第二个
# "user_id" 的名字:工作区这件事在 URL 与工作区选择器里,身份只回答"我是谁"。


class PersonDTO(BaseModel):
    """一个人,不含任何工作区的角色。"""

    email: str = ""
    display_name: str = ""


class PersonMembershipDTO(BaseModel):
    """这个人在某个工作区里的样子:角色与范围授权都在这里。"""

    workspace: str
    workspace_name: str = ""
    user_id: str = ""
    is_sub_user: bool = False
    status: str = "active"
    roles: list["MembershipRoleDTO"] = Field(default_factory=list)
    # 工作区级的权限
    permissions: list[str] = Field(default_factory=list)
    # 只对某几个仓库生效的权限:`changes.approve@github-acme-api`
    scoped_permissions: list[str] = Field(default_factory=list)


class MembershipRoleDTO(BaseModel):
    id: str = ""
    key: str = ""
    name: str = ""


class ActorDTO(BaseModel):
    """`GET /api/me`:我是谁、我属于哪些工作区、每个里面是什么角色。

    `workspace` 是这次请求实际落在哪个工作区(按 `X-Gwei-Workspace`),
    `permissions` / `scoped_permissions` 只对那一个工作区算数——不然界面上
    "能不能点这个按钮"就得自己把多个工作区的权限并起来,而那正好是越权的起点。
    不属于任何工作区时 `workspace` 为空、权限为空:能登录不等于能看账。
    """

    email: str = ""
    display_name: str = ""
    workspace: str = ""
    workspace_name: str = ""
    permissions: list[str] = Field(default_factory=list)
    scoped_permissions: list[str] = Field(default_factory=list)
    roles: list[MembershipRoleDTO] = Field(default_factory=list)
    workspaces: list[PersonMembershipDTO] = Field(default_factory=list)
    is_sub_user: bool = False


class MembershipDTO(BaseModel):
    """工作区成员页的一行:这个人在这里是谁。

    `user_id` 是成员关系的 id,不是全局那个人的 —— 同一个人在两个工作区里是
    两条成员关系、两个不同的 id,页面只认得当前工作区。
    """

    user_id: str = ""
    person_id: str = ""
    email: str = ""
    display_name: str = ""
    status: str = "active"
    is_sub_user: bool = False
    roles: list[MembershipRoleDTO] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    scoped_permissions: list[str] = Field(default_factory=list)
    last_login_at: str = ""


class MembershipListDTO(BaseModel):
    items: list[MembershipDTO] = Field(default_factory=list)
    total: int = 0
