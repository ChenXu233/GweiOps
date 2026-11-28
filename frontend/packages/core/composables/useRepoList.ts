import { computed, ref } from 'vue'
import { ReposApi, PluginsApi } from '../api/client'
import { explainError } from '../api/explain'
import { mockRepos, mockPlugins } from '../mock'
import type { Repo, Plugin } from '../types/repos'
import type { PluginManifestDTO } from '../types/plugin'

/** engine 清单 DTO → 前端 Plugin 形状。`enabled` 取引擎给的值。 */
function toPlugin(m: PluginManifestDTO): Plugin {
  return {
    id: m.name,
    name: m.name,
    description: m.description,
    author: 'official',
    price: null,
    enabled: m.lifecycle ? m.lifecycle.status === 'available' : m.enabled === true,
    platform_available: m.platform_available !== false,
    tenant_enabled: m.tenant_enabled !== false,
    reason: m.reason ?? '',
    error: m.error ?? '',
    instances: m.instances ?? [],
    version: m.version,
    type: m.type,
    capabilities: m.capabilities ?? [],
    pageTitle: m.pages?.[0]?.title || undefined,
    lifecycle: m.lifecycle ?? undefined,
    release: m.release || `${m.name}@${m.version}`,
  }
}

export function useRepoList() {
  const useMock = useRuntimeConfig().public.useMock === true
  // 仓库列表属于一个工作区:同一个仓库名在两个工作区里是两份数据。
  // 工作区由调用层补进路径(typed.ts 的 scopePath),这里不带参数。
  const repos = ref<Repo[]>([])
  const plugins = ref<Plugin[]>([])
  const loading = ref(true)
  /** 原始错误留着,原因由页面用 api/explain.ts 说;这里不自己拼文案 */
  const repoError = ref<unknown>(null)
  const pluginError = ref<unknown>(null)

  async function fetch() {
    loading.value = true
    repoError.value = null
    pluginError.value = null
    try {
      if (useMock) {
        repos.value = mockRepos
        plugins.value = mockPlugins
      } else {
        // 两类清单各自结算:插件 403 不能把已经读到的仓库也变成失败/空态。
        const [repoResult, pluginResult] = await Promise.allSettled([
          ReposApi.list(),
          PluginsApi.manifests().then((manifests) => manifests.map(toPlugin)),
        ])
        if (repoResult.status === 'fulfilled') repos.value = repoResult.value
        else repoError.value = repoResult.reason
        if (pluginResult.status === 'fulfilled') plugins.value = pluginResult.value
        else pluginError.value = pluginResult.reason
      }
    } finally {
      loading.value = false
    }
  }

  if (import.meta.client) fetch()

  const toggling = ref<string | null>(null)
  const actionError = ref('')

  async function setEnabled(name: string, enabled: boolean) {
    toggling.value = name
    actionError.value = ''
    try {
      if (enabled) await PluginsApi.enable(name)
      else await PluginsApi.disable(name)
      await fetch()
    } catch (e) {
      const why = explainError(e)
      actionError.value = `${why.message} ${why.next}`.trim()
    } finally {
      toggling.value = null
    }
  }

  async function rescan() {
    toggling.value = '*'
    actionError.value = ''
    try {
      await PluginsApi.rescan()
      await fetch()
    } catch (e) {
      const why = explainError(e)
      actionError.value = `${why.message} ${why.next}`.trim()
    } finally {
      toggling.value = null
    }
  }

  const enabledCount = computed(() => plugins.value.filter((p) => p.enabled).length)

  return {
    repos,
    plugins,
    enabledCount,
    loading,
    repoError,
    pluginError,
    actionError,
    toggling,
    setEnabled,
    rescan,
    refresh: fetch,
  }
}
