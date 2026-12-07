<script setup lang="ts">
import { useGoals } from '@gwei/core/composables/useGoals'
import { SettingsScopesApi } from '@gwei/core/api/client'
import { explainText } from '@gwei/core/api/explain'
import { useWorkspaces } from '@gwei/core/composables/useWorkspaces'

const {
  goal, goalOptions, plan, requests, loading, error, actionError, busy,
  refresh, recheck, requestAdmin, completeRequest,
} = useGoals()
const { can } = useAuth()
const { hrefFor: scopedTo } = useWorkspaces()
const pendingRequests = computed(() => requests.value.filter(item => item.status === 'pending'))
const canComplete = computed(() => can('changes.approve'))
const canWrite = computed(() => can('settings.write'))
const drafts = reactive<Record<string, Record<string, string>>>({})
const saving = ref('')

interface FormField { name: string; label: string; required?: boolean; secret?: boolean; multiline?: boolean; hint?: string }
interface SetupForm { scope?: string; route?: string; title?: string; fields?: FormField[] }
function formOf(step: { form: Record<string, unknown> }): SetupForm {
  return step.form as SetupForm
}
function draftValue(step: string, field: string): string {
  return drafts[step]?.[field] ?? ''
}
function setDraft(step: string, field: string, value: string) {
  if (!drafts[step]) drafts[step] = {}
  drafts[step][field] = value
}
async function saveForm(step: { id: string; form: Record<string, unknown> }) {
  const form = formOf(step)
  if (!form.scope || !canWrite.value) return
  const values = Object.fromEntries(Object.entries(drafts[step.id] || {}).filter(([, value]) => value !== ''))
  if (!Object.keys(values).length) {
    actionError.value = '先填写要修改的配置;留空不会覆盖原值'
    return
  }
  saving.value = step.id
  actionError.value = ''
  try {
    await SettingsScopesApi.put(form.scope, values)
    delete drafts[step.id]
    await recheck(step.id)
  } catch (reason) {
    actionError.value = explainText(reason)
  } finally {
    saving.value = ''
  }
}
const LABELS: Record<string, string> = {
  done: '已完成', pending: '待完成', blocked: '需要协助', unknown: '结果未知',
}
function statusClass(status: string) {
  return status === 'done' ? 'chip-ok' : status === 'blocked' || status === 'unknown' ? 'chip-warn' : ''
}
</script>

<template>
  <div class="space-y-5">
    <PageHeader
      title="开通向导"
      description="步骤、表单和检查来自启用的插件。页面不保存开通进度,每次都以真实检查为准。"
    >
      <template #actions>
        <form class="flex gap-2" @submit.prevent="refresh">
          <input
            v-model="goal"
            list="setup-goal-options"
            class="field w-56 font-mono text-[12px]"
            aria-label="Goal 名称"
            placeholder="选择或输入 Goal"
          />
          <datalist id="setup-goal-options">
            <option v-for="item in goalOptions" :key="item.goal" :value="item.goal">{{ item.title }}</option>
          </datalist>
          <button class="btn-outline btn-sm" type="submit" :disabled="loading">读取 Goal</button>
        </form>
      </template>
    </PageHeader>

    <ApiRequestError :error="error" title="读取 Goal 失败" :retry="() => refresh()" />
    <div v-if="actionError" class="callout callout-bad p-4">{{ actionError }}</div>

    <!-- 开通这一页的「交给 AI」:交出去的是这个 Goal 的当前计划,不是一段自己拼的步骤。
         写操作(凭据、插件授权、首次写)照旧在这张单子上由人做。 -->
    <AiHandOff
      :goal="`按开通向导完成「${goal}」:先做只读检查,再指出还缺什么`"
      :context="{ page: 'setup', goal_name: goal, steps: plan?.steps?.map((s) => ({ id: s.id, status: s.status })) ?? [] }"
    />

    <section v-if="plan" class="space-y-4">
      <div class="panel p-5">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div class="flex items-center gap-2">
              <h2 class="text-[15px] font-semibold">{{ plan.title }}</h2>
              <span v-if="plan.stale" class="chip chip-warn">检查结果已过期</span>
              <span v-else-if="plan.complete" class="chip chip-ok">全部完成</span>
            </div>
            <p class="mt-1 font-mono text-[11px] text-ink-faint">{{ plan.goal }} · {{ plan.checked_at }}</p>
          </div>
          <NuxtLink v-if="plan.recommended_action" :to="scopedTo(plan.recommended_action.route)" class="btn-solid btn-sm">
            {{ plan.recommended_action.label }}
          </NuxtLink>
        </div>
      </div>

      <article v-for="step in plan.steps" :key="step.id" class="panel p-5">
        <div class="flex items-start justify-between gap-3">
          <div>
            <div class="flex flex-wrap items-center gap-2">
              <h3 class="text-[13px] font-semibold">{{ step.title }}</h3>
              <span class="chip" :class="statusClass(step.status)">{{ LABELS[step.status] || step.status }}</span>
            </div>
            <p class="mt-1 text-[12px] text-ink-soft">{{ step.reason }}</p>
            <p v-if="step.requires.length" class="mt-1 text-[11px] text-ink-faint">依赖：{{ step.requires.join('、') }}</p>
          </div>
          <div class="flex shrink-0 gap-2">
            <button class="btn-outline btn-sm" :disabled="busy === 'check:' + step.id" @click="recheck(step.id)">
              {{ busy === 'check:' + step.id ? '重查中…' : '重新检查' }}
            </button>
            <button
              v-if="step.admin_permission && step.status === 'blocked'"
              class="btn-solid btn-sm"
              :disabled="busy === 'admin:' + step.id"
              @click="requestAdmin(step.id)"
            >
              请求管理员协助
            </button>
          </div>
        </div>
