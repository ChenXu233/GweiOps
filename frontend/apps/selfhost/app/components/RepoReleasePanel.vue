<script setup lang="ts">
// 一个仓库的发布管道:现在实际会怎样、这一仓覆盖了什么、哪些还继承上层。
//
// 它属于仓库,不属于工作区。设置页那份是"租户默认 + 所有仓库行"的总表,管的
// 是给整个工作区定调子;这里管的是一份代码自己怎么发。两处读写的是同一份数据,
// 所以保存完就在原地重取,不留第二份状态。
import { ReleaseSettingsApi } from '@gwei/core/api/client'
import { explainError, explainPermissionGap } from '@gwei/core/api/explain'

interface ReleaseRepoRow {
  set: boolean
  values: Record<string, string>
  effective: Record<string, string>
}
interface ReleaseConfig {
  fields: Record<string, string>
  modes: string[]
  compose_required: string[]
  effective: Record<string, string>
  tenant_default: { set: boolean; values: Record<string, string> }
  repos: Record<string, ReleaseRepoRow>
}

const props = defineProps<{ repo: string; canWrite: boolean }>()

const config = ref<ReleaseConfig | null>(null)
const draft = ref<Record<string, string>>({})
const loading = ref(true)
const saving = ref(false)
const error = ref('')
const loadError = ref('')
const hint = ref('')
const saved = ref(false)

const row = computed<ReleaseRepoRow | null>(() => config.value?.repos?.[props.repo] ?? null)
const effective = computed(
  () => row.value?.effective ?? config.value?.effective ?? {},
)

/** 没有写权限时这一句挂在每个禁用的控件上:缺哪条权限、找谁要。 */
const gap = explainPermissionGap('settings.write', '改这一仓的发布配置')
const readOnlyTitle = computed(() => (props.canWrite ? '' : `${gap.message} ${gap.next}`))

/** 这一仓没有行时,生效值就是继承来的:写进草稿的默认值也应该是那个。 */
function placeholder(field: string) {
  return row.value?.values[field] || effective.value[field] || ''
}

/**
 * 读这份配置。`keepDraft` 为假时丢掉草稿(换仓库、重试都该丢)。
 * 读失败与「确实没有」必须长得不一样:失败给原因 + 重试,不是一句「读不到」。
 */
async function load(options: { keepDraft?: boolean } = {}) {
  loading.value = true
  loadError.value = ''
  error.value = ''
  try {
    config.value = (await ReleaseSettingsApi.get()) as unknown as ReleaseConfig
    if (!options.keepDraft) draft.value = {}
  } catch (e) {
    const why = explainError(e)
    loadError.value = `${why.message} ${why.next}`.trim()
  } finally {
    loading.value = false
  }
}

async function save() {
  if (saving.value) return
  error.value = ''
  hint.value = ''
  const values = Object.fromEntries(Object.entries(draft.value).filter(([, v]) => v !== ''))
  // 空提交不静默 return:说了才知道点了是有回应的
  if (!Object.keys(values).length) {
    hint.value = '至少填一项再保存。没填的字段继承工作区默认。'
    return
  }
  saving.value = true
  try {
    await ReleaseSettingsApi.putRepo(props.repo, values)
    // 成功后草稿清掉:留着会让人以为还有没存的东西
    await load()
    draft.value = {}
    saved.value = true
    setTimeout(() => (saved.value = false), 2000)
  } catch (e) {
    const why = explainError(e)
    error.value = `${why.message} ${why.next}`.trim()
  } finally {
    saving.value = false
  }
}

async function clearRow() {
  if (saving.value) return
  error.value = ''
  saving.value = true
  try {
    await ReleaseSettingsApi.deleteRepo(props.repo)
    draft.value = {}
    await load()
  } catch (e) {
    const why = explainError(e)
    error.value = `${why.message} ${why.next}`.trim()
  } finally {
    saving.value = false
  }
}

onMounted(() => load())
watch(() => props.repo, () => load())
</script>

