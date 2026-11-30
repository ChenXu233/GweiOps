<script setup lang="ts">
// 目标(binding)是引用,不是名字:翻成共享清单里的对象名。
import { useDomainTargets } from '@gwei/core/composables/useDomainTargets'

const { labelFor: targetLabel } = useDomainTargets()
// AI Run:全站「交给 AI」的落点。
//
// 一句话交给 AI(生成计划并执行,关键点停下等人);也可以直接提交结构化步骤。
// 三种语义的分界在这里如实呈现:「做一次」的权限只覆盖本次计划;「以后自动」是
// 另一份记录、另一条权限(automation.manage),在下面那一块单独评审。
// 「只给建议」不需要单独入口 —— 计划与只读检查本来就不改世界。
import { useAiRuns, runStatusMeta, explainRunError } from '@gwei/core/composables/useAiRuns'
import {
  useAutomations,
  automationStatusMeta,
} from '@gwei/core/composables/useAutomations'
import type { components } from '@gwei/core/api/schema'
import { useWorkspaces } from '@gwei/core/composables/useWorkspaces'

type Run = components['schemas']['AIRunDTO']

const { hrefFor: scopedTo } = useWorkspaces()
const { runs, loading, error, busy, refresh, act, revise, handOff } = useAiRuns()
const {
  items: automations,
  loading: automationsLoading,
  error: automationError,
  busy: automationBusy,
  actionError: automationActionError,
  refresh: refreshAutomations,
  act: actOnAutomation,
  propose,
} = useAutomations()
const { can } = useAuth()

// 批准持续自动化是另一条权限;它不在任何一次 Run 上,AI 也拿不到这条工具。
const canReviewAutomation = computed(() => can('automation.manage'))
const automationBusyOf = (id: string) =>
  ['approve', 'pause', 'revoke'].some((action) => automationBusy.value === action + ':' + id)

async function onAutomation(id: string, action: 'approve' | 'pause' | 'revoke') {
  await actOnAutomation(id, action)
}

/** 抽屉里"把这次改世界的几步提成持续自动化":只是提一份,批准仍在下面那块。 */
async function onProposeFromRun(body: { capabilities: string[]; reason: string }) {
  const created = await propose({
    capabilities: body.capabilities,
    reason: body.reason,
    binding: selected.value?.binding || '',
    origin_run: selected.value?.id || '',
  })
  if (created) selected.value = null
}

// 直接在这里提一份。范围、目标、额度都由人写:提议那一侧不猜。
const proposal = reactive({ capabilities: '', reason: '', binding: '', max_actions: 20, window_hours: 24 })
const proposalError = ref('')
const proposing = computed(() => automationBusy.value === 'propose')

async function submitProposal() {
  proposalError.value = ''
  const capabilities = proposal.capabilities
    .split(/[,，\s]+/)
    .map((name) => name.trim())
    .filter(Boolean)
  if (!capabilities.length) {
    proposalError.value = '写清愿意放权哪几个能力;持续自动化只覆盖你点名的那些。'
    return
  }
  if (!proposal.reason.trim()) {
    proposalError.value = '写清理由:以后没人守在旁边,理由就是唯一的说明书。'
    return
  }
  const created = await propose({
    capabilities,
    reason: proposal.reason.trim(),
    binding: proposal.binding.trim(),
    max_actions: proposal.max_actions,
    window_hours: proposal.window_hours,
  })
  if (created) {
    proposal.capabilities = ''
    proposal.reason = ''
  } else {
    proposalError.value = automationActionError.value
  }
}

// 开 Run 不需要写权限:计划与只读检查对看得见账的人开放;真改世界的每一步
// 由会话权限与风险检查点拦。放行是另一条权限。
const canHandOff = computed(() => can('changes.read'))
const canApprove = computed(() => can('changes.approve'))

const goal = ref('')
const goalError = ref('')
const selected = ref<Run | null>(null)
const drawerError = ref('')
const stepsDraft = ref('')
const showSteps = ref(false)

