<script setup lang="ts">
import type { components } from '@gwei/core/api/schema'

type BundleNode = components['schemas']['BundleNodeDTO']
defineProps<{ nodes: BundleNode[] }>()

const LABELS: Record<string, string> = {
  planned: '待安装',
  not_installed: '待安装',
  inactive: '待激活',
  available: '可用',
  degraded: '已降级',
  error: '异常',
}
function permissionText(node: BundleNode): string {
  return Object.entries(node.permissions ?? {})
    .flatMap(([group, values]) => values.map(value => `${group}:${value}`))
    .join('、')
}
</script>

<template>
  <ul class="space-y-2">
    <li v-for="node in nodes" :key="node.child_id + ':' + node.release" class="rounded-tile border border-line/70 bg-well/40 px-3 py-2.5">
      <div class="flex flex-wrap items-center gap-2">
        <span class="font-mono text-[11.5px] font-medium">{{ node.name }}</span>
        <span class="font-mono text-[10.5px] text-ink-faint">v{{ node.version }}</span>
        <span class="chip" :class="node.state === 'available' ? 'chip-ok' : node.state === 'error' || node.state === 'degraded' ? 'chip-warn' : ''">
          {{ LABELS[node.state] || node.state }}
        </span>
        <span class="text-[10.5px] text-ink-faint">{{ node.required ? '必需' : '可选' }}</span>
      </div>
      <p class="mt-1 break-all font-mono text-[10px] text-ink-faint">{{ node.digest }}</p>
      <p v-if="permissionText(node)" class="mt-1 text-[11px] text-ink-soft">{{ permissionText(node) }}</p>
      <p v-if="node.error" class="mt-1 text-[11px] text-coral">{{ node.error }}</p>
      <BundleTree v-if="node.children?.length" :nodes="node.children" class="mt-2" />
    </li>
  </ul>
</template>
