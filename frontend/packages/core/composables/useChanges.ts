import { onMounted, ref } from 'vue'
import { ChangesApi } from '../api/client'
import { explainError } from '../api/explain'
import { mockChanges } from '../mock'
import type { ChangeRow } from '../types/changes'

/**
 * `scope` 是下游目标(binding)。给了就只读那一个 —— 服务器详情页链过来时用它,
 * 让人看到的不是全站的账,是这台机器动过什么。
 */
export function useChanges(scope?: () => string) {
  const useMock = useRuntimeConfig().public.useMock === true
  const items = ref<ChangeRow[]>([])
  const total = ref(0)
  const loading = ref(true)
  const error = ref<string | null>(null)
  const rollingBack = ref<string | null>(null)

  /**
   * 读一页账本。`binding` 是下游目标(哪台机器 / 哪个集群),给了就只读那一个 ——
   * 服务器详情页链过来时用它,免得人在全量账本里自己找。
   */
  async function refresh(verdict?: string, binding?: string) {
    // 不给 binding 就沿用这次读取的范围:点一次「刷新」不该把范围悄悄放大成全站。
    const wanted = binding === undefined ? scope?.() || undefined : binding || undefined
    loading.value = true
    error.value = null
    try {
      if (useMock) {
        const rows = wanted ? mockChanges.filter(r => r.binding === wanted) : mockChanges
        items.value = verdict ? rows.filter(r => r.verdict === verdict) : rows
        total.value = items.value.length
        return
      }
      const data = await ChangesApi.list({ verdict, binding: wanted, limit: 200 })
      items.value = data.items
      total.value = data.total
    } catch (e) {
      const why = explainError(e)
      error.value = `${why.message} ${why.next}`.trim()
    } finally {
      loading.value = false
    }
  }

  /**
   * 撤一次变更。返回是否真的撤了 —— 调用方靠它决定抽屉关不关:
   * 无论成败都关,人会以为已经撤了。
   */
  async function rollback(id: string): Promise<boolean> {
    if (rollingBack.value) return false
    rollingBack.value = id
    error.value = null
    try {
      if (!useMock) await ChangesApi.rollback(id, '人工回滚')
      await refresh()
      return true
    } catch (e) {
      const why = explainError(e)
      error.value = `${why.message} ${why.next}`.trim()
      return false
    } finally {
      rollingBack.value = null
    }
  }

  onMounted(() => refresh(undefined, scope?.() || undefined))

  return { items, total, loading, error, rollingBack, refresh, rollback }
}
