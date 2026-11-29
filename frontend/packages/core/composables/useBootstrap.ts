// 首屏元数据只读一份:身份、工作区、健康、可见功能与推荐动作共享同一个请求。
import { BootstrapApi } from '../api/client'
import { request, apiUrl } from '../api/typed'

export type BootstrapData = Awaited<ReturnType<typeof BootstrapApi.get>>

/** mock 模式的 bootstrap 形状:没有引擎,也就只有一个演示工作区。 */
function demoBootstrap(): BootstrapData {
  return {
    actor: {},
    instance: { status: 'mock', version: '' },
    workspaces: {
      current: 'default',
      items: [{ slug: 'default', name: '演示工作区', repos: 3, sources: ['github'] }],
    },
    workspace: { slug: 'default', resource_scopes: [], setup: null, setup_error: '' },
    features: [],
    recommended_action: { key: 'issues', label: '查看议题', route: '/issues', reason: '' },
  } as unknown as BootstrapData
}

/**
 * 首屏那一份答案。服务端取一次,经 payload 交给客户端 —— 水合读的就是渲染用的
 * 那一份,客户端不再"先画空的、再取一次改 DOM"。
 *
 * 失败不抛:未登录、引擎暂时不通时页面仍要画出来,跳不跳登录页由路由中间件按
 * 现有规则决定。所以失败是 `null`,而不是让整页变成错误页。
 */
export function useBootstrap() {
  const useMock = useRuntimeConfig().public.useMock === true
  // mock 与真实是两份不同的答案,分键缓存:同一个浏览器里切档位不会读到上一份。
  const key = useMock ? 'gwei-bootstrap-mock' : 'gwei-bootstrap'

  const { data, pending, error, refresh } = useAsyncData<BootstrapData | null>(
    key,
    async () => {
      if (useMock) return demoBootstrap()
      try {
        return await request<BootstrapData>(apiUrl('/api/bootstrap'))
      } catch {
        return null
      }
    },
    { default: () => null },
  )

  /** 要新数时调用(换工作区、页面上的「重试」)。首屏不用它:服务端已经取过。 */
  async function load(force = false): Promise<BootstrapData | null> {
    if (force) await refresh()
    return data.value
  }

  return { data, loading: pending, error, load }
}
