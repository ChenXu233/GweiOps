// packages/core/api/client.ts
//
// 接口调用点。路径与响应体类型全部来自 ../../../contracts/openapi.json,
// 新增端点只要引擎声明了 response_model,这里就不用再手写一遍类型。
import { api } from './typed'
import type { IssueBoard, IssueTimeline } from '../types/issues'
import type { Plugin, Repo, TeamSettings } from '../types/repos'
import type { PluginManifestDTO, PluginWidgetDTO } from '../types/plugin'
import type { ChangeDetail, ChangeList } from '../types/changes'

export const ChangesApi = {
  list: (params?: { verdict?: string; binding?: string; limit?: number }) =>
    api.get('/api/changes', { query: params }),
  get: (id: string) => api.get('/api/changes/{unit_id}', { path: { unit_id: id } }),
  rollback: (id: string, reason?: string) =>
    api.post('/api/changes/{unit_id}/rollback', { path: { unit_id: id }, query: { reason } }),
  approve: (id: string, reason?: string) =>
    api.post('/api/changes/{unit_id}/approve', { path: { unit_id: id }, query: { reason } }),
  veto: (id: string, reason?: string) =>
    api.post('/api/changes/{unit_id}/veto', { path: { unit_id: id }, query: { reason } }),
}

export const IssuesApi = {
  // 一个议题的全部证据。三个状态与分段都由后端给,前端不拼。
  timeline: (id: string) =>
    api.get('/api/issues/{issue_id}/timeline', { path: { issue_id: id } }),
  // 首页那张板:三段、三个数。空在第一个议题之前也是一次安排,不是错误。
  // project / repo 是范围闸的两档(项目、仓库),不给就是整个工作区。
  board: (params?: { limit?: number; project?: string; repo?: string }) =>
    api.get('/api/board', { query: params }),
  // 接着这条线再改一轮:话题与分支不变,PR 不会新开。
  continueRound: (id: string, instruction: string) =>
    api.post('/api/issues/{issue_id}/continue', {
      path: { issue_id: id },
      body: { instruction },
    }),
}

// 工作区 = 租户在控制台的名字。它是所有数据的边界:议题、账本、配置、密钥、
// 成员都落在它里面。跨工作区不共享一条账,所以列表页永远从"在哪个工作区"开始。
export const WorkspacesApi = {
  list: () => api.get('/api/workspaces'),
}

/** 首屏元数据只有一个读取入口;工作区段由 scopePath 自动补齐。 */
export const BootstrapApi = {
  get: () => api.get('/api/bootstrap'),
}

// 仓库与项目都只属于一个工作区,而工作区在路径里(typed.ts 的 scopePath 补),
// 所以这两个调用点不带参数:位置就是身份,不是筛选项。
//
// 仓库是**接入**进来的,不由投递自己长出来:接什么、接哪家的、什么时候不再管,
// 都是人在仓库页做的三个动作。仓库全名带斜杠,这里按路径段拆开传
// (`acme/api` → owner=acme, name=api),GitLab 的子组照样能接。
export const ReposApi = {
  list: () => api.get('/api/repos'),
  // 这个部署能接哪些来源 —— 由装着的适配器答,前端不维护一张平台表
  sources: () => api.get('/api/repos/sources'),
  connect: (source: string, fullName: string) =>
    api.put('/api/repos/{source}/{owner}/{name}', {
      path: { source, ...splitFullName(fullName) },
    }),
  // 解除接入。议题与账本行留着:账是发生过的事
  disconnect: (source: string, fullName: string) =>
    api.delete('/api/repos/{source}/{owner}/{name}', {
      path: { source, ...splitFullName(fullName) },
    }),
  // 再读一次这个仓库已有的议题。接入那一刻读过一次,这条是给人补的
  pullIssues: (source: string, fullName: string) =>
    api.post('/api/repos/{source}/{owner}/{name}/issues', {
      path: { source, ...splitFullName(fullName) },
    }),
  attach: (source: string, fullName: string, project: string) =>
    api.put('/api/repos/{source}/{owner}/{name}/project', {
      path: { source, ...splitFullName(fullName) },
      body: { project },
    }),
}

