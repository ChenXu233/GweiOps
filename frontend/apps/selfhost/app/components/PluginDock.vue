<script setup lang="ts">
import { scopePath } from '@gwei/core/api/typed'
import { usePluginWidgets } from '@gwei/core/composables/usePluginWidgets'
import { useWorkspaces } from '@gwei/core/composables/useWorkspaces'
import type { PluginManifestDTO } from '@gwei/core/types/plugin'
import AgentDock from './AgentDock.vue'
import { pluginAssetUrl } from './pluginFrameUtils'

/**
 * 全局悬浮区(`global.dock`):槽位拥有者的清单决定呈现方式。
 * 有 ui.pages(API 中为 pages)就用同一套沙箱 iframe；没有页面但提供
 * console.chat 才复用内置助手。插件名本身不参与组件选择。
 */
const { widgets } = usePluginWidgets('global.dock')
// 即使 Dock 单独挂载，也让清单请求沿用当前工作区的作用域。
useWorkspaces()

const manifests = ref<PluginManifestDTO[]>([])
const loaded = ref(false)
const loadFailed = ref(false)

onMounted(async () => {
  try {
    const response = await $fetch<unknown>(scopePath('/api/plugins'))
    if (!Array.isArray(response)) throw new TypeError('插件清单响应不是数组')
    manifests.value = response as PluginManifestDTO[]
  } catch (error) {
    // Dock 是增强功能：清单接口失败只停用浮窗，不影响布局里的主内容。
    loadFailed.value = true
    console.warn('[PluginDock] 插件清单读取失败，global.dock 已停用。', error)
  } finally {
    loaded.value = true
  }
})

const owner = computed(() => {
  // 单占槽由引擎校验；若响应异常地含多张卡片，也只认第一张。
  const plugin = widgets.value[0]?.plugin
  return typeof plugin === 'string' ? plugin : ''
})
const manifest = computed(() => manifests.value.find(item => item.name === owner.value) ?? null)
const page = computed(() => manifest.value?.pages?.[0] ?? null)
const assetUrl = computed(() =>
  owner.value && page.value ? pluginAssetUrl(owner.value, page.value.entry) : '',
)
const hasChat = computed(() => manifest.value?.capabilities?.includes('console.chat') ?? false)
const showFrame = computed(() => Boolean(manifest.value && page.value && assetUrl.value))
const showAgent = computed(() => Boolean(manifest.value && !page.value && hasChat.value))

const unavailableReason = computed(() => {
  if (!owner.value || !loaded.value || loadFailed.value) return ''
  if (!manifest.value) return `global.dock 拥有者 ${owner.value} 不在插件清单中，已忽略。`
  if (page.value && !assetUrl.value) return `插件 ${owner.value} 的 ui.pages 入口无效，已忽略。`
  if (!page.value && !hasChat.value) {
    return `插件 ${owner.value} 既没有 ui.pages，也没有声明 console.chat，已忽略。`
  }
  return ''
})
watch(unavailableReason, reason => {
  if (reason) console.warn(`[PluginDock] ${reason}`)
})
</script>

<template>
  <PluginFrame
    v-if="showFrame && manifest && page"
    :plugin="manifest.name"
    :entry="page.entry"
    :title="page.title || manifest.name"
    class="panel fixed bottom-5 right-5 z-40 block h-[min(70vh,560px)] w-[min(92vw,392px)] overflow-hidden shadow-2xl"
  />
  <AgentDock v-else-if="showAgent" />
</template>