const running = computed(() => runs.value.filter(r => ['planned', 'running', 'waiting_human', 'paused'].includes(r.status)))
const finished = computed(() => runs.value.filter(r => !['planned', 'running', 'waiting_human', 'paused'].includes(r.status)))

const busyOf = (id: string) =>
  ['execute', 'pause', 'resume', 'stop', 'approve'].some(a => busy.value === `${a}:${id}`) ||
  busy.value === `revise:${id}`

async function submitGoal() {
  goalError.value = ''
  const text = goal.value.trim()
  if (!text) {
    goalError.value = '先说清楚要做什么;一句目标就够。'
    return
  }
  let steps: unknown[] | undefined
  if (showSteps.value && stepsDraft.value.trim()) {
    try {
      steps = JSON.parse(stepsDraft.value)
    } catch {
      goalError.value = '结构化步骤不是合法 JSON;留空则交给模型出计划。'
      return
    }
  }
  const created = await handOff(text, steps)
  if (created) {
    goal.value = ''
    stepsDraft.value = ''
    selected.value = created
  } else {
    goalError.value = explainRunError(error.value) || '创建失败。'
  }
}

async function onAct(action: 'execute' | 'pause' | 'resume' | 'stop' | 'approve') {
  if (!selected.value) return
  drawerError.value = ''
  try {
    selected.value = await act(selected.value.id, action)
  } catch (e) {
    drawerError.value = explainRunError(e)
  }
}

function when(iso: string) {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16).replace('T', ' ')
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
</script>

