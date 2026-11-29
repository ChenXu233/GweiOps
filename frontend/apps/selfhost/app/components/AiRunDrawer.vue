<script setup lang="ts">
// AI Run 抽屉:一次「交给 AI」的全程证据。
//
// 从上到下:状态与控制、逐步计划、事件流。放行按钮只在真的等你的时候出现,
// 出现的位置就是那一步 —— 不在抽屉顶上放一个全局「全部批准」。
// 决策要点(能力、参数、风险来源)照实摊开,风险链的来源列表不折叠。
import { runStatusMeta, stepStatusMeta, aiRunEventLabel } from '@gwei/core/composables/useAiRuns'
import type { components } from '@gwei/core/api/schema'

type Run = components['schemas']['AIRunDTO']
type Step = components['schemas']['AIStepDTO']

const props = defineProps<{ run: Run | null }>()
const emit = defineEmits<{
  (e: 'close'): void
  (e: 'act', action: 'execute' | 'pause' | 'resume' | 'stop' | 'approve'): void
  /** 把这次计划里改世界的那几步提成持续自动化。只提议:批准在页面上单独做。 */
  (e: 'propose', body: { capabilities: string[]; reason: string }): void
}>()

const { can } = useAuth()
// 放行检查点是「放行一次被拦住的变更」,与账本同一条权限
const canApprove = computed(() => can('changes.approve'))

const status = computed(() => (props.run ? runStatusMeta(props.run.status) : null))

const riskSource = (step: Step) => {
  const sources = (step.risk_assessment?.sources ?? []) as Array<Record<string, unknown>>
  if (!sources.length) return ''
  return sources
    .map(s => `${s.origin}:${s.decision}`)
    .join(' · ')
}

/** 这次计划里真的会改世界的那几步:只读与草稿不算。 */
const writeCapabilities = computed(() => {
  const steps = props.run?.steps ?? []
  return [
    ...new Set(
      steps
        .filter((step) => !String(step.capability).endsWith('.read'))
        .filter((step) => !['read', 'draft', 'propose'].includes(step.risk))
        .map((step) => step.capability),
    ),
  ]
})

function onPropose() {
  if (!writeCapabilities.value.length || !props.run) return
  emit('propose', {
    capabilities: writeCapabilities.value,
    reason: props.run.goal,
  })
}

const stepRows = (step: Step) => {
  const rows: Array<{ k: string; v: string; block?: boolean }> = []
  const push = (k: string, v: unknown, block = false) => {
    if (v === undefined || v === null || v === '') return
    if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') {
      rows.push({ k, v: String(v) })
      return
    }
    rows.push({ k, v: JSON.stringify(v, null, 2), block })
  }
  push('能力', step.capability)
  push('提供者', step.plugin ? `${step.plugin} @ ${step.plugin_version}` : '')
  push('参数', Object.keys(step.args || {}).length ? step.args : '', true)
  push('风险结论来源', riskSource(step))
  push('结果', Object.keys(step.result || {}).length ? step.result : '', true)
  return rows
}

