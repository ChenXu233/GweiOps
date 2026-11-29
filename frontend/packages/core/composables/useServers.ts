// packages/core/composables/useServers.ts
// 服务器清单:一台服务器 + 它名下 runs / listens 的运行资源。
//
// 全部只读。这一页不做任何写:在服务器上跑命令是另一条权限(servers.terminal)
// 和另一条通道,不因为"能看见清单"就出现在这里。
import { computed, onMounted, ref } from 'vue'
import { ResourcesApi } from '../api/client'
import { apiUrl, request } from '../api/typed'
import { explainError } from '../api/explain'
import { mockResources } from '../mock/servers'
import type { ResourceNode, ServerHealth, ServerView } from '../types/servers'

/** 运行资源的四种 kind。名字与 inventory-discovery 插件产出的 kind 一致。 */
const RUNTIME_KINDS = ['process', 'service', 'container', 'port'] as const

function attributesOf(node: ResourceNode): Record<string, unknown> {
  return (node.attributes ?? {}) as Record<string, unknown>
}

/** 清单健康:stale 不是"没见过",是"上次见过、现在不知道"。 */
export function healthOf(node: ResourceNode): ServerHealth {
  const attributes = attributesOf(node)
  if (attributes.stale === true) return 'stale'
  const health = String(attributes.health ?? '')
  if (health === 'stale') return 'stale'
  if (health === 'ok' || health === 'running') return 'ok'
  return 'unknown'
}

/** 一台服务器的采集时间。没有就如实说没有,不拿 created_at 充当。 */
export function collectedAtOf(node: ResourceNode): string {
  return String(attributesOf(node).collected_at ?? attributesOf(node).last_seen ?? '')
}

/**
 * 把扁平的资源清单按 server_external_id 摊开。
 *
 * 运行资源与服务器的关系来自采集时写下的 `server_external_id`(同一台机器上
 * 所有资源共用),不是靠 slug 前缀猜。认不出属于谁的运行资源就不显示:
 * 摆在错的那台下面比不显示更糟。
 */
export function groupByServer(resources: ResourceNode[]): ServerView[] {
  const servers = resources.filter((item) => item.kind === 'server')
  const byExternalId = new Map<string, ServerView>()
  const views: ServerView[] = servers.map((server) => {
    const view: ServerView = {
      server,
      processes: [],
      services: [],
      containers: [],
      ports: [],
    }
    const externalId = String(attributesOf(server).external_id ?? '')
    if (externalId) byExternalId.set(externalId, view)
    return view
  })

  for (const item of resources) {
    if (!(RUNTIME_KINDS as readonly string[]).includes(item.kind)) continue
    const owner = byExternalId.get(String(attributesOf(item).server_external_id ?? ''))
    if (!owner) continue
    if (item.kind === 'process') owner.processes.push(item)
    else if (item.kind === 'service') owner.services.push(item)
    else if (item.kind === 'container') owner.containers.push(item)
    else owner.ports.push(item)
  }

  for (const view of views) {
    for (const bucket of [view.processes, view.services, view.containers, view.ports]) {
      bucket.sort((a, b) => a.name.localeCompare(b.name))
    }
  }
  return views.sort((a, b) => a.server.name.localeCompare(b.server.name))
}

export function useServers() {
  const useMock = useRuntimeConfig().public.useMock === true
  const resources = ref<ResourceNode[]>([])
  const loading = ref(true)
  /** 人话:原因是 explainError 给的,页面那一行直接显示它 */
  const error = ref('')
  const collecting = ref(false)
  const collectNote = ref('')
  const collectError = ref('')

  async function fetch() {
    loading.value = true
    error.value = ''
    try {
      // 接口回的是 {items,total}:列表页只摊开 items,不去猜 total 与它是否相等。
      // 服务端渲染时也要这份清单:空清单先画出来、挂载后再填,就是一次水合不一致。
      const listed = useMock
        ? { items: mockResources }
        : await request<{ items: ResourceNode[] }>(apiUrl('/api/resources', { kind: 'server' }))
      resources.value = listed.items
    } catch (e) {
      const why = explainError(e)
      error.value = `${why.message} ${why.next}`.trim()
      resources.value = []
    } finally {
      loading.value = false
    }
  }

  /** 再采一次。这是唯一会动平台清单的动作,改的不是服务器。 */
  async function collect() {
    if (collecting.value) return
    collecting.value = true
    collectNote.value = ''
    collectError.value = ''
    try {
      const result = await ResourcesApi.discover()
      const failed = result.errors ?? []
      collectNote.value = failed.length
        ? `采集完成:${result.total} 条资源,${failed.length} 台失败 —— ` +
          failed.map((one) => `${one.target}:${one.error}`).join(';')
        : `采集完成:${result.total} 条资源。`
      await fetch()
    } catch (e) {
      const why = explainError(e)
      collectError.value = `采集失败:${why.message} ${why.next}`.trim()
    } finally {
      collecting.value = false
    }
  }

  const servers = computed(() => groupByServer(resources.value))

  const counts = computed(() => ({
    total: servers.value.length,
    stale: servers.value.filter((view) => healthOf(view.server) === 'stale').length,
    runtime: resources.value.filter((item) =>
      (RUNTIME_KINDS as readonly string[]).includes(item.kind),
    ).length,
  }))

  // 服务端那一次的结果随 payload 下发;客户端水合读它,挂载后再取一次。
  fetch()
  if (import.meta.client) onMounted(() => fetch())

  return {
    useMock,
    resources,
    servers,
    counts,
    loading,
    error,
    collecting,
    collectNote,
    collectError,
    collect,
    refresh: fetch,
  }
}
