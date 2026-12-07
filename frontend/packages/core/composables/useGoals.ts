import { GoalsApi } from '../api/client'
import { explainText } from '../api/explain'
import type { components } from '../api/schema'

type Plan = components['schemas']['SetupPlanDTO']
type AdminRequest = components['schemas']['AdminRequestDTO']
type GoalOption = components['schemas']['SetupGoalDTO']

export function useGoals() {
  const route = useRoute()
  const useMock = useRuntimeConfig().public.useMock === true
  // 不带 ?goal= 时先问后端有哪些 Goal。默认值不能写死某个插件的目标名:
  // 插件改名或换成另一个来源插件,写死的那个名字就只剩下 404。
  const goal = ref(String(route.query.goal || ''))
  const goalOptions = ref<GoalOption[]>([])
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
    // Goal 名字由页面显式给出时用它;没给就取启用插件声明的第一条。
    try {
      if (!goal.value) {
        // 每次都重问:用户可能刚在插件页启用了一个来源,重试就该看见它。
        goalOptions.value = await GoalsApi.list()
        const first = goalOptions.value[0]
        if (!goal.value && first) goal.value = first.goal
      }
    } catch (reason) {
      error.value = reason
      loading.value = false
      return
    }
    if (!goal.value) {
      plan.value = null
      try {
        requests.value = await GoalsApi.requests()
      } catch {
        // 管理员协作请求是附加信息,读不到不冒充 Goal 读取失败。
      }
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
      actionError.value = explainText(e)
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
      actionError.value = explainText(e)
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
      actionError.value = explainText(e)
    } finally {
      busy.value = ''
    }
  }

  // 只在客户端取一次;输入框改了不自动发请求,点「读取 Goal」才重新读。
  if (import.meta.client) {
    refresh()
    watch(
      () => route.query.goal,
      (value) => {
        const next = String(value || '')
        if (next && next !== goal.value) {
          goal.value = next
          refresh()
        }
      },
    )
  }
  return {
    goal, goalOptions, plan, requests, loading, error, actionError, busy,
    refresh, recheck, requestAdmin, completeRequest,
  }
}
