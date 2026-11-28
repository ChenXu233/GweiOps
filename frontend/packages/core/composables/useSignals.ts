import { computed, ref } from 'vue'
import { SignalsApi } from '../api/signals'
import { explainError } from '../api/explain'
import { mockSignalPlugins, mockSignalRepos } from '../mock/signals'
import type { PluginManifestDTO } from '../types/plugin'
import type { Repo } from '../types/repos'
import type { CapabilityGroup, CapabilityProvider, SignalEntry } from '../types/signals'

interface SourceDescription {
  source: string
  label: string
}

export function useSignals() {
  const useMock = useRuntimeConfig().public.useMock === true
  const repos = ref<Repo[]>([])
  const plugins = ref<PluginManifestDTO[]>([])
  const sources = ref<SourceDescription[]>([])
  const loading = ref(true)
  const error = ref('')

  // 每个已启用来源只有一个通用入口;路径、显示名都由引擎的适配器目录回答。
  const entries = computed<SignalEntry[]>(() => sources.value.map((item) => ({
    path: `/webhook/${item.source}`,
    method: 'POST',
    title: `${item.label} Webhook`,
    events: '事件名、验签与触发词由该来源的适配器声明',
    tenant: '代码仓库按来源 + 仓库全名进入唯一接入工作区',
    handoff: '适配器验签 → 唯一工作区路由 → 去重入队',
  })))

  async function fetch() {
    loading.value = true
    error.value = ''
    try {
      if (useMock) {
        repos.value = mockSignalRepos
        plugins.value = mockSignalPlugins
        sources.value = [{ source: 'github', label: 'GitHub' }]
      } else {
        const [r, manifests, sourceCatalog] = await Promise.all([
          SignalsApi.repos(),
          SignalsApi.manifests(),
          SignalsApi.sources(),
        ])
        repos.value = r
        plugins.value = manifests
        sources.value = sourceCatalog
      }
    } catch (e) {
      // 存人话而不是原始对象:模板里那一行要显示原因,不是「确认引擎在跑」
      const why = explainError(e)
      error.value = `${why.message} ${why.next}`.trim()
    } finally {
      loading.value = false
    }
  }

  const capabilities = computed<CapabilityGroup[]>(() => {
    const groups = new Map<string, CapabilityProvider[]>()
    for (const plugin of plugins.value) {
      for (const name of plugin.capabilities ?? []) {
        const provider: CapabilityProvider = {
          name: plugin.name,
          version: plugin.version,
          type: plugin.type,
          description: plugin.description,
        }
        const bucket = groups.get(name)
        if (bucket) bucket.push(provider)
        else groups.set(name, [provider])
      }
    }
    return Array.from(groups.entries())
      .map(([name, providers]) => ({ name, providers }))
      .sort((a, b) => a.name.localeCompare(b.name))
  })

  if (import.meta.client) fetch()

  return {
    entries,
    repos,
    plugins,
    capabilities,
    loading,
    error,
    refresh: fetch,
  }
}
