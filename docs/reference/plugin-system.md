# 插件系统 v2 参考

> 状态:现行 | 日期:2026-11-16
> 读者:插件作者、后端
> 上游:[平台架构](../explanation/platform-architecture.md)

插件与平台之间只有一份声明式合同:`plugin.yaml`。本文按「清单字段 → 注册表 → 事件总线 → Hook → UI → 运行时接线」的顺序说明当前实现。

## 清单字段

必填字段:name、version、type、description,以及 `class_name`(进程内插件)或 `endpoint`(进程外插件)中的一个,两个都给会被拒。

清单里**出现不认识的顶层键就拒**。写错的声明被静默丢掉时,插件装得上、页面上显示启用、投递却永远进不来——那种状态比没装更费解。

清单是唯一声明源。插件代码里没有 `info()`:名称、能力、订阅只在清单里声明一次。

```yaml
name: example-agent
version: 1.0.0
type: agent            # adapter | agent | action | dashboard_component
description: 示例插件
class_name: ExampleAgent
triggers:
  - type: event
    events: [issue.created]
capabilities: [issue.analyze]
tasks:
  issue.analyze: analyze_issue
capabilities_priority:
  issue.analyze: 10
hooks:
  offered: [comment.posting]
  subscribe:
    - point: comment.posting
      mode: observe            # observe | transform | veto
      priority: 10
      failure_mode: fail_open  # fail_open | fail_closed
      handler: handle_hook
ui:
  widgets:
    - slot: issue-board.bento
      kind: metric
      span: 2
      title: 示例指标
      metrics:
        - { label: 调用, value: 0, sub: 累计, variant: green }
  pages:
    - title: 示例页面
      entry: index.html
```