function when(iso: string) {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso.slice(0, 19).replace('T', ' ')
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

function onKey(e: KeyboardEvent) {
  if (e.key === 'Escape') emit('close')
}
onMounted(() => window.addEventListener('keydown', onKey))
onUnmounted(() => window.removeEventListener('keydown', onKey))
</script>

<template>
  <Teleport to="body">
    <div v-if="run" class="fixed inset-0 z-50 flex justify-end bg-ink/40 backdrop-blur-sm" @click.self="emit('close')">
      <section class="flex h-full w-full max-w-[560px] flex-col border-l border-line bg-panel shadow-2xl">
        <header class="flex items-start justify-between gap-3 border-b border-line/70 px-5 py-4">
          <div class="min-w-0">
            <div class="flex items-center gap-2">
              <span class="chip whitespace-nowrap" :class="status?.cls">{{ status?.label }}</span>
              <span v-if="run.pending_step" class="chip chip-warn whitespace-nowrap">检查点:{{ run.pending_step }}</span>
            </div>
            <h2 class="mt-1.5 truncate text-[14px] font-semibold">{{ run.goal }}</h2>
            <p class="mt-0.5 font-mono text-[11px] text-ink-faint">
              {{ run.id }} · {{ run.model }} · {{ run.actor }} · {{ when(run.created_at) }}
            </p>
          </div>
          <button class="btn-icon shrink-0" aria-label="关闭" @click="emit('close')">
            <AppIcon name="x" :size="16" />
          </button>
        </header>

        <div class="flex flex-wrap gap-2 border-b border-line/70 px-5 py-3">
          <button
            v-if="run.status === 'waiting_human'"
            class="btn-solid btn-sm"
            :disabled="!canApprove"
            :title="canApprove ? '只放行等人的这一步,下一次检查点仍会停下' : '需要 changes.approve'"
            @click="emit('act', 'approve')"
          >
            放行这一步
          </button>
          <button v-if="run.status === 'planned' || run.status === 'paused'" class="btn-secondary btn-sm" @click="emit('act', 'execute')">
            {{ run.status === 'paused' ? '继续执行' : '开始执行' }}
          </button>
          <button v-if="run.status === 'running'" class="btn-secondary btn-sm" @click="emit('act', 'pause')">暂停</button>
          <button v-if="run.status === 'paused'" class="btn-secondary btn-sm" @click="emit('act', 'resume')">恢复</button>
          <button
            v-if="!['completed', 'stopped'].includes(run.status)"
            class="btn-outline btn-sm"
            @click="emit('act', 'stop')"
          >
            停止
          </button>
          <p v-if="!canApprove && run.status === 'waiting_human'" class="w-full text-[11.5px] text-ink-faint">
            放行需要 changes.approve:批准只覆盖这一次,下一次检查点仍会停下来。
          </p>
        </div>

        <div class="min-h-0 flex-1 space-y-4 overflow-y-auto px-5 py-4">
          <section class="space-y-2">
            <h3 class="eyebrow">计划步骤</h3>
            <article v-for="step in run.steps" :key="step.id" class="rounded-lg border border-line/70 bg-well/30 p-3">
              <div class="flex items-center justify-between gap-2">
                <span class="font-mono text-[12px] font-medium">{{ step.id }}</span>
                <span class="chip whitespace-nowrap" :class="stepStatusMeta(step.status).cls">
                  {{ stepStatusMeta(step.status).label }}
                </span>
              </div>
              <dl class="mt-2 space-y-1">
                <div v-for="row in stepRows(step)" :key="row.k" class="flex flex-wrap gap-x-2 text-[11.5px]">
                  <dt class="shrink-0 text-ink-faint">{{ row.k }}</dt>
                  <dd class="min-w-0 break-all font-mono" :class="row.block ? 'whitespace-pre-wrap text-ink-soft' : 'text-ink-soft'">{{ row.v }}</dd>
                </div>
              </dl>
            </article>
            <p v-if="!run.steps.length" class="text-[12px] text-ink-faint">计划里没有步骤(模型没有提出动作)。</p>
          </section>

          <!-- 这一次改世界的那几步,可以一次提成持续自动化。范围就是这几步,
               不扩、不猜:批准的人看见的就是这份名单。 -->
          <section v-if="writeCapabilities.length" class="space-y-2 rounded-lg border border-line/70 bg-well/30 p-3">
            <h3 class="eyebrow">以后自动执行</h3>
            <p class="text-[11.5px] text-ink-faint">
              这次计划里改世界的是 {{ writeCapabilities.join('、') }}。把它们存成持续自动化,
              要另走评审:提出来是待评,批准的是持有 automation.manage 的人,不是你这一次的放行。
            </p>
            <button class="btn-outline btn-sm" @click="onPropose">
              把这几步提成持续自动化
            </button>
          </section>

          <section class="space-y-2">
            <h3 class="eyebrow">事件流</h3>
            <ol class="space-y-1.5">
              <li v-for="(event, index) in run.events" :key="index" class="flex flex-wrap items-baseline gap-x-2 text-[11.5px]">
                <span class="font-mono text-ink-faint">{{ when(event.at) }}</span>
                <span class="font-medium">{{ aiRunEventLabel[event.kind] ?? event.kind }}</span>
                <span v-if="event.detail?.step" class="font-mono text-ink-soft">{{ event.detail.step }}</span>
              </li>
            </ol>
          </section>
        </div>

      </section>
    </div>
  </Teleport>
</template>