<div v-if="formOf(step).title && formOf(step).route" class="mt-3 border-t pt-3">
          <NuxtLink :to="scopedTo(formOf(step).route || '/setup')" class="inline-flex items-center gap-1.5 text-[12px] font-medium text-ink-soft hover:text-ink">
            {{ formOf(step).title }} <AppIcon name="arrow-right" :size="12" />
          </NuxtLink>
        </div>
        <div v-if="formOf(step).fields?.length" class="mt-3 border-t pt-3">
          <div class="grid gap-3 md:grid-cols-2">
            <label v-for="field in formOf(step).fields" :key="field.name" class="block text-[11.5px]">
              <span class="font-medium">{{ field.label }}<span v-if="field.required" class="text-coral"> *</span></span>
              <span v-if="field.hint" class="ml-1 text-ink-faint">{{ field.hint }}</span>
              <textarea v-if="field.multiline" rows="3" class="field-area mt-1 w-full font-mono text-[12px]" :value="draftValue(step.id, field.name)" :placeholder="field.secret ? '已设置时留空不修改' : ''" :disabled="!canWrite" @input="setDraft(step.id, field.name, ($event.target as HTMLTextAreaElement).value)" />
              <input v-else class="field mt-1 w-full" :type="field.secret ? 'password' : 'text'" :value="draftValue(step.id, field.name)" :placeholder="field.secret ? '已设置时留空不修改' : ''" :disabled="!canWrite" @input="setDraft(step.id, field.name, ($event.target as HTMLInputElement).value)">
            </label>
          </div>
          <button class="btn-solid btn-sm mt-3" :disabled="!canWrite || saving === step.id" :title="canWrite ? '保存并重新检查真实状态' : '需要 settings.write'" @click="saveForm(step)">
            {{ saving === step.id ? '保存并检查中…' : '保存并重新检查' }}
          </button>
        </div>
      </article>
    </section>

    <section v-else-if="!loading && !error" class="panel p-8 text-center text-[12.5px] text-ink-faint">
      当前没有启用插件声明这个 Goal。可以先到插件页安装并启用来源能力包。
    </section>

    <section id="requests" class="space-y-3 border-t pt-5">
      <div class="flex items-center justify-between">
        <h2 class="text-[13px] font-semibold">管理员协作请求</h2>
        <span class="eyebrow">{{ pendingRequests.length }} 待处理</span>
      </div>
      <p v-if="!pendingRequests.length" class="text-[12px] text-ink-faint">没有待处理请求。</p>
      <article v-for="item in pendingRequests" :key="item.id" class="panel flex items-center justify-between gap-3 p-4">
        <div>
          <p class="font-mono text-[12px] font-medium">{{ item.goal }} / {{ item.step }}</p>
          <p class="mt-1 text-[11.5px] text-ink-soft">需要 {{ item.permission }} · {{ item.created_at }}</p>
        </div>
        <button
          class="btn-outline btn-sm shrink-0"
          :disabled="!canComplete || busy === 'complete:' + item.id"
          :title="canComplete ? '标记请求已处理' : '需要 changes.approve'"
          @click="completeRequest(item.id)"
        >
          标记完成
        </button>
      </article>
    </section>
  </div>
</template>