<template>
  <section class="panel overflow-hidden">
    <div class="flex items-center gap-2 border-b border-line px-5 py-3.5">
      <AppIcon name="changes" :size="14" class="text-ink-faint" />
      <h2 class="text-[13px] font-semibold">发布管道</h2>
      <span v-if="config" class="chip">{{ effective.mode || '—' }}</span>
      <span
        v-if="row"
        class="chip"
        :class="row.set ? '' : 'text-ink-faint/70'"
      >
        {{ row.set ? '这一仓有覆盖' : '全继承上层' }}
      </span>
      <button
        class="btn-ghost btn-sm ml-auto"
        :disabled="loading"
        :title="loadError ? '再读一次' : '重新读'"
        @click="load({ keepDraft: true })"
      >
        <AppIcon name="refresh" :size="13" :class="loading ? 'animate-spin' : ''" />
      </button>
    </div>

    <!-- 读失败:说原因 + 给重试,不是一句「读不到」 -->
    <div
      v-if="loadError"
      class="border-b border-coral/30 bg-coral/5 px-5 py-3 text-[12px] text-coral"
    >
      读发布配置失败:{{ loadError }}
      <button class="ml-2 underline" @click="load()">重试</button>
    </div>

    <!-- 保存失败:原因就地在控件旁边 -->
    <div
      v-if="error"
      class="border-b border-coral/30 bg-coral/5 px-5 py-3 text-[12px] text-coral"
    >
      {{ error }}
    </div>

    <!-- 没有写权限:一行持久的说明,不是一个哑掉的输入框 -->
    <div
      v-if="!canWrite && config"
      class="border-b border-amber/30 bg-amber/5 px-5 py-3 text-[12px] text-ink-soft"
    >
      {{ gap.message }} {{ gap.next }}
    </div>

    <div v-if="config" class="px-5 py-4">
      <!-- 生效值:先说"现在会怎样",再说"哪一层说了算" -->
      <div class="grid gap-x-6 gap-y-1 sm:grid-cols-2">
        <div
          v-for="(desc, field) in config.fields"
          :key="field"
          class="flex items-baseline justify-between gap-3"
        >
          <span class="text-[11.5px] text-ink-faint">{{ desc }}</span>
          <span class="truncate font-mono text-[11.5px]">
            {{ effective[field] || '—' }}
            <span v-if="row?.values[field]" class="ml-1 text-[10.5px] text-ink-faint">本仓</span>
          </span>
        </div>
      </div>
      <p
        v-if="effective.mode === 'compose' && config.compose_required.some((k) => !effective[k])"
        class="mt-2 text-[11.5px] text-coral"
      >
        compose 必填项缺失,这个仓库现在发不出去。
      </p>

      <div class="mt-4 grid gap-2 border-t border-line/60 pt-3.5 sm:grid-cols-2">
        <label v-for="(desc, field) in config.fields" :key="field" class="block">
          <span class="mb-1 block text-[11.5px] text-ink-soft">{{ desc }}</span>
          <input
            :value="draft[field] ?? ''"
            :placeholder="placeholder(field)"
            class="w-full rounded-card border border-line bg-well px-3 py-2 font-mono text-[11.5px] outline-none focus:border-line-strong disabled:opacity-60"
            autocomplete="off"
            spellcheck="false"
            :disabled="!canWrite || saving"
            :title="readOnlyTitle"
            @input="draft[field] = ($event.target as HTMLInputElement).value"
          >
        </label>
      </div>

      <div class="mt-3 flex flex-wrap items-center gap-2">
        <button
          class="btn-solid btn-sm"
          :disabled="!canWrite || saving"
          :title="readOnlyTitle"
          @click="save"
        >
          {{ saving ? '保存中…' : '保存这一仓' }}
        </button>
        <button
          v-if="row?.set"
          class="btn-ghost btn-sm text-coral"
          :disabled="!canWrite || saving"
          :title="readOnlyTitle"
          @click="clearRow"
        >
          删掉覆盖
        </button>
        <span v-if="saved" class="text-[11.5px] text-ink-faint">已保存</span>
        <span v-if="hint" class="text-[11.5px] text-ink-soft">{{ hint }}</span>
        <span class="ml-auto text-[11.5px] text-ink-faint">
          没填的字段继承工作区默认
        </span>
      </div>
    </div>

    <div v-else-if="loading" class="px-5 py-4 text-[12px] text-ink-faint">
      正在读这一仓的发布配置…
    </div>
    <div v-else-if="!loadError" class="px-5 py-4 text-[12px] text-ink-faint">
      这个部署没有声明任何发布字段。
    </div>
  </section>
</template>
