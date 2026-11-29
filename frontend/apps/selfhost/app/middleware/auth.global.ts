import type { RouteLocationNormalized } from 'vue-router'
// 匿名入口只放行明确公开的页面;其他受保护路由登录后回到原链接。
export default defineNuxtRouteMiddleware(async (to: RouteLocationNormalized) => {
  if (to.path === '/login' || to.path === '/invite') return
  const config = useRuntimeConfig()
  // 演示模式没有引擎,门禁整条不生效;顶栏会明确显示“演示模式”。
  if (config.public.useMock) return

  const requestFetch = useRequestFetch()
  // 营销页不是 SaaS 的同义词:只有自助注册公开时才允许匿名访问。
  if (to.path === '/' && config.public.mode === 'saas') {
    try {
      const policy = await requestFetch<{ enabled: boolean }>('/api/auth/registration/policy')
      if (policy.enabled) return
    } catch {
      // 策略读不到时失败关闭,继续要求会话。
    }
  }

  const login = () => navigateTo({
    path: '/login',
    query: { redirect: to.fullPath },
  }, { replace: true })

  try {
    const status = await requestFetch<{ needs_setup: boolean; authenticated: boolean }>(
      '/api/auth/status',
    )
    if (status.needs_setup || !status.authenticated) return login()
  } catch {
    return login()
  }
})
