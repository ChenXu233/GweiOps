// 服务端渲染那一轮请求的凭据转发。
//
// 浏览器里的 `/api` 是同源请求,cookie 跟着走;页面渲染发生在 Node 里,那里没有
// 浏览器,`fetch('/api/bootstrap')` 既不带 cookie 也没有域。第一次渲染因此会变成
// 匿名请求:首屏要么只剩登录页,要么和客户端取回来的不一样(水合不一致)。
//
// 这里把同一次请求的 cookie / authorization 交给 `request()`,规则与
// `server/api/[...path].ts` 的代理完全一样:只转发调用方自己的凭据,不另造一个。
// 响应里下发的 Set-Cookie 在这里不需要,所以只透传请求头。
import { setServerFetch } from '@gwei/core/api/typed'

export default defineNuxtPlugin(() => {
  const requestFetch = useRequestFetch()
  const headers = useRequestHeaders(['cookie', 'authorization'])

  setServerFetch(((url: string, options: Record<string, unknown> = {}) => {
    const given = (options.headers ?? {}) as Record<string, string>
    return requestFetch(url, { ...options, headers: { ...headers, ...given } })
  }) as typeof globalThis.$fetch)
})
