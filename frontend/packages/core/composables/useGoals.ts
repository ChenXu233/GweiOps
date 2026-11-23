import { GoalsApi } from '../api/client'
import type { components } from '../api/schema'

type Plan = components['schemas']['SetupPlanDTO']
type AdminRequest = components['schemas']['AdminRequestDTO']

export function useGoals() {
  const route = useRoute()
  const useMock = useRuntimeConfig().public.useMock === true
  const goal = ref(String(route.query.goal || 'source-connect'))
  const plan = ref<Plan | null>(null)
  const requests = ref<AdminRequest[]>([])
  const loading = ref(false)
  const error = ref<unknown>(null)
  const actionError = ref('')
  const busy = ref('')

  async function refresh() {
    loading.value = true
    error.value = null
    if (useMock) {
      plan.value = null
      requests.value = []
      loading.value = false
      return
    }
    const [planResult, requestResult] = await Promise.allSettled([
      GoalsApi.plan(goal.value),
      GoalsApi.requests(),
    ])
    if (planResult.status === 'fulfilled') plan.value = planResult.value
    else error.value = planResult.reason
    if (requestResult.status === 'fulfilled') requests.value = requestResult.value
    loading.value = false
  }

  async function recheck(step: string) {
    busy.value = 'check:' + step
    actionError.value = ''
    try {
      plan.value = await GoalsApi.recheck(goal.value, step)
    } catch (e) {
      actionError.value = e instanceof Error ? e.message : String(e)
    } finally {
      busy.value = ''
    }
  }

  async function requestAdmin(step: string) {
    busy.value = 'admin:' + step
    actionError.value = ''
    try {
      await GoalsApi.requestAdmin(goal.value, step)
      requests.value = await GoalsApi.requests()
    } catch (e) {
      actionError.value = e instanceof Error ? e.message : String(e)
    } finally {
      busy.value = ''
    }
  }

  async function completeRequest(id: string) {
    busy.value = 'complete:' + id
    actionError.value = ''
    try {
      await GoalsApi.completeRequest(id)
      requests.value = await GoalsApi.requests()
    } catch (e) {
      actionError.value = e instanceof Error ? e.message : String(e)
    } finally {
      busy.value = ''
    }
  }

  if (import.meta.client) watch(goal, refresh, { immediate: true })
  return { goal, plan, requests, loading, error, actionError, busy, refresh, recheck, requestAdmin, completeRequest }
}
