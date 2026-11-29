// packages/core/composables/useAiRuns.ts
//
// AI Run 的列表与详情。放行、暂停、停止都是一次调用一个状态,前端不拼任何
// 「批准后就不会再问」的语义 —— 那是引擎风险链的事,这里只如实展示事件流。
import { AiRunsApi } from '../api/client'
import { explainText } from '../api/explain'
import type { components } from '../api/schema'

type Run = components['schemas']['AIRunDTO']

const STATUS: Record<string, { label: string; cls: string }> = {
  planned: { label: '待执行', cls: 'chip-info' },
  running: { label: '执行中', cls: 'chip-info' },
  waiting_human: { label: '等你放行', cls: 'chip-warn' },
  paused: { label: '已暂停', cls: '' },
  completed: { label: '已完成', cls: 'chip-ok' },
  failed: { label: '已失败', cls: 'chip-bad' },
  stopped: { label: '已停止', cls: '' },
}
export const runStatusMeta = (status: string) => STATUS[status] ?? { label: status, cls: '' }

const STEP_STATUS: Record<string, { label: string; cls: string }> = {
  pending: { label: '未开始', cls: '' },
  running: { label: '执行中', cls: 'chip-info' },
  done: { label: '完成', cls: 'chip-ok' },
  awaiting_human: { label: '等你放行', cls: 'chip-warn' },
  failed: { label: '失败', cls: 'chip-bad' },
}
export const stepStatusMeta = (status: string) => STEP_STATUS[status] ?? { label: status, cls: '' }

const EVENT_LABEL: Record<string, string> = {
  'plan.created': '计划生成',
  'plan.revised': '计划修订',
  'run.started': '开始执行',
  'run.completed': '执行完成',
  'run.paused': '已暂停',
  'run.stopped': '已停止',
  'run.resume': '已恢复',
  'step.started': '步骤开始',
  'step.finished': '步骤结束',
  'step.risk_checkpoint': '风险检查点',
  'step.rejected': '步骤被拒',
  'step.approved': '人工放行(仅这一次)',
}

export function useAiRuns(options: { auto?: boolean } = {}) {
  const useMock = useRuntimeConfig().public.useMock === true
  const runs = ref<Run[]>([])
  const loading = ref(false)
  const error = ref<unknown>(null)
  const busy = ref('')

  async function refresh() {
    loading.value = true
    error.value = null
    if (useMock) {
      runs.value = []
      loading.value = false
      return
    }
    try {
      const data = await AiRunsApi.list()
      runs.value = data.items
    } catch (e) {
      error.value = e
    } finally {
      loading.value = false
    }
  }

  async function act(id: string, action: 'execute' | 'pause' | 'resume' | 'stop' | 'approve') {
    busy.value = action + ':' + id
    try {
      const updated = await (AiRunsApi as any)[action](id)
      const index = runs.value.findIndex(r => r.id === id)
      if (index >= 0) runs.value[index] = updated
      return updated as Run
    } finally {
      busy.value = ''
    }
  }

  /** 计划修订:替换未执行步骤。参数形状由引擎校验,错误原样回给页面。 */
  async function revise(id: string, steps: unknown[]) {
    busy.value = 'revise:' + id
    try {
      const updated = await AiRunsApi.revise(id, steps)
      const index = runs.value.findIndex(r => r.id === id)
      if (index >= 0) runs.value[index] = updated
      return updated as Run
    } finally {
      busy.value = ''
    }
  }

  /** 交给 AI:有 ai.plan 时留空 steps 由模型出计划;拿不到就明确报错。
   *
   * `context` 是这一页的当前对象:页面说清自己在看什么,模型才谈得上理解它。
   */
  async function handOff(
    goal: string,
    steps?: unknown[],
    context?: Record<string, unknown>,
    binding?: string,
  ) {
    busy.value = 'create'
    error.value = null
    try {
      const created = await AiRunsApi.create({ goal, steps, context, binding })
      runs.value = [created as Run, ...runs.value]
      return created as Run
    } catch (e) {
      error.value = e
      return null
    } finally {
      busy.value = ''
    }
  }

  // 只在页面里列 Run 时才需要那一份清单;只做「交给 AI」入口的组件不必先拉。
  if (import.meta.client && options.auto !== false) onMounted(refresh)
  return { runs, loading, error, busy, refresh, act, revise, handOff }
}

export { EVENT_LABEL as aiRunEventLabel }
export function explainRunError(e: unknown): string {
  return explainText(e)
}
