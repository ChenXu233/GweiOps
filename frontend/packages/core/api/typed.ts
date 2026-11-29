// packages/core/api/typed.ts
//
// 同源调用 + 类型来自 ../../../contracts/openapi.json(经 pnpm gen:api 生成)。
// 加接口不再手抄字段:路径、路径参数、响应体都由 schema 推出来。
//
//   const issues = await api.get('/api/issues')                 // IssueDTO[]
//   const one    = await api.get('/api/issues/{issue_id}', { path: { issue_id: id } })
//   const blocked= await api.get('/api/changes', { query: { verdict: 'blocked' } })
//   await api.post('/api/changes/{unit_id}/approve', { path: { unit_id: id } })
//
import type { paths } from './schema'

type Paths = paths
type Method = 'get' | 'post' | 'put' | 'delete'

/** 哪些路径支持某个方法。 */
type RoutesWith<M extends Method> = {
  [P in keyof Paths]: Paths[P] extends Record<M, unknown> ? P : never
}[keyof Paths]

type JsonBody<Op> = Op extends { responses: { 200: { content: { 'application/json': infer B } } } }
  ? B
  : Op extends { responses: { 202: { content: { 'application/json': infer B } } } }
    ? B
    : never

/** 某个 路径 × 方法 的 200 响应体类型。 */
export type ResponseOf<P extends RoutesWith<M>, M extends Method> = Paths[P] extends Record<
  M,
  infer Op
>
  ? JsonBody<Op>
  : never

type PathParams<P extends string> = P extends `${string}{${infer Name}}${infer Rest}`
  ? { [K in Name | keyof PathParams<`{${Rest}`>]: string | number }
  : never

export interface CallOptions<P extends string> {
  /** 填 {name} 占位符;名字拼错在编译期就会报错 */
  path?: [PathParams<P>] extends [never] ? never : PathParams<P>
  query?: Record<string, string | number | boolean | undefined | null>
  signal?: AbortSignal
}

export interface PostOptions<P extends string> extends CallOptions<P> {
  body?: unknown
}

const BASE = ''

// 工作区写在路径里,不是查询串也不是请求头。所以每个调用点都要说清"这一条落在
// 哪个工作区上" —— 页面上它来自 `useWorkspaces()`,别再让每处自己拼一次。
let workspaceScope: () => string = () => ''

/** 设一次"当前在哪个工作区"。返回空串 = 不带工作区段(老接口、机器调用)。 */
export function setWorkspaceScope(read: () => string): void {
  workspaceScope = read
}

/** `/api/issues` → `/api/workspaces/acme/issues`。已经带了就别套第二层。 */
export function scopePath(path: string): string {
  const slug = workspaceScope()
  if (!slug || !path.startsWith('/api/')) return path
  // 这三个不属于某个工作区:工作区列表、健康检查、登录注册。套上那一段会被
  // 引擎当成"这个工作区里的 /api/health",登录更是直接找不到路由。
  const global =
    path.startsWith('/api/workspaces') ||
    path.startsWith('/api/health') ||
    path.startsWith('/api/auth/')
  if (global) return path
  return `/api/workspaces/${encodeURIComponent(slug)}${path.slice(4)}`
}

function fillPath(template: string, params?: Record<string, string | number>): string {
  if (!params) return template
  return template.replace(/\{(\w+)\}/g, (_, key: string) => {
    const value = params[key]
    if (value === undefined) throw new Error(`missing path param: ${key}`)
    return encodeURIComponent(String(value))
  })
}

function withQuery(url: string, query?: CallOptions<string>['query']): string {
  if (!query) return url
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null) continue
    search.set(key, String(value))
  }
  const qs = search.toString()
  return qs ? `${url}?${qs}` : url
}

/**
 * 接口失败的统一形状。status 与 detail 都留着,是因为上层要按状态码分类
 * (见 api/explain.ts);message 只是它们的拼法,别拿去给人看。
 */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
  ) {
    super(`API error: ${status} ${detail}`)
    this.name = 'ApiError'
  }
}