/** `acme/api` → { owner: 'acme', name: 'api' };子组 `group/sub/repo` 也照这样拆。 */
export function splitFullName(fullName: string): { owner: string; name: string } {
  const parts = fullName.trim().split('/').filter(Boolean)
  if (parts.length < 2) {
    throw new Error(`仓库全名要写成 \`所有者/名字\`${fullName ? `:${fullName}` : ''}`)
  }
  const name = parts[parts.length - 1] ?? ''
  return { owner: parts.slice(0, -1).join('/'), name }
}

// 项目 = 仓库上面那一级。范围闸的中间档,也是项目级配置与凭据将来要落的地方。
export const ProjectsApi = {
  list: () => api.get('/api/projects'),
}

export const PluginsApi = {
  list: () => api.get('/api/plugins'),
  // engine 原始清单(含 capabilities/widgets/pages 声明、enabled 状态)
  manifests: () => api.get('/api/plugins'),
  widgets: (slot: string) => api.get('/api/plugins/widgets', { query: { slot } }),
  enable: (name: string) =>
    api.post('/api/plugins/{name}/enable', { path: { name } }),
  disable: (name: string) =>
    api.post('/api/plugins/{name}/disable', { path: { name } }),
  detail: (name: string) => api.get('/api/plugins/{name}/detail', { path: { name } }),
  test: (name: string) => api.post('/api/plugins/{name}/test', { path: { name } }),
  bind: (name: string, binding: string) =>
    api.put('/api/plugins/{name}/binding', { path: { name }, body: { binding } }),
  rescan: () => api.post('/api/plugins/rescan'),
}

export const GoalsApi = {
  list: () => api.get('/api/goals'),
  plan: (goal: string) => api.get('/api/goals/{goal}/plan', { path: { goal } }),
  recheck: (goal: string, step: string) =>
    api.post('/api/goals/{goal}/steps/{step_id}/recheck', {
      path: { goal, step_id: step },
      body: {},
    }),
  requests: async () => (await api.get('/api/goals/requests')).items,
  requestAdmin: (goal: string, step: string) =>
    api.post('/api/goals/{goal}/steps/{step_id}/admin-requests', {
      path: { goal, step_id: step },
      body: {},
    }),
  completeRequest: (id: string) =>
    api.post('/api/goals/requests/{request_id}/complete', {
      path: { request_id: id },
      body: {},
    }),
}

// AI Run:「交给 AI 做一次」的结构化载体。创建可以是结构化 steps,也可以交给
// ai.plan 提供者;放行检查点走 changes.approve,批准一次不批准永远。
export const AiRunsApi = {
  list: () => api.get('/api/ai/runs'),
  get: (id: string) => api.get('/api/ai/runs/{run_id}', { path: { run_id: id } }),
  // context 是「这一页在看什么」:页面给,引擎原样交给计划者,也留在 Run 上。
  create: (body: {
    goal: string
    steps?: unknown[]
    context?: Record<string, unknown>
    binding?: string
  }) => api.post('/api/ai/runs', { body }),
  execute: (id: string) => api.post('/api/ai/runs/{run_id}/execute', { path: { run_id: id } }),
  pause: (id: string) => api.post('/api/ai/runs/{run_id}/pause', { path: { run_id: id } }),
  resume: (id: string) => api.post('/api/ai/runs/{run_id}/resume', { path: { run_id: id } }),
  stop: (id: string) => api.post('/api/ai/runs/{run_id}/stop', { path: { run_id: id } }),
  approve: (id: string) => api.post('/api/ai/runs/{run_id}/approve', { path: { run_id: id } }),
  revise: (id: string, steps: unknown[]) =>
    api.post('/api/ai/runs/{run_id}/plan', { path: { run_id: id }, body: { steps } }),
}

// 持续自动化:「以后自动执行」的那条路。提议不放权,批准是另一条权限
// (automation.manage),撤销是终局。放行只覆盖 human,不覆盖 block 与 high。
export const AutomationsApi = {
  list: () => api.get('/api/automations'),
  get: (id: string) => api.get('/api/automations/{automation_id}', { path: { automation_id: id } }),
  propose: (body: {
    capabilities: string[]
    reason: string
    binding?: string
    origin_run?: string
    max_actions?: number
    window_hours?: number
  }) => api.post('/api/automations', { body }),
  approve: (id: string, reason?: string) =>
    api.post('/api/automations/{automation_id}/approve', {
      path: { automation_id: id },
      body: { reason: reason ?? '' },
    }),
  pause: (id: string, reason?: string) =>
    api.post('/api/automations/{automation_id}/pause', {
      path: { automation_id: id },
      body: { reason: reason ?? '' },
    }),
  revoke: (id: string, reason?: string) =>
    api.post('/api/automations/{automation_id}/revoke', {
      path: { automation_id: id },
      body: { reason: reason ?? '' },
    }),
}

