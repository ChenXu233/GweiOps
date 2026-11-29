<script setup lang="ts">
// AI Run:全站「交给 AI 做一次」的落点。
//
// 一句话交给 AI(生成计划并执行,关键点停下等人);也可以直接提交结构化步骤。
// 三种语义的分界在这里如实呈现:「做一次」的权限只覆盖本次计划;要以后自动,
// 是另一条路(自动化策略),不在这一页上轻率给复选框。
import { useAiRuns, runStatusMeta, explainRunError } from '@gwei/core/composables/useAiRuns'
import type { components } from '@gwei/core/api/schema'
import { useWorkspaces } from '@gwei/core/composables/useWorkspaces'

type Run = components['schemas']['AIRunDTO']

const { hrefFor: scopedTo } = useWorkspaces()
const { runs, loading, error, busy, refresh, act, revise, handOff } = useAiRuns()
const { can } = useAuth()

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

    <AiRunDrawer :run="selected" @close="selected = null; drawerError = ''" @act="onAct" />
    <p v-if="drawerError" class="fixed bottom-4 right-4 z-[60] panel border-coral/30 bg-coral/5 px-4 py-2 text-[12px] text-coral">{{ drawerError }}</p>
  </div>
</template>
