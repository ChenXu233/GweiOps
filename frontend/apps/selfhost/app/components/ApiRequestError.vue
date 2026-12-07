<script setup lang="ts">
// 读失败的那一块。原因一律来自 api/explain.ts:那里是全站唯一剥前缀、
// 也是唯一把原因归成「没权限 / 没配好 / 后端不在 / 校验没过」的地方。
//
// 传原始错误:这里按状态码分类,标题与下一步都跟着分类走。
// 传现成的一句话:说明调用方已经用 explainText 归纳过(例如 composable 里),原样显示。
//
// retry 是可选的。画一个点了没反应的按钮,正是这张单要修的病。
//
// 没有错误时整块不渲染:explainError(null) 会落进"连不上引擎"那一支,
// 曾经让每个没报错的页面顶部都挂一条假的读取失败。
import { explainError } from '@gwei/core/api/explain'

const props = withDefaults(defineProps<{
  error: unknown
  title?: string
  /** 给一次重试的机会;不传就不画按钮 */
  retry?: (() => void) | null
  retrying?: boolean
}>(), {
  title: '数据读取失败',
  retry: null,
  retrying: false,
})

const why = computed(() => explainError(props.error))
const alreadyExplained = computed(() => typeof props.error === 'string')
/** 403 有两种:人不够权限,或者这台实例没开这个功能。标题要分开说。 */
const heading = computed(() => {
  if (alreadyExplained.value) return props.title
  if (why.value.kind === 'permission') return '没有权限'
  if (why.value.kind === 'config') return '这一项还没配好'
  return props.title
})
const body = computed(() => (alreadyExplained.value ? String(props.error) : why.value.message))
const next = computed(() => (alreadyExplained.value ? '' : why.value.next))
</script>

<template>
  <div v-if="error" class="callout callout-bad p-4" role="alert">
    <div class="callout-row">
      <AppIcon name="alert" :size="14" class="mt-[2px] shrink-0" />
      <div class="callout-body">
        <p class="callout-title">{{ heading }}</p>
        <p>{{ body }}</p>
        <p v-if="next">{{ next }}</p>
        <button
          v-if="retry"
          class="btn-outline btn-xs mt-2.5"
          :disabled="retrying"
          @click="retry()"
        >
          <AppIcon name="refresh" :size="12" :class="retrying ? 'animate-spin' : ''" />
          {{ retrying ? '重试中…' : '重试' }}
        </button>
      </div>
    </div>
  </div>
</template>
