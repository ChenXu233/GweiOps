// 工作区 = 租户。当前工作区在路径里;列表与身份、健康、功能共用 Bootstrap。
import { computed } from 'vue'
import { useBootstrap } from './useBootstrap'
import { setWorkspaceScope } from '../api/typed'
import type { Workspace } from '../types/repos'

export function useWorkspaces() {
  const currentSlug = useState<string>('gwei-workspace-slug', () => '')
  const useMock = useRuntimeConfig().public.useMock === true
  const items = useState<Workspace[]>('gwei-workspaces', () => [])
  const { data: bootstrap, loading, error, load } = useBootstrap()

  setWorkspaceScope(() => currentSlug.value)

  async function fetch(refresh = false): Promise<void> {
    if (import.meta.server) return
    if (useMock) {
      items.value = [{ slug: 'default', name: '演示工作区', repos: 3, sources: ['github'] }]
      loading.value = false
      error.value = null
    } else {
      const response = await load(refresh)
      if (!response) return
      // 读的过程中换了工作区:这是上一道账的答案,不能覆盖新上下文。
      if (currentSlug.value && response.workspace.slug !== currentSlug.value) return
      items.value = response.workspaces.items ?? []
      currentSlug.value = response.workspaces.current || items.value[0]?.slug || ''
    }
    if (!items.value.some((w) => w.slug === currentSlug.value)) {
      currentSlug.value = items.value[0]?.slug ?? ''
    }
  }

  function syncFromRoute() {
    const route = useRoute()
    const parts = route.path.split('/').filter(Boolean)
    if (parts[0] !== 'workspaces' || !parts[1]) return
    if (currentSlug.value !== parts[1]) {
      currentSlug.value = parts[1]
      if (import.meta.client) fetch()
    }
  }

  function hrefFor(path: string, slug = currentSlug.value): string {
    if (!slug) return path
    return `/workspaces/${encodeURIComponent(slug)}${path.startsWith('/') ? path : `/${path}`}`
  }

  if (import.meta.client) fetch()

  const current = computed(
    () => items.value.find((w) => w.slug === currentSlug.value) ?? items.value[0],
  )

  function select(slug: string) {
    currentSlug.value = slug
  }

  return {
    items,
    current,
    picked: currentSlug,
    select,
    hrefFor,
    loading,
    error,
    refresh: () => fetch(true),
    syncFromRoute,
    bootstrap,
  }
}
