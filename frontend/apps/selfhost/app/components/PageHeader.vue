<script setup lang="ts">
/**
 * 统一的页头:眉标 + 标题 + 一句话说明 + 右侧动作位。
 *
 * 全站每个页面都从这里开始,不再各页手写 header。
 * - meta 放「多少条」这类和标题同级的计数,读起来像标题的一部分,不是一排按钮
 * - actions 只放这一页真正的动作:主动作在右、次要动作在左,顺序固定
 */
defineProps<{ eyebrow?: string; title: string; description?: string }>()
</script>

<template>
  <!-- 标题与动作在同一行:窄屏上动作位也不换行,免得「刷新」孤零零掉到说明下面 -->
  <header>
    <div class="flex items-start justify-between gap-x-4 gap-y-2">
      <div class="min-w-0">
        <div v-if="eyebrow" class="eyebrow">{{ eyebrow }}</div>
        <!-- 计数跟标题走:读起来像标题的一部分,不是一排按钮 -->
        <div class="flex flex-wrap items-baseline gap-x-3 gap-y-1" :class="eyebrow ? 'mt-2' : ''">
          <h1 class="page-title">{{ title }}</h1>
          <slot name="meta" />
        </div>
      </div>

      <div v-if="$slots.actions" class="flex shrink-0 flex-wrap items-center justify-end gap-2">
        <slot name="actions" />
      </div>
    </div>

    <p v-if="description" class="page-desc">{{ description }}</p>
  </header>
</template>
