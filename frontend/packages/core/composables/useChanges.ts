import { onMounted, ref } from 'vue'
import { ChangesApi } from '../api/client'
import { explainError } from '../api/explain'
import { mockChanges } from '../mock'
import type { ChangeRow } from '../types/changes'

export function useChanges() {
  const useMock = useRuntimeConfig().public.useMock === true
  const items = ref<ChangeRow[]>([])
  const total = ref(0)
  const loading = ref(true)
  const error = ref<string | null>(null)
  const rollingBack = ref<string | null>(null)

  async function refresh(verdict?: string) {
    loading.value = true
    error.value = null
    try {
      if (useMock) {
        items.value = verdict ? mockChanges.filter(r => r.verdict === verdict) : mockChanges
        total.value = items.value.length
        return
      }
      const data = await ChangesApi.list({ verdict, limit: 200 })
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

  onMounted(() => refresh())

  return { items, total, loading, error, rollingBack, refresh, rollback }
}
