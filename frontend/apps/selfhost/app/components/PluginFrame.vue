<script setup lang="ts">
// 插件 UI 共用沙箱：页面与 global.dock 都只能加载清单内的同源资产。
// iframe 是 opaque origin，跨域只读数据经 source 锁定的 postMessage 桥获取。
import { scopePath } from '@gwei/core/api/typed'
import { BRIDGE_REPLY, bridgeAllowed, pluginAssetUrl, readPluginBridgeRequest } from './pluginFrameUtils'

const props = defineProps<{
  plugin: string
  entry: string
  title: string
}>()

const iframeRef = ref<HTMLIFrameElement | null>(null)
const assetUrl = computed(() => pluginAssetUrl(props.plugin, props.entry))

onMounted(() => {
  if (!assetUrl.value) {
    console.warn(`[PluginFrame] 插件 ${props.plugin} 的页面入口无效，未加载 iframe。`)
  }
})

async function onBridgeMessage(event: MessageEvent) {
  const target = iframeRef.value?.contentWindow ?? null
  const message = readPluginBridgeRequest(event, target)
  if (!message || !target) return

  let payload: Record<string, unknown>
  if (!bridgeAllowed(message.path)) {
    payload = { id: message.id, ok: false, status: 403, body: { error: 'forbidden' } }
  } else {
    try {
      // 桥只接受白名单内的同源 GET；当前工作区段只能由宿主补，插件不能伪造。
      const body = await $fetch(scopePath(message.path))
      payload = { id: message.id, ok: true, status: 200, body }
    } catch (error: any) {
      payload = { id: message.id, ok: false, status: error?.statusCode || 502, body: null }
    }
  }

  // 请求结束后仍只回复当前 iframe。沙箱没有可匹配的 origin，故 opaque-origin
  // postMessage 的 targetOrigin 必须为 '*'；入口处的 origin='null' + source 校验不变。
  if (iframeRef.value?.contentWindow === target) {
    target.postMessage({ type: BRIDGE_REPLY, ...payload }, '*')
  }
}

onMounted(() => window.addEventListener('message', onBridgeMessage))
onUnmounted(() => window.removeEventListener('message', onBridgeMessage))
</script>

<template>
  <iframe
    v-if="assetUrl"
    ref="iframeRef"
    :src="assetUrl"
    sandbox="allow-scripts"
    referrerpolicy="no-referrer"
    :title="title"
  />
</template>
