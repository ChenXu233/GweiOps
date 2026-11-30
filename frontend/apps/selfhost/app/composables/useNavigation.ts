import { IssuesApi } from '@gwei/core/api/client'
import { useWorkspaces } from '@gwei/core/composables/useWorkspaces'
import { useBootstrap } from '@gwei/core/composables/useBootstrap'
import { mockIssueBoard } from '@gwei/core/mock/index'

export interface NavItem {
  to: string
  label: string
  icon: string
  /** 侧边徽标:显示需要人处理的条数。全站只有一个徽标。 */
  badge?: 'waiting'
  /** 一句话说明,鼠标悬停与命令面板里显示 */
  hint?: string
  /** 不属于某一道账的页面(工作区管理):地址就是 `to`,不补工作区段。 */
  global?: boolean
}

export interface NavGroup {
  title: string
  items: NavItem[]
}

/**
 * 全站唯一的导航表:三组,命令面板也直接读它。
 * 顶栏不再放导航——功能一律进侧边,顶栏只留全局动作。
 *
 * 这些页面都在"当前工作区"之内:侧边栏最上面那个选择器换的是工作区,
 * 换完还是同一张导航表。理由见[工作区模型](../../../../../docs/explanation/workspace-model.md)。
 *
 * 控制室、待放行、执行记录都不在这里了:它们问的都是"要我做什么 / 做了什么",
 * 答案在议题板的三段与议题详情的时间线里。页面文件还在,但没有入口——要不要
 * 删掉它们是个单独的决定,见工作分解。
 */
export const navGroups: NavGroup[] = [
  {
    title: '工作区',
    items: [
      { to: '/issues', label: '议题', icon: 'issues', badge: 'waiting', hint: '要你处理的和正在跑的' },
      { to: '/changes', label: '变更账本', icon: 'changes', hint: '每一次改变都是可回滚事件' },
  { to: '/incidents', label: '事故', icon: 'signals', hint: '告警收进来之后发生了什么' },
      { to: '/runs', label: '交给 AI', icon: 'runs', hint: '生成计划、逐步执行、关键点等人' },
    ],
  },
  {
    title: '接入',
    items: [
      { to: '/setup', label: '开通向导', icon: 'settings', hint: '按真实检查完成来源接入' },
      { to: '/repos', label: '仓库', icon: 'repos', hint: '这个工作区里有哪些仓库' },
      { to: '/servers', label: '服务器', icon: 'server', hint: '只读清单:进程、服务、容器、端口' },
      { to: '/signals', label: '信号源', icon: 'signals', hint: '从哪儿接收外部信号' },
      { to: '/marketplace', label: '插件', icon: 'plugins', hint: '能力由插件提供' },
      { to: '/mcp', label: 'MCP 接入', icon: 'key-round', hint: '给外界的 agent 发密钥' },
    ],
  },
  {
    title: '工作区管理',
    items: [
      { to: '/workspaces', label: '工作区', icon: 'layers', hint: '这个账号能进的工作区与开通进度', global: true },
      { to: '/observability', label: '指标观测', icon: 'observability', hint: '引擎与插件上报的实时指标' },
      { to: '/team', label: '成员', icon: 'users', hint: '谁在用、能做什么、做过什么' },
      { to: '/settings', label: '设置', icon: 'settings', hint: '这个工作区的接入、密钥与外观' },
    ],
  },
]

export function flattenNav(groups: NavGroup[] = navGroups): NavItem[] {
  return groups.flatMap((g) => g.items)
}

/** 导航与命令面板共用服务端返回的可见功能,不按部署名称拼功能。 */
export function useVisibleNav() {
  const useMock = useRuntimeConfig().public.useMock === true
  const { data } = useBootstrap()
  const groups = computed<NavGroup[]>(() => {
    if (useMock || !data.value) return navGroups
    const visible = new Set(data.value.features.map((feature: { route: string }) => feature.route))
    return navGroups
      .map((group) => ({ ...group, items: group.items.filter((item) => visible.has(item.to)) }))
      .filter((group) => group.items.length > 0)
  })
  return { groups }
}

/**
 * 侧边徽标计数:只有"等我"这一条。
 * 拉不到或为 403 时是 null:数量未知不能伪装成 0,也不显示徽标。
 */
export function useNavCounts() {
  const useMock = useRuntimeConfig().public.useMock === true
  const waiting = ref<number | null>(null)
  // 徽标是**当前工作区**的数:换工作区要跟着换,别拿上一道账的数字挂在那里。
  const { picked } = useWorkspaces()

  async function fetch() {
    try {
      waiting.value = useMock
        ? mockIssueBoard.counts.waiting ?? 0
        : (await IssuesApi.board({ limit: 200 })).counts.waiting ?? 0
    } catch {
      waiting.value = null
    }
  }

  if (import.meta.client) {
    fetch()
    // 换工作区立刻换数,别等下一轮轮询(徽标会挂 30 秒的旧值)。
    watch(picked, () => {
      waiting.value = null
      fetch()
    })
    const timer = setInterval(fetch, 30_000)
    onUnmounted(() => clearInterval(timer))
  }

  function countFor(badge?: NavItem['badge']): number | null {
    return badge === 'waiting' ? waiting.value : null
  }

  return { waiting, countFor, refresh: fetch }
}

/** 命令面板开关:侧边栏与顶栏共用同一份状态。 */
export function usePalette() {
  const open = useState<boolean>('gwei-palette-open', () => false)
  function show() {
    open.value = true
  }
  function hide() {
    open.value = false
  }
  function toggle() {
    open.value = !open.value
  }
  return { open, show, hide, toggle }
}