/** 从一次失败的响应里取出人话。自己写 fetch 的调用点(SSE、PATCH)也用它,别各写一份。 */
export async function detailOfResponse(res: Response): Promise<string> {
  // 引擎的 422 会把"哪个字段、为什么不合法"写在 detail 里;只报状态码等于把原因丢掉。
  let detail = res.statusText
  try {
    const body = (await res.clone().json()) as {
      detail?: unknown
      data?: { detail?: unknown }
    }
    // 直连引擎时是 detail;经 Nitro 代理转发时被包在 data 里
    const raw = body?.detail ?? body?.data?.detail
    if (typeof raw === 'string' && raw) detail = raw
    else if (raw) detail = JSON.stringify(raw)
  } catch {
    // 不是 JSON 就保留 statusText
  }
  return detail
}

/**
 * 服务端渲染时的那一次请求走哪边。
 *
 * 浏览器里的 `/api` 是同源请求,自己带着会话 cookie;服务端渲染没有浏览器,
 * `fetch('/api/…')` 连域都没有。所以 SSR 必须换成一次"替页面发起"的请求 ——
 * `useRequestFetch()` 把调用方的 cookie / authorization 原样转过去,与 Nitro
 * 代理同一条规则(server/api/[...path].ts)。不转的话 SSR 全是匿名请求:首屏
 * 只是登录页,或者干脆 502。
 */
let serverFetch: typeof globalThis.$fetch | null = null

/** 由插件注册(`plugin:gwei-bootstrap.server.ts`);浏览器里不需要也不该调。 */
export function setServerFetch(fetchImpl: typeof globalThis.$fetch): void {
  serverFetch = fetchImpl
}

/**
 * 一次读请求。首屏那些数据服务端要先取一遍、经 payload 交给客户端,所以
 * 同一个调用点在两边都得能用 —— 客户端照常 `fetch`,服务端换成转发了凭据的那份。
 */
export function request<T>(url: string, init: RequestInit = {}): Promise<T> {
  if (import.meta.server && serverFetch) {
    return serverFetch<T>(url, init as Parameters<typeof globalThis.$fetch>[1])
  }
  return send<T>(url, init)
}

/** `/api/issues` 带上当前工作区段与查询串。调用点不必自己拼。 */
export function apiUrl(path: string, query?: CallOptions<string>['query']): string {
  return withQuery(scopePath(path), query)
}

async function send<T>(url: string, init: RequestInit): Promise<T> {
  const res = await fetch(BASE + url, init)
  if (!res.ok) {
    throw new ApiError(res.status, await detailOfResponse(res))
  }
  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

export const api = {
  delete<P extends RoutesWith<'delete'>>(
    path: P,
    options?: CallOptions<P>,
  ): Promise<ResponseOf<P, 'delete'>> {
    const url = withQuery(scopePath(fillPath(path, options?.path as never)), options?.query)
    return send<ResponseOf<P, 'delete'>>(url, { method: 'DELETE', signal: options?.signal })
  },

  get<P extends RoutesWith<'get'>>(path: P, options?: CallOptions<P>): Promise<ResponseOf<P, 'get'>> {
    // 读也带工作区段:引擎在没写那一段时按"他最早的那条成员关系"回答,多工作区
    // 的人于是读的是另一道账;写接口已经带段,读写各落一个工作区就更糟。
    const url = withQuery(scopePath(fillPath(path, options?.path as never)), options?.query)
    return send<ResponseOf<P, 'get'>>(url, { method: 'GET', signal: options?.signal })
  },

  post<P extends RoutesWith<'post'>>(
    path: P,
    options?: PostOptions<P>,
  ): Promise<ResponseOf<P, 'post'>> {
    const url = withQuery(scopePath(fillPath(path, options?.path as never)), options?.query)
    return send<ResponseOf<P, 'post'>>(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: options?.body === undefined ? undefined : JSON.stringify(options.body),
      signal: options?.signal,
    })
  },

  put<P extends RoutesWith<'put'>>(
    path: P,
    options?: PostOptions<P>,
  ): Promise<ResponseOf<P, 'put'>> {
    const url = withQuery(scopePath(fillPath(path, options?.path as never)), options?.query)
    return send<ResponseOf<P, 'put'>>(url, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: options?.body === undefined ? undefined : JSON.stringify(options.body),
      signal: options?.signal,
    })
  },
}
