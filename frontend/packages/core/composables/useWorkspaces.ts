// 工作区 = 租户。当前工作区在路径里;列表与身份、健康、功能共用 Bootstrap。
import { computed } from 'vue'
import { useBootstrap } from './useBootstrap'
import { setWorkspaceScope } from '../api/typed'
import type { Workspace } from '../types/repos'

export function useWorkspaces() {
  const currentSlug = useState<string>('gwei-workspace-slug', () => '')
  const items = useState<Workspace[]>('gwei-workspaces', () => [])
  const { data: bootstrap, load } = useBootstrap()

  setWorkspaceScope(() => currentSlug.value)

  /**
   * 把 bootstrap 里的工作区段抄进这两格。服务端渲染时也走这里:首屏的工作区名与
   * 链接因此是最终值,不必等客户端再取一次。
   *
   * 返回 false 表示这次读到的不是他真正在看的那一道账 —— 读的过程中换了工作区,
   * 上一道账的答案不能覆盖新上下文。
   */
  function adopt(slug = currentSlug.value): boolean {
    const data = bootstrap.value
    if (!data) return false
    const list = data.workspaces.items ?? []
    const named = data.workspaces.current || list[0]?.slug || ''
    // 读的时候已经在另一道账上:这份答案是上一道的,整份丢掉。
    if (slug && named && slug !== named) return false
    items.value = list
    currentSlug.value = named
    if (!items.value.some((w: Workspace) => w.slug === currentSlug.value)) {
      currentSlug.value = items.value[0]?.slug ?? ''
    }
    return true
  }

  // 首屏:payload 里那份答案已经在了(服务端取的),抄进来就是了。
  adopt()

  /** 重新问一次并抄进状态。换工作区、点「刷新」时用。 */
  async function fetch(refresh = false): Promise<void> {
    const response = await load(refresh)
    if (!response) return
    adopt()
  }

  function syncFromRoute() {
    const route = useRoute()
    const parts = route.path.split('/').filter(Boolean)
    if (parts[0] !== 'workspaces' || !parts[1]) return
    if (currentSlug.value !== parts[1]) {
      currentSlug.value = parts[1]
      if (import.meta.client) fetch(true)
    }
  }

  function hrefFor(path: string, slug = currentSlug.value): string {
    if (!slug) return path
    return `/workspaces/${encodeURIComponent(slug)}${path.startsWith('/') ? path : `/${path}`}`
  }

  const current = computed(
    () => items.value.find((w: Workspace) => w.slug === currentSlug.value) ?? items.value[0],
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
    refresh: () => fetch(true),
    syncFromRoute,
    bootstrap,
  }
}