export const BundlesApi = {
  list: () => api.get('/api/plugins/bundles'),
  install: (release: string) => api.post('/api/plugins/bundles/install', { body: { release } }),
}

// 通用资源:服务器、进程、服务、容器、端口都是 kind。页面按 kind 筛,不新造接口。
// `inventory` 是只读采集本身 —— 它改的是平台里的清单,不是服务器上的东西。
export const ResourcesApi = {
  list: (kind?: string) => api.get('/api/resources', { query: { kind } }),
  get: (id: string) => api.get('/api/resources/{resource_id}', { path: { resource_id: id } }),
  discover: () => api.post('/api/resources/discovery', { body: { scope: 'inventory-ssh' } }),
}

// 出口清单:这个身份够得着的能力。与 /mcp 的 tools/list 同一条判据 ——
// 够不着的工具根本不出现,所以"清单里没有"与"我没权限"要分开说。
export interface ExitSpec {
  type?: string
  function?: { name?: string; description?: string }
}

export const AgentApi = {
  // 引擎这一条没声明 response_model(它回的是拼出来的字典),所以类型在这里收一次:
  // 形状由 engine/api/routes/agent.py 的 list_exits 决定。
  exits: async (): Promise<{ tools: ExitSpec[]; resources: string[] }> => {
    const raw = await api.get('/api/agent/exits')
    const payload = raw as { tools?: ExitSpec[]; resources?: string[] }
    return { tools: payload.tools ?? [], resources: payload.resources ?? [] }
  },
}

export const MetricsApi = {
  list: (prefix?: string) => api.get('/api/metrics', { query: { prefix } }),
}

export const SettingsApi = {
  get: () => api.get('/api/settings'),
}

// 插件/接入层声明的配置项——回显规则由每个字段自己声明,前端不猜。
// put 的响应里带 push_error:值已经存下了,但推送失败。存储与推送要分开看。
export const SettingsScopesApi = {
  list: () => api.get('/api/settings/scopes'),
  put: (scope: string, values: Record<string, string>) =>
    api.put('/api/settings/scopes/{scope_name}', {
      path: { scope_name: scope },
      body: { values },
    }),
}

// MCP 接入用的密钥。明文只在签发响应里出现一次,列表永远只有 hint。
// resources / tools 两份清单来自引擎:签密钥时挑的就是它们,前端不自己编。
export const ApiKeysApi = {
  list: () => api.get('/api/keys'),
  issue: (body: {
    name: string
    permissions: string[]
    tools?: string[]
    bindings?: string[]
    expires_at?: string
  }) => api.post('/api/keys', { body }),
  revoke: (id: string) => api.delete('/api/keys/{key_id}', { path: { key_id: id } }),
  resources: () => api.get('/api/keys/resources'),
  tools: () => api.get('/api/keys/tools'),
}

// 发布配置:租户默认(key=*)与仓库行(key=owner/repo),value 是一份 JSON 声明。
// 生效值(effective)由引擎按四层合并算好,页面只展示、不自己拼。
export const ReleaseSettingsApi = {
  get: () => api.get('/api/settings/release'),
  putTenantDefault: (values: Record<string, string>) =>
    api.put('/api/settings/release/tenant-default', { body: { values } }),
  putRepo: (repo: string, values: Record<string, string>) =>
    api.put('/api/settings/release/repos/{repo_full_name}', {
      path: { repo_full_name: repo },
      body: { values },
    }),
  deleteTenantDefault: () => api.delete('/api/settings/release/tenant-default'),
  deleteRepo: (repo: string) =>
    api.delete('/api/settings/release/repos/{repo_full_name}', {
      path: { repo_full_name: repo },
    }),
}

export const HealthApi = {
  get: () => api.get('/api/health'),
}

// 类型再导出:调用方需要注解时不必自己去找 schema
export type {
  ChangeDetail,
  ChangeList,
  IssueBoard,
  IssueTimeline,
  Plugin,
  PluginManifestDTO,
  PluginWidgetDTO,
  Repo,
  TeamSettings,
}