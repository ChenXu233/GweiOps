<script setup lang="ts">
import { describeApiRequestError } from '~/utils/apiRequestError'

const props = withDefaults(defineProps<{
  error: unknown
  title?: string
  fallback?: string
}>(), {
  title: '数据读取失败',
  fallback: '请求失败，请稍后重试。',
})

const info = computed(() => describeApiRequestError(props.error, props.fallback))
const hasSpecificReason = computed(() =>
  !!info.value.message && !/^(forbidden|http 403|403)$/i.test(info.value.message),
)
</script>

<template>
  <div class="panel border-coral/30 bg-coral/5 p-4 text-[12.5px] text-coral" role="alert">
    <p class="font-medium">{{ info.forbidden ? '没有查看权限（403）' : title }}</p>
    <p v-if="info.forbidden" class="mt-1 leading-relaxed">
      当前账号没有访问这部分数据的权限。
      <span v-if="hasSpecificReason">{{ info.message }}</span>
    </p>
    <p v-else class="mt-1 leading-relaxed">{{ info.message }}</p>
    <p v-if="info.forbidden" class="mt-1 leading-relaxed">
      请联系工作区管理员检查并开通相应权限。
    </p>
  </div>
</template>
