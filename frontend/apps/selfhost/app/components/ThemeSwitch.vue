<script setup lang="ts">
import { useTheme, type ThemeMode } from '@gwei/core/composables/useTheme'

const props = withDefaults(defineProps<{ collapsed?: boolean }>(), { collapsed: false })

const { mode, set } = useTheme()

// 四档:亮 / 纸 / 暗 / 跟随系统。「纸」是原来的暖纸面风格,继续兼容。
const options: { key: ThemeMode; icon: string; label: string; hint: string }[] = [
  { key: 'light', icon: 'sun', label: '晨', hint: '现代亮色:冷白底,主操作用品牌色' },
  { key: 'classic', icon: 'palette', label: '纸', hint: '经典亮色:暖纸底,墨色主操作' },
  { key: 'dark', icon: 'moon', label: '暗', hint: '夜里值守' },
  { key: 'system', icon: 'system', label: '自动', hint: '跟随系统的明暗' },
]

const current = computed(() => options.find((o) => o.key === mode.value) ?? options[3]!)

// 收成图标轨时只留一个按钮:点一下切到下一个模式,当前的模式就是图标本身。
function cycle() {
  const i = options.findIndex((o) => o.key === mode.value)
  const next = options[(i + 1) % options.length]
  if (next) set(next.key)
}
</script>

<template>
  <button
    v-if="props.collapsed"
    class="btn-icon"
    :aria-label="'外观:' + current.label"
    :title="'外观:' + current.label + ' · ' + current.hint"
    @click="cycle"
  >
    <AppIcon :name="current.icon" :size="16" />
  </button>

  <!-- 展开时给文字:四个图标并排读不出差别,「晨 / 纸」这种名字才说得清区别 -->
  <div v-else class="tabs w-full" role="group" aria-label="外观">
    <button
      v-for="t in options"
      :key="t.key"
      class="tab flex-1 justify-center px-1"
      :class="mode === t.key ? 'tab-active' : ''"
      :aria-pressed="mode === t.key"
      :title="t.hint"
      @click="set(t.key)"
    >
      <AppIcon :name="t.icon" :size="13" />
      {{ t.label }}
    </button>
  </div>
</template>
