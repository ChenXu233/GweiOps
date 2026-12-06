<script setup lang="ts">
// 就地「交给 AI」:在哪个页面上,就把那一页的当前对象一起交出去。
//
// 这一个组件是 9.15 里"全站入口"的那一半:开通、事项、插件、服务器各放一个,
// 交出去的是 `context`(这个页面在看什么)与一句目标,不是一段自己拼的步骤。
// 计划由 ai.plan 出,风险与检查点由引擎判 —— 这里不预演任何授权。
//
// 三种语义的第三条也在这里,但只到"提一份"为止:提议不放权,批准是另一条权限、
// 另一个页面。所以这里的按钮叫「提一份持续自动化」,不叫「以后自动执行」。
import { useAiRuns, explainRunError } from '@gwei/core/composables/useAiRuns'
import { useAutomations } from '@gwei/core/composables/useAutomations'
import { useWorkspaces } from '@gwei/core/composables/useWorkspaces'

const props = withDefaults(
  defineProps<{
    /** 这一页在看什么:交给计划者的当前对象。字段由页面自己定,引擎不猜。 */
    context?: Record<string, unknown>
    /** 目标输入的初始值:已经知道要做什么的页面填一句,省得人再写一遍。 */
    goal?: string
    binding?: string
    label?: string
    /** 这个页面常见的放权范围初值:能力名,逗号分隔。人可以改。 */
    suggestScope?: string
    /**
     * 列表里的一行用它:只留一个按钮,点开才展开表单。
     * 默认形态是一整块面板,一页只有一个;一行一个面板会把列表压成噪音。
     */
    compact?: boolean
  }>(),
  { context: () => ({}), goal: '', binding: '', label: '交给 AI 做一次', suggestScope: '', compact: false },
)

const { hrefFor: scopedTo } = useWorkspaces()
const { handOff, error } = useAiRuns({ auto: false })
const { propose, busy: automationBusy, actionError } = useAutomations({ auto: false })
const { can } = useAuth()

const canHandOff = computed(() => can('changes.read'))
const canReview = computed(() => can('automation.manage'))

const open = ref(false)
const text = ref(props.goal)
const localError = ref('')
const created = ref<{ id: string } | null>(null)
const proposing = ref(false)
const proposedId = ref('')
// 愿意放权的能力:一串能力名,逗号或换行分隔。不由目标那句话猜 —— 猜出来的
// 放权范围比少给一层更难查,人在批准时才看得见自己批了什么。
const scope = ref(props.suggestScope)
const MAX_ACTIONS = 20
const WINDOW_HOURS = 24

watch(open, (value) => {
  if (value) text.value = props.goal
})

async function submit() {
  localError.value = ''
  created.value = null
  const goal = text.value.trim()
  if (!goal) {
    localError.value = '先说清楚要做什么;一句目标就够。'
    return
  }
  const run = await handOff(goal, undefined, props.context, props.binding)
  if (run) created.value = run
  else localError.value = explainRunError(error.value) || '创建失败。'
}

/** 把这一次的目标写成一份持续自动化提议。只提议:批准在 /runs 页。 */
async function handToAutomation() {
  proposedId.value = ''
  localError.value = ''
  const reason = text.value.trim()
  const capabilities = scope.value
    .split(/[,，\s]+/)
    .map((name) => name.trim())
    .filter(Boolean)
  if (!capabilities.length) {
    localError.value = '先写清愿意放权哪几个能力:持续自动化只覆盖你点名的那些。'
    return
  }
  proposing.value = true
  try {
    const item = await propose({
      capabilities,
      reason: reason || `持续自动化:${capabilities.join('、')}`,
      binding: props.binding,
      origin_run: created.value?.id ?? '',
      max_actions: MAX_ACTIONS,
      window_hours: WINDOW_HOURS,
    })
    if (item) proposedId.value = item.id
    else localError.value = actionError.value
  } finally {
    proposing.value = false
  }
}
</script>

<template>
  <!-- 紧凑形态:一行一个入口,不占一整块面板。展开后表单仍然完整。 -->
  <div v-if="props.compact && !open">
    <button
      class="btn-ghost btn-xs"
      :disabled="!canHandOff"
      :title="canHandOff ? '把这一行的对象和一句目标交给 AI' : '需要 changes.read'"
      @click="open = true"
    >
      <AppIcon name="sparkles" :size="12" />
      {{ label }}
    </button>
  </div>

  <div v-else class="panel p-4">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="min-w-0">
        <p class="text-[12.5px] font-medium">交给 AI</p>
        <p class="mt-0.5 text-[11.5px] text-ink-faint">
          生成计划并逐步执行;关键步骤停下来等你。做一次的授权只覆盖这一次。
        </p>
      </div>
      <button
        v-if="!open"
        class="btn-outline btn-sm shrink-0"
        :disabled="!canHandOff"
        :title="canHandOff ? '把这一页的对象和一句目标交给 AI' : '需要 changes.read'"
        @click="open = true"
      >
        {{ label }}
      </button>
      <button v-else class="btn-ghost btn-sm shrink-0" @click="open = false">收起</button>
    </div>

    <form v-if="open" class="mt-3 space-y-2" @submit.prevent="submit">
      <label class="block">
        <span class="eyebrow">目标</span>
        <textarea
          v-model="text"
          rows="2"
          class="field mt-1 w-full"
          placeholder="例如:先看这台机器上 web 服务的状态,然后把副本调回 4,并验证恢复"
        />
      </label>
      <p v-if="localError" class="text-[12px] text-coral">{{ localError }}</p>

      <div class="flex flex-wrap items-center gap-2">
        <button class="btn-solid btn-sm" type="submit" :disabled="!canHandOff">交给 AI 做一次</button>
        <NuxtLink v-if="created" :to="scopedTo('/runs')" class="btn-outline btn-sm">
          看这一次的计划与证据
        </NuxtLink>
        <span class="text-[11px] text-ink-faint">没有可用模型时计划会明确失败,不会编一个出来。</span>
      </div>

      <!-- 「以后自动」是另一条路:提一份,由够权限的人单独评。这里不放批准按钮。 -->
      <div class="mt-2 rounded-lg border border-line/70 bg-well/30 p-3">
        <p class="text-[12px] font-medium">以后自动执行</p>
        <p class="mt-0.5 text-[11.5px] text-ink-faint">
          把这次的做法存成持续自动化:要写清愿意放权的能力、额度与理由,再由持有
          <code class="font-mono">automation.manage</code> 的人批准。
          {{ canReview ? '你有这条权限,但批准仍在「交给 AI」页上单独做。' : '你现在没有这条权限,提出来等人批。' }}
        </p>
        <label class="mt-2 block">
          <span class="eyebrow">愿意放权的能力(逗号分隔)</span>
          <input
            v-model="scope"
            class="field mt-1 w-full font-mono text-[12px]"
            placeholder="例如 compose.scale, comment.create"
          />
        </label>
        <div class="mt-2 flex flex-wrap items-center gap-2">
          <button
            class="btn-outline btn-sm"
            type="button"
            :disabled="proposing || automationBusy === 'propose'"
            @click="handToAutomation"
          >
            {{ proposing ? '提交中…' : '提一份持续自动化' }}
          </button>
          <span v-if="proposedId" class="text-[11.5px] text-ink-soft">
            已提出待评审。批准在
            <NuxtLink :to="scopedTo('/runs')" class="underline">交给 AI 页</NuxtLink>
            的持续自动化那一块。
          </span>
        </div>
      </div>
    </form>
  </div>
</template>