| 字段 | 语义 |
| --- | --- |
| `class_name` | 进程内插件:`plugin.py` 中要实例化的类名 |
| `endpoint` | 进程外插件:`host:port`;写了它就不导入任何代码,见[进程外插件](#进程外-grpc-插件) |
| `bindings` | 按目标声明 `constants` 固定参数与 `required` 必需参数;常量覆盖 intent,缺项以 blocked 落账,见[变更单元契约](../explanation/change-unit-contract.md) |
| `binding` / `tenant` | 实例服务哪个下游目标 / 哪个租户。进程内插件通常用实例属性声明;进程外插件没有实例属性可读,只能落在这里 |
| `triggers` | `type: event` 的 `events` 进入事件索引;`type: schedule` 在启动时装进 DBOS 调度器,见[周期巡检](#周期巡检) |
| `capabilities` | 本插件提供的能力名 |
| `tasks` | 能力名 → `execute_task` 任务名;缺省为能力名下划线形式 |
| `capabilities_priority` | 同名能力的覆盖优先级,高者优先 |
| `hooks.offered` | 本插件发布的扩展点(声明用途) |
| `hooks.subscribe` | 扩展点订阅;mode/priority/failure_mode/handler 见 Hook 一节 |
| `scopes` | 插件要的配置块(scope 名 → `prefix` / `required` / `optional`),见[配置(Scope)](#配置scope) |
| `data` | 插件要的库数据级别(`scopes: [read:own \| write:own \| host]`),见[插件读库](#插件读库) |
| `effects` | 能力的效果声明,见[效果声明](#效果声明) |
| `ui.widgets` | 声明式卡片;slot 为插槽名,kind 为 metric 或 list,span 为 1–4 |
| `ui.pages` | iframe 页面;entry 缺省 index.html,禁止绝对路径、`..` 与反斜杠 |
| `setup` | Goal/SetupPlan:`goal / title / steps[]`,每步声明 `id / title / form / check`,可带 `requires / admin_permission / action`;支持 `always / scope_configured / repo_connected / issues_synced` 检查 |
| `workflows` | WorkflowDefinition 映射:id → `version / triggers / steps[] / priority`,可带 `tenant / binding`;step 声明 `id / capability / args`,由核心固定版本执行与恢复 |
| `source` | 声明本插件是一个来源:`name / label / produces / mentions / config_hint`,见[来源声明](#来源声明) |
| `effects` | 效果声明:execute / undo / window / verify,核心加载期校验 |
| `default_enabled` | 部署未显式选择时是否加载;false 表示备选项 |
| `deployments` | 只在这几种部署档位里加载(`saas` / `self-hosted`);空 = 哪一档都装。档位不匹配的清单不注册、不导入,状态里带 `platform_available=false` 与原因 |

`setup.steps` 形成依赖 DAG,未知检查、缺失依赖与循环都在计划生成时拒绝。检查包括 `always / scope_configured / repo_connected / issues_synced / actor_permission / pr_verified`;权限阻断先于事实成功,AI 不能替人满足 L1。`GET /api/goals/{goal}/plan` 用当前工作区配置、仓库、议题、最近事故核验证据和 Actor 权限现算状态;缓存过期只标 `stale`,`recheck` 才重新检查。表单 scope 可直接提交并触发重查,不再只是 JSON 声明。权限不足时生成 `admin_requests` 持久化协作请求。新来源插件只声明目标、步骤、表单和检查即可复用 `/setup` 向导与全站唯一推荐动作;`GET /api/goals` 列出当前工作区可用的目标,向导未显式指定时取第一条。内置 `github-issue-verified-pr` 依次覆盖来源、真实仓库、模型与检查命令、L1 和真实 Issue 试跑;只同步 Issue 不算完成,`status=passed` 且 PR 已创建才完成。

## 注册表

- **发现路径**:`plugins/builtin/{adapters,agents,actions}/<plugin>/plugin.yaml`(两级),以及环境变量 `PLUGINS_EXTRA_DIRS`(冒号分隔)下的 `<pkg>/plugin.yaml`(单级)。外部目录只读清单,不加入 `sys.path`。
- **装插件不必重建镜像**:把外部插件放进挂载目录(生产编排里是 `/plugins-extra`),再 `POST /api/plugins/rescan` 即可。镜像内的 `plugins/` 是内置插件,外挂的是部署自己加的。
- **发现与启用是两件事**:发现只读清单,记进 `available()`;启用的才 import、注册、进索引。`states()` 列出包括未启用在内的全部插件。
- **当前的接入范围**:默认启用的来源适配器只有 GitHub(issue 与 PR)。GitLab、CNB 与 Alertmanager 随包提供但 `default_enabled: false`,是预留位;要用时打开清单里的开关或加进 `PLUGINS_ENABLED`。哪些插件默认开合以各清单为准,本文不维护第二份名单。
- **导入**:只有可信内置目录允许 `class_name`,模块名为 `plugins.builtin.<category>.<dir>.plugin`。`PLUGINS_EXTRA_DIRS` 中的清单写 `class_name` 会在任何导入或 scope 登记前拒绝,并提示改用 `endpoint`;外部代码在独立 gRPC 进程中运行。
- **隔离**:单个插件的清单解析、导入、实例化失败只跳过自身,计 `plugin_discovery_errors_total`;同名插件重复注册直接报错。
- **多实例**:`register(manifest, instance, key=...)` 支持同一清单挂多个实例(每租户 / 每目标一个),实例键默认取清单名;同名清单内容不一致、实例键重复都直接报错。索引里存的是实例键。
- **启停的决定从哪来**:运行期显式决定(控制台写入,落在 `plugin-enablement` scope)> `PLUGINS_ENABLED` 白名单 > `PLUGINS_DISABLED` > 清单 `default_enabled`(缺省 true)。运行期决定压过环境变量,启停决定因此在重启后仍然生效。白名单里写了没人认领的名字会点名告警。
- **注册是原子的**:同名清单冲突、实例键重复、`effects` 里的能力没列进 `capabilities`,全部在任何写入之前判掉,注册失败不留痕迹。
- **三索引**:事件 → 插件列表;能力 → 提供者(按 priority 排序);Hook 扩展点 → 订阅者(按 priority 排序,索引里存的是订阅声明本身,同一插件对同一扩展点的多条订阅各保留各的 mode)。
- **生命周期**:`launch()` 逐个调用 `on_startup`,失败隔离;`shutdown()` 逆序;`health_check_all()` 汇总。
- **能力调用**:`registry.run_capability(capability, params, tenant=..., binding=...)` 走 `resolve()`,在 (租户, 目标) 匹配范围内选优先级最高的提供者,按 `tasks` 映射任务名;无匹配抛 `LookupError`。AI 计划插件声明 `ai.plan`,返回 `{steps[], model, usage}`;steps 只含 `id / capability / args / risk / resource_id / bundle_ceiling`,由核心验证并创建 AI Run,模型文本本身不是授权。内置提供者 [ai-planner](../../plugins/builtin/agents/planner/plugin.yaml) 的能力菜单来自出口清单(`declared_effects` + 装着的 `.read` 能力),声明之外的能力与参数被剔除并在 `usage.dropped_capabilities` 留痕;目标为空、答非所问、部署里没有能力时明确报错,不拿模板冒充模型计划。风险策略插件声明 `risk.assess`,返回 `{level, decision, reason}`;核心记录实际插件版本,并按只能收紧的顺序合并核心、资源、插件、启发式、Bundle 与回退来源。内置提供者是 [risk-policy](../../plugins/builtin/agents/risk-policy/plugin.yaml)(规则表 + 冻结窗,见[官方能力包](#官方能力包)),没配时它只说"没有匹配的规则",不改任何结论。
- **按目标解析**:`registry.resolve()` 只做精确匹配,不跨目标回退(唯一的例外是风险策略,见本条末);实例以 `tenant` / `binding` 属性声明自己服务谁,控制面能力用空值解析。解析不到时 `LookupError` 点名第一道挡住它的门——部署没提供(连同 `PLUGINS_ENABLED` / 运行期停用 / 档位不符的原因)→ 这个租户关掉了它 → 没有服务这个 (租户, 目标) 的实例;没人声明这个能力时仍报空,不编提供者。逐条清单用 `registry.capability_bindings(capability)`。风险策略是唯一的例外:`assess_risk` 先按资源目标找,找不到再退到 `binding` 为空的共享实例 —— 一条"生产部署要人点"的规则属于这个部署,不属于某个仓库;按目标挂一份更严的仍然优先。退路只在 `risk.assess` 这一格,效果与别的能力一行没动。
- **终端类能力要单独一条权限**:`server.terminal` / `server.exec` / `terminal.exec` 映射到 `servers.terminal`,不与 `changes.execute` 合并 —— 能点一次可撤销的变更不等于能在机器上开个 shell。判据同样只在 `engine/auth/keys.py` 的 `permission_for_tool` 一处。只读接入服务器(清单、进程、日志、端口)读的是 `changes.read`。
- **按来源取适配器**:`engine/ingest/source.py` 的 `source_adapter(source)` 负责单个来源分发;`source_catalog()` 统一返回已启用来源的 `source`、`label`、实时 `configured` 与 `config_hint`(前三个来自清单的 `source` 块,"配没配"要问适配器一次),仓库接入、信号入口和开通状态共用这一份目录。取不到适配器一律抛 `LookupError`,不返回默认实现。
- **没有直连兜底**:`get_sensor()` 按 `issue.llm_analysis`、`get_fixer()` 按 `patch.generate` 解析,插件名不参与选择;租户与 binding 仍走注册表精确匹配。控制台循环按 `console.chat` 选择,缺失时错误也只点能力名。
- **Webhook 来源**:`registry.webhook_adapter(source)` 按清单的 `source.name` 选适配器,读不到再落到实例属性;该实例必须声明 `webhook.receive`。来源重复直接报错。

`workflows` 让不同名字的包提供同一个 Issue 工作流 id;版本与 priority 决定替换,不需要核心写插件名。运行实例保存定义快照,所以替换只影响新投递,旧实例按旧版本恢复。步骤仍通过核心能力解析与 `run_tool`,Effect 走原变更账本和幂等键。

## Manifest v3 与递归 Bundle

v2 清单继续走原有名称注册表;v3 进入 `ReleaseCatalog`,身份为 `name@exact-version + digest`,同名不同版本可以共存。Bundle 的 `type: bundle` 只负责组合,不允许代码入口、能力、Effect、数据或运行时权限。

- `requires.core` 是每个节点都必须声明的 SemVer 区间;支持文档中的 `>=0.1.0 <0.2.0` 写法。`permission_ceiling` 使用 `data / effects / network / credentials / runtime` 五类,叶子用 `permissions` 请求,任何祖先上限都不能被突破。
- `children[]` 必须有唯一 `id`、`name@version`、完整 `sha256:` 摘要和显式 `required`。解析器拒绝循环、超过 8 条边的嵌套、超过 128 个节点、摘要不符、核心不兼容与非法导出。
- Bundle 的 `exports.capabilities` 只能来自子树公开能力;嵌套包只能再导出它自己的 exports。外部能力调用受激活的 exports 限制,内部能力不会仅因名字可猜而公开。这里的 digest 是规范化清单摘要,OCI 制品验签与文件摘要由分发层负责。
- `install()` 在全图纯校验通过后才实例化;每个节点按依赖后序激活并生成独立 `activation_id`。能力解析按工作区/资源激活范围、租户授权、导出边界与 `capabilities_priority` 选择;最高优先级并列直接拒绝,不按名称或安装顺序猜。
- 独立叶子可以是进程内类,也可以是 `endpoint` 进程外插件:激活时前者按清单 `class_name` 导入,后者接 `GrpcPluginProxy`。自动激活继承清单的 `tenant` / `binding`,启动与运行期配置重推都覆盖 v3 实例 —— 进程外 v3 插件因此能收到与 v2 相同的 scope 值。
- `GET /api/plugins/bundles` 只列根包;`POST /api/plugins/bundles/install` 由 `plugins.deployment.write` 维护身份执行。必需子节点失败使父包异常,可选子节点失败明确降级。

## 运行期启停

可用性是**两层取交集**:部署提供且运行时活着,并且这个租户已授权。

| 层 | 回答什么 | 存在哪 | 谁能改 |
| --- | --- | --- | --- |
| 部署级 | 这个部署提不提供它、共享运行时是否装载 | `plugin-enablement` scope + `PLUGINS_ENABLED` / `PLUGINS_DISABLED` + 清单 `default_enabled` | 不绑定工作区的维护身份 + `plugins.deployment.write` |
| 租户级 | 这个租户选没选它 | 表 `plugin_tenancy(tenant, plugin, enabled, config, updated_by, updated_at)` | 该租户的 `plugins.write` |

- 两层不覆盖,取交集。租户只能在自己的集合里选,开不了平台关掉的插件;平台那层
  也不会被某一户的开关改掉——实例是所有租户共用的,按一户的选择决定装不装,等于
  让第一户替所有人做决定。
- 租户级决定在**解析时**过一遍(`registry.resolve` / `run_capability`),不是在
  "装不装"那一步。该租户关掉的插件不参与匹配;别的租户照旧。
- 没有行 = 这个租户没选过,跟随平台默认。"没选过"与"明确关掉"必须分得开,压成
  一个值之后页面上就再也开不回去了。
- 为什么单起一张表:`plugin_settings` 那套 scope 是**配置**语义(公共值打底、
  租户覆盖、默认可继承);这里是**授权**,要答得出"是谁在什么时候决定让这个租户
  跑这个插件"。第三方插件进 SaaS 之后,审计一定会问这一句。

| 操作 | 做什么 | 端点 |
| --- | --- | --- |
| 租户授权 | 只写本租户决定并立刻影响本租户解析,不调用共享实例的生命周期 | `POST /api/plugins/{name}/enable`、`POST /api/plugins/{name}/disable` |
| 部署启用 | 写部署决定,导入 + 实例化 + 注册 + `on_startup`;不改变任何租户授权 | `POST /api/instance/plugins/{name}/enable` |
| 部署停用 | 写部署决定,`on_shutdown` + 从事件/能力/效果/Hook 四个索引里摘掉;租户授权保留 | `POST /api/instance/plugins/{name}/disable` |
| 重扫目录 | 新出现的按决定启用,磁盘上没了的停用,已加载且没变的不动 | `POST /api/plugins/rescan` |

- 租户授权与读取分别是 `plugins.write` / `plugins.read`。部署启停与重扫使用独立的
  `plugins.deployment.write`,并要求不绑定工作区的维护身份;该权限不在工作区角色目录里。
- 工作区来自 `/api/workspaces/{slug}/…` 路径或调用方令牌,不能由查询参数改到别的工作区。
- 平台没提供的插件,租户点开它是 **409** 并把原因写清楚——这是配置错误,不是权限问题。
- `GET /api/plugins` 的 `PluginDTO` 因此有两个字段:`platform_available`(部署级)与
  `tenant_enabled`(本租户),`enabled` = 两者都真。一个开关表达不了两件事。
- 只有部署停用会摘索引。租户停用只让该租户解析不到,其他租户的能力解析、共享实例与健康不变。
- `GET /api/plugins/widgets` 只取两层都成立的插件卡片。
- 改不动的一处取舍:**关掉插件不结束已开的会话**这件事在助手那条链上单独收口,
  见[控制台助手](runtime.md#控制台助手)。

## 官方能力包

内置插件里有两包不提供"接一个系统"或"改一个下游",而是补上核心里已经留好、却一直
空着的那一格。核心早就知道要问某个能力,只是没人回答。

| 包 | 能力 | 填的是什么洞 |
| --- | --- | --- |
| [notify-webhook](../../plugins/builtin/actions/notify-webhook/plugin.yaml) | `notify.send` | 撤销或转人工之后要有人知道 |
| [risk-policy](../../plugins/builtin/agents/risk-policy/plugin.yaml) | `risk.assess` | 每一步该不该自动做的规则层 |

### 通知

`engine/incidents/notify.py` 里通知的形状、时机、"没有通道时怎么如实说没人收到"
都写完了;这个包只做投递:一个 URL,一次带超时的 POST。

- 没配 `NOTIFY_WEBHOOK_URL` = 这个部署没有通道,核心照旧给出 `sent=false` 与原文;
- **只有 2xx 算发了**。4xx/5xx/超时一律抛,核心记成没发出去。把拒收说成成功比没有
  通道更糟——人会以为有人在处理;
- 不带 `effects`:发一条消息改不了可撤销的外部状态,它不该进变更闸门;
- 不解析响应,也不按厂商拆字段。Slack / 飞书 / 钉钉的进群机器人都能收一条 JSON POST,
  字段名翻译留给收端。

### 风险策略

`engine/change_unit/risk.py` 的合并链(核心 → 资源 → 插件 → 启发式 → Bundle → 回退,
只能收紧)早就写完了,但没有任何插件给任何能力写过一条规则。这个包提供两样:

```yaml
# RISK_POLICY_RULES
- match: "deploy.*"      # 能力名通配符
  level: high
  decision: human
  reason: 生产部署要人点
- match: "iam.*"
  decision: block
```

- **只能收紧**。插件说不出"这一步其实没关系":把 high 报成 read 不会让核心降级。
  要放宽得在资源策略(`attributes.risk_policy`)或 Bundle 上限那一层做,那里有它自己
  的证据链;
- **写了 `level: high` 却不写 `decision`** 仍然要人:不该因为"忘了写"就放行;
- **冻结窗** `RISK_POLICY_FREEZE_UNTIL` 是一个到期时间,窗口内一律 block。出事时先踩
  刹车再问为什么——没有这个,自动化只能一个个 `pause`;
- 没带时区的时间按 UTC 读:两台机器时区不同时,同一个窗口不该有两种解释;
- 一条规则读不出来(字段名写错、等级词不认、只写了 match)**当场抛**,不静默丢掉一条。
  写在配置里却没生效的规则最难发现。

`risk.assess` 是**整个部署一份**的策略,不是某个仓库一份:它是插件能力,按目标挂一份
更严的实例仍然优先,但没挂时核心会退到共享的那一份(见下一条)。

`risk.assess` 在两个地方被问:AI Run 的每一步(`engine/ai/runs.py`)与变更单元推进器(`engine/change_unit/runner.py` 的 `_risk_gate`,结论写进 `facts.risk_assessment`)。两边用同一个 `assess_risk`、同一条只能收紧的合并链:规则表的 `block` 一律阻断,`human` 在没有人在场时阻断;人放行能越过 `human`,越不过 `block`。没装 `risk.assess` 提供者的部署照旧,不多出一次阻断。

两个包都实现了 `configure()`:设置页改完地址 / 规则表,核心把值推下来当场生效,不用重启。

## 生命周期读模型

`release / installation / activation / grant / binding / runtime` 是六类独立对象,统一存在 `plugin.lifecycle` 配置 scope 的 JSON 值里。release、installation、activation 与共享 runtime 属实例层;grant 带工作区;binding 同时带工作区与资源目标。读取只返回当前工作区及其实例级对象,不把别的工作区授权或绑定带出来。

- 启动、授权、部署启停和目录重扫时由 `engine/plugin_manager/lifecycle.py` 落快照;`GET` 不补写。
- `GET /api/plugins` 的每项带 `lifecycle`,`GET /api/plugins/{name}/lifecycle` 返回同一份读模型,卡片与详情不需要各自拼状态。
- 当前配置缺项、部署激活、工作区授权、资源绑定与运行错误会在读取时重新求值;`status` 为 `not_installed / needs_configuration / needs_grant / needs_binding / degraded / error / available`,`blocking_issues` 与 `next_action` 给出对应原因和下一步。
- 存储读不到时返回实时状态的未持久化投影,而不是把"读不到"伪装成空对象或可用。
- `GET /api/plugins/{name}/detail` 在同一响应里带基本清单、生命周期、属于该插件的配置 scopes、相关审计、Bundle 树和可用版本;配置或审计子系统失败分别给 `configuration_error` / `logs_error`,不隐藏基本生命周期。`POST /api/plugins/{name}/test` 逐运行实例调用真实 `health_check`,不执行效果。
- `PUT /api/plugins/{name}/binding` 由部署维护身份覆盖同名清单全部运行实例的资源目标,保存到 `plugin-binding-overrides` scope;启动与重扫后重新应用,清单和不可变 release 不被改写。保存失败恢复原目标,后续能力解析立即使用新 binding。

## 插件读库

插件读的是"它干活需要的事实",写世界的路径仍然只有出口一条。这件事拆成两层强制:

**声明**:清单 `data.scopes`,三档,按"泄露后果"分而不是按表分。

```yaml
data:
  scopes: [read:own]      # read:own | write:own | host
```

| 级别 | 给什么 |
| --- | --- |
| `read:own` | 只读、只看本租户 |
| `write:own` | 本租户内写,只到插件自己的命名空间 |
| `host` | 跨租户。只有本仓库内置插件能声明,第三方永远拿不到 |

加载期就判,判的不是行为是声明:

- 名字写错(`read:all` 之类)直接拒;
- **外部插件声明 `data.scopes` 一律拒**——它跑在核心进程里,给了库通道就没有边界;
  要读数据就走能力通道,由核心代查;
- `host` 只发给本仓库内置插件。

**连接**:`execute_task(task, params, ctx)` 的第三个参数。`ctx` 带 `tenant` /
`binding` / `actor` / 清单声明过的 `scopes`,插件要的会话从 `ctx.data` 拿:

```python
async def execute_task(self, task, params, ctx):
    async with ctx.data.read() as session:      # 没有 read:own 就抛 DataScopeError
        rows = await session.execute(text("SELECT * FROM v_plugin_changes"))
```

- 会话是**按租户收口**的:事务里 `SET LOCAL gwei.tenant`,库侧 RLS 策略据此过滤。
  插件忘了写 `where` 的后果是读到空集,不是读到别人的账。
- 不发连接串。给插件一个 `DATABASE_URL` 就等于这次分级白做——它连 `users`、
  `api_keys` 都读得到。
- 没声明就拿不到会话对象:这是结构强制,不是约定。
- 两个参数的老 `execute_task(task, params)` 仍然调得通(核心按签名判),进程外
  代理也走这条兼容路径。

库侧对应的是:

- 行级安全:租户可见的表开了策略,表达式读 `current_setting('gwei.tenant', true)`。
  **变量没设时比较为假**,所以默认是看不见;核心自己的连接不设它,不受影响。
- `FORCE ROW LEVEL SECURITY`:表属主也受约束。唯一绕过它的是超级用户与
  `BYPASSRLS` 角色——部署里应用账号往往就是,所以插件那条路必须走受限角色。
- 只读视图 `v_plugin_changes` / `v_plugin_incidents` / `v_plugin_issues` 与
  `gwei_plugin_reader` 角色:只 `SELECT`,不授写。要写就走出口。

## 进程外 gRPC 插件

插件跑在自己的进程里(自己的依赖、自己的语言),核心只持有一个代理。**声明仍旧在清单里**:

```yaml
name: remote-scan
version: 0.1.0
type: agent
description: 进程外扫描插件
endpoint: 10.0.0.5:50051
binding: prod               # 实例属性无从读取,服务哪个目标只能声明在这里
capabilities: [scan.dependencies]
tasks:
  scan.dependencies: scan   # 任务名映射照旧由核心解释
```

- **同一条注册路径**:发现流程见到 `endpoint` 就建代理,不走 `import`。之后的事件、能力解析、Hook、周期与进程内插件一字不差。
- **wire 只承载调用**:`proto/plugin.proto` 的 `PluginService` 覆盖 Startup / Shutdown / HealthCheck / Configure / HandleEvent / ExecuteTask / HandleHook。效果不开新 rpc:execute / undo / window / verify 都走 `ExecuteTask`,靠 `metadata["phase"]` 分阶段。
- **连接方向是核心 → 插件**。插件进程监听端口,核心按清单的 `endpoint` 连过去;没有"插件连回控制面注册"的反向连接——插件是什么由清单声明,核心不需要在运行时被通知一遍。
- **载荷是 JSON**,`bytes` 字段里放 UTF-8 的 JSON;返回值同样。
- **失败隔离**:连不上、超时、远端抛错、远端返回非 JSON,一律在 `GrpcPluginProxy` 里翻成 `GrpcPluginError`,调用方收到的是本插件的失败。grpc 的异常类型不泄漏给工作流。
- **超时**:`PLUGINS_GRPC_TIMEOUT_S`(默认 10 秒)统一收口;`health_check` 与 `on_shutdown` 用 2 秒。
- **握手不阻塞启动**:`on_startup` 连不上只记日志,`health_check()` 会让它在页面上显示为不健康。
- **桩生成**:`python scripts/gen_grpc_stubs.py`,生成物在 `engine/plugin_manager/grpc_proto/`,提交进仓库(运行时不依赖 protoc)。`--check` 用来抓"改了 proto 没重生成"。
- **写服务端**:用 `engine/plugin_manager/grpc_server.py` 的 `serve(plugin)`,只实现 `execute_task` / `handle_event` / `handle_hook` / `configure`,协议细节它兜住。

### 效果四方法:与进程内提供者同名同语义

声明了 `effects` 的进程外插件照样当效果提供者。四个阶段靠 `metadata["phase"]` 区分,任务名来自清单 `effects` 块:

| phase | 远端收到的 `task` | `params` | 期望返回 |
| --- | --- | --- | --- |
| `execute` | `effects.<cap>.execute.task` | 效果参数 | `{"handle": "...", ...}` |
| `undo` | `effects.<cap>.undo.task` | `{"args": {...}, "handle": "..."}` | 任意 dict |
| `window` | 能力名 | `{"effect": {...}, "handle": null}` | `{"seconds": n}` / `{"unbounded": true}` / `{"source": "..."}` |
| `verify` | 能力名 | `{"effect": {...}, "handle": "..."}` | `{"ok": bool, "facts": {...}}` |

插件写了 `execute` / `undo` / `window` / `verify` 四个方法时,`grpc_server` 直接交给它们,入参与进程内提供者一样(`window` / `verify` 收到的 `effect` 就是 `engine.change_unit.Effect`):从进程内迁到进程外,这四个方法一行都不用改。没写就退回 `execute_task(task, params)`,`params` 里带着 `phase` / `effect` / `handle`,自己分派。

- **句柄是不透明字符串**:远端在 `execute` 的返回值里给,核心原样存进账本、再原样带回来,从不解开它。远端可以拿它当自增 id、文件名或签过名的令牌。
- **`window` 报不出可撤性就不能自动执行**:只报 `source` 而不报 `seconds` / `unbounded` 等于"读不到窗口",单元按不可逆处理,与进程内提供者一致。
- **失败性质由远端声明**:`TaskResponse.error_kind = "not_applied"` 表示"确定没碰到下游",核心据此把单元记成 `failed`(可照原样重试);其它值或不填一律 `unknown`(要人去核)。远端抛 `engine.change_unit.EffectNotApplied` 时,`grpc_server` 自动翻成 `not_applied`。

### 配置下发

进程外插件读不到核心的环境变量与业务库,`config.get_scope_config()` 在插件进程里什么都不返回。所以配置是**推**下去的,不是插件来取的(连接方向只有核心 → 插件):

```yaml
scopes:
  adapter-acme:
    prefix: ACME_
    required: [token]
    optional: [base_url]
```

- 声明登记进配置表:控制台的设置页因此列得出字段,`validate_scope` 说得出缺哪一项(报的是要补的环境变量名)。设置页按 `owner` 把 scope 分成「系统配置」与「插件配置」两块,插件的凭据不与平台自身的参数混在一列。同名 scope 已在代码里注册过时不覆盖——代码里的声明带模型与字段说明,比清单里的粗声明更准。
- 推的时机:插件 `on_startup` 成功之后、以及人改完配置(`PUT` / `DELETE /api/settings/scopes/{scope}`)之后。改配置不用重启。
- 一次推一个 scope 的**全量**值,不做增量:增量会让"删掉一个键"与"键未改"在插件侧长得一样。空值不下发。
- 插件实现 `configure(scope, values, missing)` 收下即可;它抛错就是拒收,核心把失败写进 `GET /api/plugins` 的 `error`(写成"配置没推下去:…"),不让它跟"启动失败"混在一起——插件在跑,差别只是它手里是旧配置。
- 没实现 `configure` 就不推:进程内插件自己读得到配置表,再送一份只是两份会漂移的事实。
- **示例**:`deploy/grpc-plugin-demo/`(`server.py` + `plugin.yaml` + 说明),e2e 用例在 `tests/test_integration/test_grpc_plugins.py`。默认 `docker-compose.override.yml` 同时启动独立 demo 服务,通过 `/plugins-extra` 挂载清单并用 `PLUGINS_GRPC=demo-remote-scan=grpc-plugin-demo:50055` 覆盖为编排内网地址;引擎等待 demo 健康后启动。
- `PLUGINS_GRPC="name=host:port,..."` 在清单激活前按插件名覆盖已有 `endpoint`,编排可因此保留清单的全部能力与效果声明;目录里没有同名清单时才退为临时连接,该接法没有能力声明,只能确认对面可达。

## 服务器只读发现

`inventory-discovery` 是 Manifest v3 进程外插件,通过 `inventory.read` 提供服务器清单,不作为进程内 SSH 逻辑进入核心。插件清单声明 `inventory-ssh` scope:`targets` 为逗号分隔的 SSH 目标(`user@host` 或 `user@host:port`),`key_file` 为凭据文件,`timeout_s` 可选;核心在启动时通过 gRPC `Configure` 把值推给插件,推送优先,独立进程(验收/调试)退回同名环境变量。端口在插件内转成 `-p`,因为 ssh/scp 不认 `host:port` 写法。

采集只执行固定的只读命令:主机公钥、主机名、OS、`ps`、版本命令、`docker ps` 与 `netstat`,没有模型生成 Shell,也没有服务重启、容器变更或远程写文件。服务器外部身份取主机公钥 SHA-256,地址只是属性;进程、服务、容器和端口各映射为 Resource,`runs` / `listens` 映射为 Relation。`apply_inventory` 写采集时间并 upsert,断连或本次消失只标 `stale`;新资源默认 `automation_level=L0`,已有等级不被重新采集或动态分组抬高。验收脚本为 `python -m scripts.acceptance_inventory`。

## 周期巡检

清单里的 `type: schedule` 触发声明「到点跑哪个能力」,平台负责把它装进 DBOS 的调度器:

```yaml
capabilities: [scan.dependencies]
triggers:
  - type: schedule
    every: 6h                  # 必须整除分钟 / 小时 / 天
    capability: scan.dependencies
```

- **周期写成 `every`,不收 cron**。cron 读不出「多久一次」,也读不出「会不会漏」;换成秒数是平台的事。时长支持 `s` / `m` / `h` / `d` 与纯秒数,必须整除所在档位:不整除的「每 45 分钟」在任何按整点对齐的调度器上都会走成 45 → 15 → 45。写错的在发现阶段就被拒,计入 `plugin_discovery_errors_total`。
- **能力必须同时列在 `capabilities` 里**,与效果声明同一条规矩。
- **调度与幂等都由 DBOS 承担**:工作流 id 是 `sched-<调度名>-<点火时刻>`,重启后同一周期不会补跑。平台不自建循环。
- **启动时对账**:每条周期单独装上(一条写坏不拖累其余);清单里已经没人声明的周期按前缀清理,不让一个退役的巡检继续每六小时跑一次。
- **巡检结果是一个信号**,来源 `scan`;空结果表示本次巡检无命中,不产生事故。形状不对(缺 `subject` / `title`)当场抛出,记成失败的巡检——写坏的巡检记为失败,不当作无异常。

## Hook 管线

`hooks.apply(point, payload)` 按优先级执行订阅者,返回 `{"allowed": bool, "payload": ...}`:

- `observe`:只读旁听,返回值丢弃;
- `transform`:链式修改载荷,上一个输出是下一个输入;
- `veto`:返回假值即短路,`allowed=False`;
- `fail_open`:handler 异常跳过,管线继续;`fail_closed`:异常按 veto 处理;
- veto 审计:`plugin_hook_veto_total{plugin,point}` + WARNING 日志(载荷摘要);
- 默认 handler 名为 `handle_hook`,基类提供恒等实现。

当前调用点与返回值的使用方式:

| 扩展点 | 在哪 | 返回值怎么用 |
| --- | --- | --- |
| `comment.posting` | 应用效果前 | transform 改评论正文;veto 让 `comment.create` 候选记 `vetoed` |
| `patch.generated` | 补丁生成后 | transform 换掉补丁列表 |
| `issue.triaged` | triage 落库后、提议意图前 | transform 换掉 `analysis`;veto 让本次投递不再提议 |

**调用方必须使用返回的 payload**,继续用原始入参会让订阅者的修改失效。

红线:租户隔离、认证、配额执行、DBOS 持久化语义不设 Hook 点。

## UI 插槽与 iframe 页面

- **槽位是核心声明的清单**([slots.py](../../engine/plugin_manager/slots.py)):`issue-board.bento`(首页议题板的卡片列)、`issue-detail.sidebar`(议题详情右栏)、`settings.plugins`(设置页底部)、`global.dock`(右下角悬浮区)。插件在清单里写了别的槽位,加载期直接拒绝。
- **`global.dock` 是单占槽**:同一时刻只渲染一张卡片,由 `SINGLE_OCCUPANCY` 声明。两个插件抢同一个位置不会报错,只会叠成一团——看起来像样式坏了,而不是配置错了,所以这个约束由核心持有。
- **Dock 内容由清单决定**:布局文件里只有 `<PluginDock />`。槽位拥有者有 `ui.pages` 时用与插件详情页共用的沙箱 iframe;没有页面但声明 `console.chat` 时复用内置助手窗口。插件名不参与组件选择,第三方 Dock 不需要修改 Vue 映射;清单读取失败只停用浮窗,不影响主页面。
- **widgets**:核心前端按 schema 渲染,插件不注入代码;当前 kind 为 metric / list(以及 `global.dock` 上的 `dock`),variant 为 default / green / yellow / red。`source: {capability, args}` 只允许本插件声明的 `.read` 能力;读取时并发回调,默认 1 秒超时,成功返回 `metrics/items/value` 覆盖声明值,失败保留声明值并显示「暂时取不到」或「取数失败」。指标为 `plugin_widget_source_timeouts_total` 与 `plugin_widget_source_errors_total`。页面侧统一用 `<PluginSlot slot="...">` 渲染。
- **pages**:前端动态路由 `/plugins/<name>` 用 `<iframe sandbox="allow-scripts">` 加载;`GET /api/plugins/{name}/ui/{path}` 由 engine 提供资产,resolve 后必须仍在插件 ui 目录内。
- 相关端点:`GET /api/plugins`、`GET /api/plugins/widgets`、`GET /api/metrics`。

## 配置(Scope)

插件配置走 `engine/shared/config.py` 的 Scope:按环境变量前缀 + 必填/可选字段名注册一块配置,再按 scope 名取回 dict。

```python
from engine.shared.config import config

config.register_scope(
    name="adapter-github-app",
    prefix="GITHUB_APP_",
    required=["app_id", "private_key"],
    optional=["webhook_secret"],
)
scopes = config.get_scope_config("adapter-github-app")   # {"app_id": ..., ...}
missing = config.validate_scope("adapter-github-app")    # ["private_key"]
```

回显规则写在字段上,用 pydantic 模型声明最省事 —— 字段、必填、能不能见,一处说清:

```python
from pydantic import BaseModel, Field

class GitHubAppSettings(BaseModel):
    app_id: str = Field(..., json_schema_extra={"expose": "always"})
    private_key: str = Field(..., json_schema_extra={"expose": "never"})
    owner_token: str = Field("", json_schema_extra={"expose": "always", "read_scope": "operate"})

config.register_model_scope("adapter-github-app", GitHubAppSettings, prefix="GITHUB_APP_")
```

- 命名:scope 为 `{类型}-{平台}-{功能}`,字段名 snake_case;环境变量为 `{PREFIX}{FIELD_NAME}`。
- 取值按序:`Settings` 里有同名字段就用它 → 进程环境变量 → `.env`。**插件声明的字段不需要先写进 `Settings`**,声明了就是可配的——声明了却读不出来,等于没这套机制。
- 缺项在启动时以 warning 点名(写的就是要设的环境变量名):声明了却没人填,比没声明更糟——沉默会拖到第一次真要调下游时才爆。
- **值可以存进业务库**:`PUT /api/settings/scopes/{scope}` 写一次,重启不丢,改完立即生效。库里存的值排在 `Settings` 与环境变量之前,页面上的修改不会被部署环境变量覆盖。
- **回显由字段自己声明**:`expose` 取 `never`(默认)、`masked`(给出 `sk-a…3456` 形式的掩码)、`always`;`read_scope` 取 `read`(默认)或 `operate`(只有运维令牌看得到值)。未声明的字段不返回。
- **`multiline: true`** 表示值里带换行(私钥、证书):控制台会换成多行输入,单行输入在粘贴时会把换行吃掉。字段的 `description` 同时用作输入框提示和校验失败时的那句"该填什么"。
- 用模型声明时,写入前顺手做形状校验:类型不对拒(422),"还没填全"不算错,缺什么由 `missing` 单独报。
- **值按租户分开**:`plugin_settings` 的主键是 `(tenant, scope, key)`。读的时候公共值打底、租户值覆盖;写的时候写进调用方令牌声明的租户。取值的接口都多一个 `tenant` 参数,不传就是只用公共值。
- 删除按租户生效:删掉租户覆盖值,读的时候落回公共值而不是落空。要彻底去掉公共值,用运维通配令牌删。
- **配置与授权是两套**:上面这些是配置(`plugin_settings`,打底 + 租户覆盖);插件启停是授权(`plugin_tenancy`,默认跟随平台、租户自己选),见[运行期启停](#运行期启停)。别把开关塞进 scope——混在一起之后,人以为在改配置,实际在改授权。
- 缺项由插件在 `on_startup` 自行决定:抛错、降级或忽略,核心不强制。
- **进程外插件在清单 `scopes` 块里声明**同一组事实,核心登记之后把值推下去(见[配置下发](#配置下发))。
- 封装配置类是可选的;插件也可以直接读 `config.settings`。
- 现有使用者:`plugins/builtin/adapters/github-app/`、`plugins/builtin/adapters/alertmanager/`。

## Webhook 适配器

Webhook 的字段名、事件名与验签方式都属于来源,不属于核心。一个来源 = 一个适配器插件:

- 清单里的一块 `source` 声明它是谁、产出什么、触发词是什么,见[来源声明](#来源声明);`binding` 是它的下游目标;
- 注册表按来源找它(`registry.webhook_adapter(source)`),判据是清单声明;同一来源有两个提供者直接报错,不猜;
- 适配器实现三个方法:`webhook_configured()`(密钥配没配)、`verify_webhook(headers, body)`(验签)、`parse_webhook(headers, body)`(投递 → 归一化事件);进程外插件实现同样的方法名,协议层把原文的两个参数换回原始字节再交给它,见下面的「来源声明」与[来源适配器协议](../explanation/source-adapter-protocol.md);
- 归一化事件只有一种说法,定义在 [engine/ingest/events.py](../../engine/ingest/events.py):`kind`(issue / comment / merge / ping)、`source`、`repo`、`number`、`merge_sha` 等。核心不认识任何一家的原始字段;
- 入口只有一个:`POST /webhook/{source}`。新增来源不加路由分支:装上适配器,投递就有地方去;没装则回 503,不回落到"默认适配器"——把 GitLab 的投递交给 GitHub,比拒绝更糟。
- `produces: signal` 的适配器实现 `parse_signals(headers, body) -> list[signal]`,入口按 `ref + occurrence` 逐条去重后入队;一条重复不拖累其余。内置的 [alertmanager 适配器](../../plugins/builtin/adapters/alertmanager/plugin.yaml)就是 signal 型,接 Caddy、云雀、Grafana 也照 alertmanager 适配器的形状写,核心一行不改。
- `config_hint` 是清单告诉人"该去填哪个环境变量"的一个字符串;没配密钥时入口按它回 503,核心不维护来源清单。

当前内置:`github-app`(issues / issue_comment / pull_request,`comment.create` + `pr.open`)、`cnb`(议题 / 评论 / 合并请求,`comment.create` + `pr.open`)、`gitlab`(仅合并请求)、`alertmanager`(告警 → 信号)。GitLab 还没补回评与开 MR 的能力,所以不声明、也不接评论触发 —— 声明了却调不通的效果比不声明更糟。

### 来源声明

声明在清单,执行在插件,核心在加载期解释。理由和效果声明一样:控制台在对面进程没起来时也要讲得清它是什么。

```yaml
source:
  name: caddy                  # /webhook/<name> 按它分发
  label: Caddy                 # 页面上给人看的名字,缺省用 name
  produces: signal             # event | signal,缺省 event
  mentions: []                 # 评论触发词;空 = 这个来源不接评论触发
  config_hint: CADDY_WEBHOOK_TOKEN
```

判据全在加载期,各有自己的消息:

- `name` 与 [signal.normalize](../../engine/ingest/signal.py) 共用一份正则——两处不一致时,同一个名字会先在清单里通过、再到入队那一步被拒;
- 声明了 `webhook.receive` 却没有 `source` 块,以及反过来,都拒。前者的现状是"装上了却接不上":页面上它明明是启用的;
- 同一个来源名出现在两个清单里,发现阶段就拒——不必等第一条投递才炸;
- `source` 块里有不认识的键就拒,不静默丢掉。

进程外插件写不了实例属性,所以这几件事只能由清单回答——**一个 `endpoint` 插件因此也能声明自己是一个来源**,出现在来源目录里。实例属性(`source` / `mentions` / `produces`)只在清单没写时兜底;两边都写且不一致时加载期拒绝并指出是哪个字段。两处声明就是两处会漂移。

声明与方法现在都通到进程外。七件事各有一条 wire,复用既有的 `ExecuteTask`,任务名来自清单的 `tasks` 块,`metadata["source"]` 说明这是哪一件:

| 核心要的 | wire 上的方法名 | 缺省任务名 |
| --- | --- | --- |
| 配了吗 | `status` | `source.status` |
| 验签 | `verify` | 清单 `tasks.webhook.verify`,缺省 `webhook_verify` |
| 产事件 | `receive` | 清单 `tasks.webhook.receive`,缺省 `webhook_receive` |
| 产信号 | `signals` | 同上 |
| 代码从哪来 | `workspace` | `source.workspace` |
| 接着改哪个 PR | `read_pull` | `source.read_pull` |
| 已有的议题 | `list_issues` | `source.list_issues` |

形状与三处决定的理由见[来源适配器协议](../explanation/source-adapter-protocol.md) §4。两条要紧的:

- **body 过 wire 是 base64 的原始字节**。验签对原始字节算 HMAC,先 JSON 化再解析回来已经不是同一串,验签会静默地永远失败;
- **缺方法说得出"我不知道"**。远端回 `{"unsupported": true, "reason": ...}`,核心抛 `LookupError` 说同一句话——与进程内插件"没有这个方法"一个口径。

核心侧唯一的调用面在 [engine/ingest/source.py](../../engine/ingest/source.py) 的七个 `*_of()` 函数里,调用方不必知道对面在哪个进程里。

## 沙箱声明

沙箱是"agent 在哪台机器上跑"。核心只留 `local`(一条命令,进程与工作区都在本机);
别的执行面是一个 `sandbox.provide` 的包,声明在清单,执行在插件:

```yaml
name: sandbox-cnb
type: action
capabilities: [sandbox.provide]
sandbox:
  name: cnb                             # SANDBOX=<这个名字> 按它解析
  label: CNB                            # 页面上给人看的名字
  config_hint: GWEI_SANDBOX_CNB_REPO    # 还差配置时该去填哪个变量
```

- 有 `sandbox` 块就必须声明 `sandbox.provide`,反过来也一样,加载期都拒;
- 名字与 [signal.normalize](../../engine/ingest/signal.py) 共用一份正则;同一个名字两个清单抢,加载期拒;
- 清单与实例的 `name` 属性不一致时拒——清单是唯一声明源;
- 五个动作是 `prepare` / `handshake` / `invoke` / `fetch` / `entries`。进程外经既有 `ExecuteTask`,`metadata["sandbox"]` 说明是哪一件;文件与产物过 wire 是 base64 的原始字节,`handle` 对核心不透明;
- 核心侧唯一的调用面是 [engine/harness/sandbox.py](../../engine/harness/sandbox.py) 的五个 `*_of()`;
- `SANDBOX` 认不出的名字把可选的名字列出来,不回落 `local`。

合同与三处决定的理由见[沙箱提供者协议](../explanation/sandbox-provider-protocol.md)。当前内置两个提供者:[sandbox-cnb](../../plugins/builtin/actions/sandbox-cnb/plugin.yaml)(CNB 托管执行面)与 [sandbox-ssh](../../plugins/builtin/actions/sandbox-ssh/plugin.yaml)(常开的 ssh 会话)。

## 效果声明

`effects` 块声明插件能改什么、怎么撤、怎么验,由核心在加载期解析并校验,坏的直接拒绝注册。

```yaml
effects:
  comment.create:
    label: 在 Issue / PR 上发一条评论
    execute: { task: create_comment, args: [repo, issue_number, body] }
    undo: { task: delete_comment, kind: symmetric }
    window: { read: comment_present }
    verify:
      - { query: comment_exists, expect: "true" }
```

- `undo.kind`:`retained`(下游保留旧状态)或 `symmetric`(撤销作用在同一对象上)。
- `window.read` 声明读取来源,真窗口在运行期读出来。读出来有三种答案:有到期时间、凭旧状态存在(不设到期)、算不出到期(按次数或容量淘汰)。前两种照常可撤;只有"完全读不到"才按不可逆处理。
- 每条 verify 必须是 `{query, expect}`。
- `execute.args` 是参数名清单,核心保留下来当 intent 提供者的菜单(见 [变更单元契约](../explanation/change-unit-contract.md)):点一个没声明过的能力,后台只会把它记成阻断。
- 声明的能力必须同时列在 `capabilities` 里,否则注册即报错。
- 同名效果由多个插件声明时,`capabilities_priority` 高者优先;并列直接报错,不按注册顺序猜。

效果提供者实现 `execute` / `undo` / `window` / `verify` 四个方法;声明的解释权在核心(`registry.effect_decl`)。进程外插件同样实现这四个方法,协议层负责把阶段分派过去,见[效果四方法](#效果四方法与进程内提供者同名同语义);不实现也能用,`execute_task` 会收到带 `phase` 的 `params`。

适配器还负责代码从哪来,四件事各有各的方法:

| 方法 | 谁在用 | 拿不到时 |
| --- | --- | --- |
| `workspace_source(repo) -> harness.workspace.Source` | 交给 harness 之前把代码铺进工作区 | 抛错,本次运行如实报告"没开工" |
| `read_pull(repo, number)` | 话题上已有 PR 时接着改它(要分支与地址) | 抛错,当成"没有 PR" |
| `list_issues(repo, cursor="") -> IssuePage` | 仓库接进来时读一次它已有的议题 | 抛 `LookupError`,入口如实说"这个来源列不出来" |
| `mentions`(清单声明) | 评论里算不算叫了平台 | 空 = 不接评论触发 |

`list_issues` 是**可选**能力,不声明就是列不出来 —— 入口不会退回到"那就当它没有议题":两种 0 条在答复里分得开(`listed` 那一栏)。一页返回 `IssuePage(issues, cursor)`,游标不透明,核心只把它原样交还给同一个适配器;`cursor` 为空表示没有下一页。超时与 5xx 不能报成空页:那会让"读到一半"看起来像"读完了"。GitHub 与 CNB 内置适配器都实现了这一格。

`Source` 是 `archive_url` / `token` / `branch` 三样:一个能下整棵树的归档地址(不走 git 协议——有些网络里 `github.com` 连不上,API 还在)、一份只在平台这一侧用一次的凭证、一条基线分支。代码由**这条投递的来源**给:CNB 的议题进来,工作区里就是 CNB 的仓库,不会拿 GitHub App 去拉一个同名仓库。它不是能力、不进出口菜单,容器永远拿不到凭证。

`execute` 抛什么,决定失败怎么记账:认得出没碰到下游(构造请求就失败、下游明确拒绝 4xx)时抛 `engine.change_unit.EffectNotApplied`,单元记 `failed`(可重试);抛别的异常一律记 `unknown`(请求可能已经到了对面,要人去核)。分不清失败原因时抛普通异常记 `unknown`,不要记成可重试的 `failed`。

## 插件就是 MCP 的工具来源

没有单独的 MCP 插件清单:插件声明过的效果自动成为 MCP 工具,名字以 `.read` 结尾的能力自动成为只读工具。核心只做翻译 —— `tool_specs(registry)` 原是给沙箱里的 agent 看的出口清单,`/mcp` 的 `tools/list` 用的是同一份。

想给外面的 agent 加一个工具,加能力,不要加接口:例如内置插件 [`platform-mcp`](../../plugins/builtin/actions/platform-mcp/plugin.yaml) 声明 `changes.read` / `incidents.read` / `topic.read`,装上之后任何 MCP 客户端的工具清单里就多了这三样,查的是本机的账本与事故。

清单只有一份,但**看到什么取决于凭据**:`tools/list` 在 `tool_specs` 之上按调用方的权限筛一遍,效果要 `changes.execute`,只读能力要 `changes.read`(见[运行时参考](runtime.md#工具按凭据暴露))。所以加能力时不用声明"它属哪个权限":

- 改世界的效果天然落在 `changes.execute` 下 —— 它本来就只能通过出口走闸门;
- `*.read` 结尾的能力天然落在 `changes.read` 下;
- 真要一把单独的权限(例如 `secrets.read`),在 `engine/auth/keys.py` 的 `CAPABILITY_PERMISSIONS` 里点名,再往 `engine/auth/__init__.py` 的 `PERMISSIONS` 里加一条。

资源检查在这里:工具能作用在哪些下游目标,由提供者实例自己声明的 `binding` 决定(`registry.tool_bindings`)。插件不需要另写资源清单——实例挂在哪,它的能力就在哪;同一能力在 `local` 与 `remote` 上各有一个实例,资源和工具清单里就有两个目标。密钥上勾了哪些资源,就只看得见对应目标上的工具。只读能力通常声明不出目标,资源检查对它不适用。

只读能力拿到的是平台按身份定下的租户,忽略调用方写在参数里的值,防止越权。

界面右下角的[控制台助手](runtime.md#控制台助手)用同一份清单:按会话身份筛一遍,再由会话白名单收窄。给助手加能力就是加能力,不是加接口。

## OCI 离线制品

本地分发使用标准 OCI layout(`oci-layout`、`index.json`、内容寻址 blobs),插件 payload 是确定性 tar+gzip 层。metadata 列出根制品、每个 Manifest v3 的语义摘要和层摘要;Ed25519 签名覆盖根制品、OCI manifest 摘要与 metadata 摘要。安装前同时验证签名、每个 blob 的 SHA-256/大小、清单身份、归档路径和完整 Bundle 依赖闭包;非 Bundle 的外部制品只接受 `endpoint`,核心不导入包里的 Python 代码。

`LocalOCIInstaller` 不调用 Docker 或网络。每个 `name@version` 解到不可变版本目录,全部校验和复制完成后才原子替换 `installations.json`;校验、复制或状态写入失败时,活动 slot 仍指向旧版。重复安装同一版本返回 `changed=false`;升级保留旧版本目录,回滚只切换 slot。卸载把 slot 标为 `uninstalled`,不改变更账本,也不共享删除其他 slot 可能仍在使用的制品。

```bash
python scripts/oci_package.py build \
  --plugin-dir dist/leaf --plugin-dir dist/pack \
  --root pack@1.0.0 --private-key /secure/release-private.pem \
  --key-id official --output dist/offline-pack

python scripts/oci_package.py install \
  --package dist/offline-pack --install-root var/oci-install \
  --trusted-key official=/secure/official-public.pem

python scripts/oci_package.py rollback --install-root var/oci-install --slot pack
python scripts/oci_package.py uninstall --install-root var/oci-install --slot pack
```

公钥按 `keyId` 选择,未知 keyId、错误算法和签名覆盖内容不一致都拒绝;私钥不进入制品或仓库。安装后的 `installer.registry(slot)` 重新从活动版本目录构建 `ReleaseRegistry` 并验证全图,不依赖安装进程的内存。

默认 `docker-compose.override.yml` 与 `docker-compose.prod.yml` 都不挂 `/var/run/docker.sock`。只有核心内的本地 harness 确实要执行 `docker run` 时才显式叠加 `docker-compose.docker.yml`;OCI 安装不需要这个 override。

## 运行时接线

- `app.py` lifespan:装回持久化的启停决定 → `registry.discover()` → 接进程外插件 → `registry.launch()`,失败隔离;
- triage:persist 成功后 `hooks.apply("issue.triaged")`,再经 `intent.propose` 与效果单元回评;扩展点的 transform 结果真的进后面的步骤;
- `@gwei` 评论:配了 `HARNESS_COMMAND` 就直接交给 harness(先开事故、再跑、再收口),没配才走补丁建议路径;
- `incident.handle` 是"整场交给 agent"的接缝:有提供者时告警工作流先走它,没有才回落到 `intent.propose` + 应用效果。循环写在插件里([operator](../../plugins/builtin/agents/operator/plugin.py)),平台只提供出口:改世界的能力每次落一个变更单元,只读能力(`.read` 结尾)不落账。跑在进程外沙箱里的 harness 不经过这个接缝,它直接调[出口端点](runtime.md);
- `intent.propose` 有两个内置提供者:`intent-builder`(规则,默认)与 `intent-llm`(模型,优先级 -1,要用得自己调上来)。提供者声明 `wants_history = True` 时,工作流会额外给它该租户最近的账本结论;没人声明的部署不为查询付账本成本。模型拿不准就给空 effects,空效果是合法结论;
- fix:`patch.generated` transform → `comment.posting` veto 检查;补丁生成经 `registry.run_capability("patch.generate")`,无提供者时**不产出补丁**并点名日志(不回退直连——回退直连会让 PLUGINS_DISABLED=sensor-agent,fixer-agent 失效);
- 控制台助手的**循环**也是一个能力:`console.chat`。`engine/agent/provider.py` 的
  `build_agent()` 向注册表要一个提供者(默认实现是内置插件 `console-agent`),
  找不到就抛 `AgentUnavailable` 并点名该开哪个插件——不塞一个内置循环。会话、
  权限、待批、`MAX_ACTIONS`、审计、出口闸门都留在核心,插件只负责"给定会话与工具
  清单,给我一个能跑多步的 agent";
- 事件与 Hook 调用放在 DBOS step 内,恢复重放不重复执行。

## 测试

- `tests/test_integration/test_plugin_system.py`:清单解析、发现隔离、三索引、能力择优、事件 fan-out、Hook 三档。
- `tests/test_integration/test_plugin_api.py`:插件 API、widgets、页面资产与路径穿越防护。
- `tests/test_integration/test_capability_resolution.py`:按 (租户, 目标) 解析、不跨目标回退、同一清单多实例。
- `tests/test_integration/test_intent_llm.py`:模型提供者的正常路径、各类降级(不编)、菜单剔除、履历进提示词与 evidence。
- `tests/test_integration/test_plugin_enablement_runtime.py`:运行期启停改真实行为、未启用的插件也列得出来、决定活过重启、白名单写错点名、内置插件声明的能力真的调得通。
- `tests/test_integration/test_grpc_plugins.py`:真起一个 gRPC 服务端,覆盖能力解析、Hook 往返、超时隔离、连不上时的行为,以及 `deploy/grpc-plugin-demo` 的端到端跑通。
- `tests/test_integration/test_plugin_tenancy.py`:两层启停(租户关了别的租户照旧、租户开不了平台关掉的、写的是租户决定不是全局)、助手浮窗确实挂在一个插件上。
- `tests/test_integration/test_plugin_data.py`:数据声明的加载期判据(外部插件与 `host`)、没声明就没有会话、两参/三参 `execute_task` 都调得通,以及门控部分——策略确实把可见范围收到了本租户、受限角色写不进去。
- `tests/test_integration/test_grpc_effect_provider.py`:进程外插件当效果提供者——四方法与进程内一致、句柄往返、两种失败分得开、verify 不过照样回滚、示例插件跑完一条完整单元。
- `tests/test_integration/test_grpc_plugin_config.py`:清单声明的 scope 进配置表、启动后与改配置后推送、只推相关插件、拒收与缺项都说得出、没实现 `configure` 就不推。
- `tests/test_integration/test_oci_offline_installer.py`:断网安装、完整闭包、Ed25519 验签、blob 摘要、升级回滚、状态写入失败保旧版、卸载留账和默认无 Docker Socket。
- `tests/test_integration/test_plugin_detail.py`:详情独立降级、真实健康测试、配置与审计过滤、资源绑定立即生效、重启恢复和保存失败回退。
- `tests/test_integration/test_goals.py`、`tests/test_integration/test_harness_adapter.py`:SetupPlan 权限与真实 Issue 核验门禁、平台独立检查、PR 证据与未验证回评。