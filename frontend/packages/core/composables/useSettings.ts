import { ref } from 'vue'
import { SettingsApi } from '../api/client'
import { explainError } from '../api/explain'
import { mockTeamSettings } from '../mock'
import type { TeamSettings } from '../types/repos'

export function useSettings() {
  const useMock = useRuntimeConfig().public.useMock === true
  const data = ref<TeamSettings | null>(null)
  const loading = ref(true)
  /** 人话:读失败要让页面说得出原因,不是写死一句「确认引擎在跑」 */
  const error = ref('')

  async function fetch() {
    loading.value = true
    error.value = ''
    try {
      data.value = useMock ? mockTeamSettings : await SettingsApi.get()
    } catch (e) {
      const why = explainError(e)
      error.value = `${why.message} ${why.next}`.trim()
    } finally {
      loading.value = false
    }
  }

  if (import.meta.client) fetch()

  return { data, loading, error, refresh: fetch }
}
