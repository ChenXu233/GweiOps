// packages/core/api/explain.ts
//
// 一处把「为什么没反应」说清楚。
//
// 引擎的 detail 本来是人话(哪个字段不合法、缺哪条权限),但全站过去把它包成
// `API error: 403 …` 原样显示,人看到的是状态码而不是原因。这里是唯一剥那层壳的
// 地方,也顺便把原因归成四类:没权限 / 没配好 / 后端不在 / 校验没过 —— 每类给一句
// 人话 + 下一步。分类只按状态码与 detail 里的字样判,不猜业务。
import { ApiError } from './typed'

export type ErrorKind = 'permission' | 'config' | 'offline' | 'invalid' | 'other'

export interface ExplainedError {
  kind: ErrorKind
  /** 拿到的状态码;请求没走到引擎时是 null */
  status: number | null
  /** 为什么不行 */
  message: string
  /** 下一步该怎么办 */
  next: string
}

/** 引擎说「这一项还没配」时用的字样;命中这些字样的错归到「没配好」。 */
const CONFIG_HINTS = ['没有配置', '未配置', '没配置', '没有开启', '未开启', '还没有配', '没装']

const NETWORK_HINTS = ['failed to fetch', 'networkerror', 'load failed', 'fetch failed', 'network request failed']

/**
 * 从各种错误形状里捞出状态码与 detail。$fetch 抛的是 FetchError,api 抛的是 ApiError。
 *
 * 经 Nitro 代理转发时,引擎的 `{detail}` 会被再包一层:响应体是
 * `{statusCode, statusMessage, data: {detail}}`,所以两层都要看。
 */
function unwrap(e: unknown): { status: number; detail: string } {
  if (e instanceof ApiError) return { status: e.status, detail: e.detail }
  const any = e as {
    status?: number
    statusCode?: number
    code?: number
    data?: { detail?: unknown; message?: unknown; data?: { detail?: unknown } }
    message?: string
  } | null
  const status = Number(any?.status ?? any?.statusCode ?? any?.code ?? 0) || 0
  const raw = any?.data?.detail ?? any?.data?.data?.detail
  let detail: string
  if (typeof raw === 'string' && raw) detail = raw
  else if (raw) detail = JSON.stringify(raw)
  else if (typeof any?.data?.message === 'string' && any.data.message) detail = any.data.message
  else detail = stripPrefix(any?.message ?? '')
  return { status, detail: detail.trim() }
}

/** `API error: 403 缺少权限 x` → `缺少权限 x`。全站只在这一处剥。 */
export function stripPrefix(raw: string): string {
  return raw.replace(/^API error:\s*\d{3}\s*/, '').trim()
}

export function explainError(e: unknown): ExplainedError {
  const { status, detail } = unwrap(e)
  const text = detail
  const lower = text.toLowerCase()
  const offline =
    typeof navigator !== 'undefined' && navigator.onLine === false

  // 拿不到状态码:请求根本没走到引擎,或者走到了但没回答。
  if (!status || offline || NETWORK_HINTS.some((h) => lower.includes(h))) {
    return {
      kind: 'offline',
      status: status || null,
      message: text || '连不上引擎',
      next: '确认这台机器上的引擎在跑,网络通了再重试。',
    }
  }
  if (status === 401) {
    return {
      kind: 'permission',
      status,
      message: text || '这次请求没有登录',
      next: '登录之后再试;一直这样,问一下所有者你的账号还在不在。',
    }
  }
  // 403 有两种:人不够权限,或者这台实例压根没开这个功能。前者找人要权限,
  // 后者去补配置 —— 都说成「没权限」会让人对着一个配置问题去要权限。
  if (CONFIG_HINTS.some((h) => text.includes(h))) {
    return {
      kind: 'config',
      status,
      message: text || '这一项还没配好',
      next: '去「设置」页把缺的那一项补上,再回来重试。',
    }
  }
  if (status === 403) {
    return {
      kind: 'permission',
      status,
      message: text || '你没有做这件事的权限',
      next: '找这个工作区的所有者要这条权限,或者让他替你这一次。',
    }
  }
  if (status === 400 || status === 422) {
    return {
      kind: 'invalid',
      status,
      message: text || '提交的内容没过校验',
      next: '按这句里说的改过再提交。',
    }
  }
  if (status === 409) {
    return {
      kind: 'invalid',
      status,
      message: text || '它现在的状态不允许这个操作',
      next: '刷新一下,按现在的状态再来一次。',
    }
  }
  if (status === 429) {
    return { kind: 'invalid', status, message: text || '做得太快了', next: '过一会儿再试。' }
  }
  if (status === 502 || status === 503 || status === 504) {
    return {
      kind: 'offline',
      status: status || null,
      message: text || '引擎没有回应',
      next: '确认引擎在跑;它起来了再重试。',
    }
  }
  if (status === 404) {
    return {
      kind: 'other',
      status,
      message: text || '那边没有这个东西',
      next: '刷新列表看看它还在不在,可能已经被删了。',
    }
  }
  return {
    kind: 'other',
    status,
    message: text || `请求没有成功(${status})`,
    next: '再试一次;一直这样就把它记成一条 issue。',
  }
}

/**
 * 角色不够时的那句话。控件被禁用、按钮不渲染都用它,别各写一句 ——
 * 五个页面各说一遍的下场是有的说权限名、有的只说「无权限」。
 */
export function explainPermissionGap(permission: string, action = '改这里'): ExplainedError {
  return {
    kind: 'permission',
    status: null,
    message: `你手上没有 ${permission},${action}要这条权限。`,
    next: '找这个工作区的所有者要,或者让他替你这一次。',
  }
}

/**
 * 就地显示用的一句:原因 + 下一步。抽屉、行内、按钮旁边那种没有整块位置的地方用它;
 * 有位置的时候用 ApiRequestError,别在这里自己拼字符串。
 */
export function explainText(e: unknown): string {
  const why = explainError(e)
  return `${why.message} ${why.next}`.trim()
}
