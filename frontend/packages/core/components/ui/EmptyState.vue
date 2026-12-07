<script setup lang="ts">
// 空状态:一个图标 + 一句「这里没有什么」+ 一句「怎么才会有」。
// 没有下一步可给的时候不画按钮 —— 画一个点了没反应的按钮正是这张单要修的病。
withDefaults(
  defineProps<{ icon?: string; title?: string; hint?: string }>(),
  { icon: 'inbox', title: '这里什么都没有' },
)
</script>

<template>
  <div class="flex flex-col items-center justify-center gap-2.5 px-6 py-14 text-center">
    <span class="grid h-10 w-10 place-items-center rounded-tile border border-line bg-well/60 text-ink-faint">
      <AppIcon :name="icon" :size="17" />
    </span>
    <p class="text-[13px] font-medium text-ink">{{ title }}</p>
    <p v-if="hint" class="max-w-sm text-[12px] leading-relaxed text-ink-soft">{{ hint }}</p>
    <slot />
  </div>
</template>