<template>
  <div class="space-y-5">
    <PageHeader
      eyebrow="AI RUN"
      title="交给 AI"
      description="把目标交给 AI:生成结构化计划、逐步过风险检查点执行,关键步骤停下等你。做一次的授权只覆盖这次计划。"
    >
      <template #actions>
        <button class="btn-outline btn-sm" :disabled="loading" @click="refresh()">
          <AppIcon name="refresh" :size="13" :class="loading ? 'animate-spin' : ''" />
          刷新
        </button>
      </template>
    </PageHeader>

    <ApiRequestError v-if="error && !runs.length" :error="error" title="拉不到 AI Run" :retry="() => refresh()" />

    <section class="panel p-5">
      <form class="space-y-3" @submit.prevent="submitGoal">
        <label class="block">
          <span class="eyebrow">目标</span>
          <textarea
            v-model="goal"
            rows="2"
            class="input mt-1 w-full"
            :placeholder="canHandOff ? '例如:先看一下 web 服务的当前副本数,然后把副本调回 4,并验证恢复' : '需要 changes.read 才能把事情交给 AI'"
            :disabled="!canHandOff"
          />
        </label>
        <p v-if="goalError" class="text-[12px] text-coral">{{ goalError }}</p>
        <div class="flex flex-wrap items-center gap-3">
          <button class="btn-solid btn-sm" type="submit" :disabled="!canHandOff || busy === 'create'">
            {{ busy === 'create' ? '交给 AI 中…' : '交给 AI 做一次' }}
          </button>
          <button class="btn-secondary btn-sm" type="button" @click="showSteps = !showSteps">
            {{ showSteps ? '收起结构化步骤' : '改用结构化步骤' }}
          </button>
          <span class="text-[11.5px] text-ink-faint">没有可用模型时计划会明确失败;此时可改用结构化步骤手动执行。</span>
        </div>
        <label v-if="showSteps" class="block">
          <span class="eyebrow">结构化步骤(JSON 数组)</span>
          <textarea
            v-model="stepsDraft"
            rows="4"
            class="input mt-1 w-full font-mono text-[12px]"
            placeholder='[{"id":"look","capability":"changes.read","args":{},"risk":"read"}]'
          />
        </label>
      </form>
    </section>

    <section class="space-y-3">
      <div class="flex items-center justify-between">
        <h2 class="text-[13px] font-semibold">进行中</h2>
        <span class="eyebrow">{{ running.length }} 条</span>
      </div>
      <div v-if="!running.length" class="panel p-6 text-center text-[12.5px] text-ink-faint">
        没有进行中的 Run。把目标交给 AI 之后,它的计划与每一步的证据都在这里。
      </div>
      <article
        v-for="run in running"
        :key="run.id"
        class="panel cursor-pointer p-4 transition-colors hover:bg-well/40"
        @click="selected = run"
      >
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="min-w-0 flex-1">
            <div class="flex flex-wrap items-center gap-2">
              <span class="chip whitespace-nowrap" :class="runStatusMeta(run.status).cls">{{ runStatusMeta(run.status).label }}</span>
              <span class="truncate text-[13px] font-medium">{{ run.goal }}</span>
            </div>
            <p class="mt-0.5 font-mono text-[11px] text-ink-faint">
              {{ run.id }} · {{ run.model }} · {{ run.steps.length }} 步 · {{ when(run.created_at) }}
            </p>
          </div>
          <button
            v-if="run.status === 'waiting_human' && canApprove"
            class="btn-solid btn-sm shrink-0"
            :disabled="busyOf(run.id)"
            @click.stop="selected = run"
          >
            去放行
          </button>
        </div>
      </article>
    </section>

    <section v-if="finished.length" class="space-y-3 border-t border-line/70 pt-5">
      <div class="flex items-center justify-between">
        <h2 class="text-[13px] font-semibold">已结束</h2>
        <span class="eyebrow">{{ finished.length }} 条</span>
      </div>
      <article
        v-for="run in finished"
        :key="run.id"
        class="panel cursor-pointer p-4 transition-colors hover:bg-well/40"
        @click="selected = run"
      >
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="min-w-0 flex-1">
            <div class="flex flex-wrap items-center gap-2">
              <span class="chip whitespace-nowrap" :class="runStatusMeta(run.status).cls">{{ runStatusMeta(run.status).label }}</span>
              <span class="truncate text-[13px] font-medium">{{ run.goal }}</span>
            </div>
            <p class="mt-0.5 font-mono text-[11px] text-ink-faint">{{ run.id }} · {{ when(run.created_at) }}</p>
          </div>
        </div>
      </article>
    </section>

    <!-- 持续自动化:「以后自动执行」那一条。与上面的「做一次」分开摆:
         Run 是一次性授权,这份是单独评审过的持续放权。批准按钮在这里,
         不在任何一次 Run 的抽屉里 —— AI 批不了自己提的那份。 -->
    <section class="space-y-3 border-t border-line/70 pt-5">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 class="text-[13px] font-semibold">持续自动化</h2>
          <p class="mt-0.5 text-[11.5px] text-ink-faint">
            批准之后,这一类变更在这个窗口里不再找人。撤销是终局;额度用完回到等人。
          </p>
        </div>
        <button class="btn-outline btn-sm" :disabled="automationsLoading" @click="refreshAutomations()">
          <AppIcon name="refresh" :size="13" :class="automationsLoading ? 'animate-spin' : ''" />
          刷新
        </button>
      </div>

      <p v-if="automationError" class="text-[12px] text-coral">{{ automationError }}</p>
      <p v-if="automationActionError" class="text-[12px] text-coral">{{ automationActionError }}</p>

      <!-- 提一份:写下来不等于放权。批准在下面每一条上单独做。 -->
      <form class="panel space-y-2 p-4" @submit.prevent="submitProposal">
        <p class="text-[12.5px] font-medium">提一份持续自动化</p>
        <div class="grid gap-2 sm:grid-cols-2">
          <label class="block">
            <span class="eyebrow">愿意放权的能力(逗号分隔)</span>
            <input
              v-model="proposal.capabilities"
              class="input mt-1 w-full font-mono text-[12px]"
              placeholder="compose.scale"
            />
          </label>
          <label class="block">
            <span class="eyebrow">作用目标(binding)</span>
            <input
              v-model="proposal.binding"
              class="input mt-1 w-full font-mono text-[12px]"
              placeholder="prod-cluster;留空 = 不提目标"
            />
          </label>
        </div>
        <label class="block">
          <span class="eyebrow">理由</span>
          <input
            v-model="proposal.reason"
            class="input mt-1 w-full"
            placeholder="例如:无状态服务掉副本时先补回来,验证不过再撤回"
          />
        </label>
        <div class="flex flex-wrap items-end gap-2">
          <label class="block">
            <span class="eyebrow">窗口内动作上限</span>
            <input v-model.number="proposal.max_actions" type="number" min="1" max="200" class="input mt-1 w-24" />
          </label>
          <label class="block">
            <span class="eyebrow">窗口(小时)</span>
            <input v-model.number="proposal.window_hours" type="number" min="1" max="720" class="input mt-1 w-24" />
          </label>
          <button class="btn-secondary btn-sm" type="submit" :disabled="proposing">
            {{ proposing ? '提交中…' : '提一份' }}
          </button>
          <span class="text-[11px] text-ink-faint">提出来是「待评审」;批准要 <code class="font-mono">automation.manage</code>。</span>
        </div>
        <p v-if="proposalError" class="text-[12px] text-coral">{{ proposalError }}</p>
      </form>

      <div v-if="!automations.length" class="panel p-6 text-center text-[12.5px] text-ink-faint">
        还没有持续自动化。它在「交给 AI」的入口里提出,由持有
        <code class="font-mono">automation.manage</code> 的人在这里批准。
      </div>

      <article v-for="item in automations" :key="item.id" class="panel p-4">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="min-w-0 flex-1">
            <div class="flex flex-wrap items-center gap-2">
              <span class="chip whitespace-nowrap" :class="automationStatusMeta(item.status).cls">
                {{ automationStatusMeta(item.status).label }}
              </span>
              <span class="truncate text-[13px] font-medium">{{ item.reason }}</span>
            </div>
            <p class="mt-1 font-mono text-[11px] text-ink-faint">
              {{ item.capabilities.join('、') }} · 目标 {{ item.binding ? targetLabel(item.binding) : '不限' }} ·
              本窗口 {{ item.used }}/{{ item.max_actions }} · {{ item.window_hours }} 小时
            </p>
            <p class="mt-1 text-[11.5px] text-ink-soft">
              提出:{{ item.proposed_by || '—' }}
              <template v-if="item.approved_by"> · 批准:{{ item.approved_by }}</template>
              <template v-if="item.origin_run"> · 来自 Run {{ item.origin_run }}</template>
            </p>
            <p class="mt-0.5 text-[11px] text-ink-faint">{{ automationStatusMeta(item.status).hint }}</p>
          </div>
          <div class="flex shrink-0 flex-wrap gap-2">
            <button
              v-if="item.status === 'proposed' || item.status === 'paused'"
              class="btn-solid btn-sm"
              :disabled="!canReviewAutomation || automationBusyOf(item.id)"
              :title="canReviewAutomation ? '批准只覆盖这些能力与这个目标' : '需要 automation.manage'"
              @click="onAutomation(item.id, 'approve')"
            >
              批准
            </button>
            <button
              v-if="item.status === 'active'"
              class="btn-secondary btn-sm"
              :disabled="!canReviewAutomation || automationBusyOf(item.id)"
              @click="onAutomation(item.id, 'pause')"
            >
              暂停
            </button>
            <button
              v-if="item.status !== 'revoked'"
              class="btn-outline btn-sm"
              :disabled="!canReviewAutomation || automationBusyOf(item.id)"
              @click="onAutomation(item.id, 'revoke')"
            >
              撤销
            </button>
          </div>
        </div>
      </article>
    </section>

    <AiRunDrawer
      :run="selected"
      @close="selected = null; drawerError = ''"
      @act="onAct"
      @propose="onProposeFromRun"
    />
    <p v-if="drawerError" class="fixed bottom-4 right-4 z-[60] panel border-coral/30 bg-coral/5 px-4 py-2 text-[12px] text-coral">{{ drawerError }}</p>
  </div>
</template>
