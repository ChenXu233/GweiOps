<script setup lang="ts">
// 插件沙箱页面：iframe 与只读消息桥和 global.dock 共用同一实现。
import { scopePath } from '@gwei/core/api/typed'
import { useWorkspaces } from '@gwei/core/composables/useWorkspaces'
import type { PluginManifestDTO } from '@gwei/core/types/plugin'
import { pluginAssetUrl } from '~/components/pluginFrameUtils'
import { useRouteParam } from '~/composables/useRouteParam'

const name = useRouteParam('name')
const { hrefFor: scopedTo } = useWorkspaces()

const manifest = ref<PluginManifestDTO | null>(null)
const notFound = ref(false)

onMounted(async () => {
  try {
    const plugins = await $fetch<PluginManifestDTO[]>(scopePath('/api/plugins'))
    manifest.value = plugins.find(plugin => plugin.name === name.value) || null
    if (!manifest.value?.pages?.length) notFound.value = true
  } catch {
    notFound.value = true
  }
})

const page = computed(() => manifest.value?.pages?.[0] || null)
const assetUrl = computed(() =>
  manifest.value && page.value ? pluginAssetUrl(manifest.value.name, page.value.entry) : '',
)
const unavailable = computed(() => notFound.value || Boolean(page.value && !assetUrl.value))
</script>

<template>
  <div class="space-y-4">
    <NuxtLink
      :to="scopedTo('/marketplace')"
      class="inline-flex items-center gap-1.5 text-[12px] font-medium text-ink-faint transition-colors hover:text-ink"
    >
      <AppIcon name="arrow-right" :size="13" class="rotate-180" />
      回到插件
    </NuxtLink>

    <div v-if="unavailable" class="panel">
      <EmptyState icon="plugins" title="这个插件没有可用页面" hint="它可能只提供了能力、没有声明 UI，或页面入口无效。" />
    </div>

    <template v-else-if="manifest && page && assetUrl">
      <header class="flex flex-wrap items-end justify-between gap-3">
        <div>
          <div class="mono-label">{{ manifest.name }}</div>
          <h1 class="mt-1.5 text-[24px] font-semibold leading-none tracking-tightest">{{ page.title }}</h1>
        </div>
        <span class="chip gap-1.5 font-mono text-[11.5px]">
          <AppIcon name="shield-check" :size="12" />
          沙箱运行
        </span>
      </header>

      <div class="panel overflow-hidden">
        <PluginFrame
          :plugin="manifest.name"
          :entry="page.entry"
          :title="page.title"
          class="block h-[calc(100vh-220px)] w-full"
        />
      </div>
    </template>

    <div v-else class="space-y-3">
      <div class="h-6 w-40 animate-pulse rounded bg-well" />
      <div class="h-[420px] animate-pulse rounded-panel bg-well/60" />
    </div>
  </div>
</template>
