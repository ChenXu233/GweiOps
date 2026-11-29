// packages/core/composables/useAutomations.ts
//
// 持续自动化 = 「以后自动执行」。它与「做一次」是两条路:提议只是写下来,
// 批准是另一条权限(automation.manage),撤销是终局。页面上不出现"一键全自动"。
import { AutomationsApi } from '../api/client'
import { explainText } from '../api/explain'
import type { components } from '../api/schema'

type Automation = components['schemas']['AutomationDTO']

const STATUS: Record<string, { label: string; cls: string; hint: string }> = {
  proposed: { label: '待评审', cls: 'chip-warn', hint: '写下来了,还没有放权' },
  active: { label: '生效中', cls: 'chip-ok', hint: '这一类变更在这个窗口里不再找人' },
  paused: { label: '已暂停', cls: '', hint: '暂停不放行;恢复要再批准一次' },
  revoked: { label: '已撤销', cls: 'chip-bad', hint: '撤销是终局:要恢复就重新提一份' },
}
export const automationStatusMeta = (status: string) =>
  STATUS[status] ?? { label: status, cls: '', hint: '' }

export function useAutomations(options: { auto?: boolean } = {}) {
  const useMock = useRuntimeConfig().public.useMock === true
  const items = ref<Automation[]>([])
  const loading = ref(false)
  const error = ref<unknown>(null)
  const busy = ref('')
  const actionError = ref('')

  async function refresh() {
    loading.value = true
    error.value = null
    if (useMock) {
      items.value = []
      loading.value = false
      return
    }
    try {
      items.value = (await AutomationsApi.list()).items
    } catch (e) {
      error.value = e
    } finally {
      loading.value = false
    }
  }

  /** 提一份。提议不放权:落下来是 proposed,等一个够权限的人批。 */
  async function propose(body: {
    capabilities: string[]
    reason: string
    binding?: string
    origin_run?: string
    max_actions?: number
    window_hours?: number
  }): Promise<Automation | null> {
    busy.value = 'propose'
    actionError.value = ''
    try {
      const created = await AutomationsApi.propose(body)
      items.value = [created, ...items.value]
      return created
    } catch (e) {
      actionError.value = explainText(e)
      return null
    } finally {
      busy.value = ''
    }
  }

  async function act(
    id: string,
    action: 'approve' | 'pause' | 'revoke',
    reason = '',
  ): Promise<Automation | null> {
    busy.value = `${action}:${id}`
    actionError.value = ''
    try {
      const updated = await AutomationsApi[action](id, reason)
      const index = items.value.findIndex((item) => item.id === id)
      if (index >= 0) items.value[index] = updated
      return updated
    } catch (e) {
      actionError.value = explainText(e)
      return null
    } finally {
      busy.value = ''
    }
  }

  // 只提议的地方不必先拉一遍清单:那一次请求没人看。
  if (import.meta.client && options.auto !== false) onMounted(refresh)
  return { items, loading, error, busy, actionError, refresh, propose, act }
}
