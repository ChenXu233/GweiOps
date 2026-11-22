export const BRIDGE_REQUEST = 'gwei:bridge:fetch' as const
export const BRIDGE_REPLY = 'gwei:bridge:response' as const

const ALLOWED_PREFIXES = ['/api/plugins', '/api/metrics', '/api/health'] as const
const BRIDGE_BASE = 'https://gwei.invalid'

export interface PluginBridgeRequest {
  type: typeof BRIDGE_REQUEST
  id: string | number
  path: unknown
}

function decoded(value: string): string | null {
  try {
    return decodeURIComponent(value)
  } catch {
    return null
  }
}

function unsafeRelativePath(value: string): boolean {
  return (
    !value ||
    value.startsWith('/') ||
    /^[a-zA-Z]:/.test(value) ||
    value.includes('\\') ||
    value.split('/').some(segment => segment === '..')
  )
}

/** 只生成插件 ui 目录内的同源资产 URL；异常清单宁可不渲染，也不拼接路径。 */
export function pluginAssetUrl(plugin: string, entry: string): string {
  const decodedPlugin = decoded(plugin)
  const decodedEntry = decoded(entry)
  if (
    decodedPlugin === null ||
    decodedEntry === null ||
    !plugin ||
    plugin === '.' ||
    plugin === '..' ||
    plugin.includes('/') ||
    plugin.includes('\\') ||
    decodedPlugin.includes('/') ||
    decodedPlugin.includes('\\') ||
    unsafeRelativePath(entry) ||
    unsafeRelativePath(decodedEntry)
  ) {
    return ''
  }

  const encodedEntry = entry.split('/').map(segment => encodeURIComponent(segment)).join('/')
  return `/api/plugins/${encodeURIComponent(plugin)}/ui/${encodedEntry}`
}

function unsafeBridgePath(path: string): boolean {
  return (
    !path.startsWith('/') ||
    path.startsWith('//') ||
    path.includes('\\') ||
    /[\u0000-\u001f\u007f]/.test(path) ||
    path.split('/').some(segment => segment === '.' || segment === '..')
  )
}

/** 白名单按完整路径段匹配，并拒绝绝对 URL、反斜杠与原始/编码穿越段。 */
export function bridgeAllowed(path: unknown): path is string {
  if (typeof path !== 'string' || path.includes('#')) return false
  const rawPath = path.split('?')[0] ?? ''
  const decodedPath = decoded(rawPath)
  if (decodedPath === null || unsafeBridgePath(rawPath) || unsafeBridgePath(decodedPath)) return false

  try {
    const url = new URL(path, BRIDGE_BASE)
    if (url.origin !== BRIDGE_BASE) return false
    return ALLOWED_PREFIXES.some(prefix => url.pathname === prefix || url.pathname.startsWith(`${prefix}/`))
  } catch {
    return false
  }
}

/** 只接收当前沙箱 iframe 发出的 opaque-origin 请求，并校验关联 id 的基本形状。 */
export function readPluginBridgeRequest(
  event: Pick<MessageEvent, 'data' | 'origin' | 'source'>,
  frame: Window | null,
): PluginBridgeRequest | null {
  if (!frame || event.source !== frame || event.origin !== 'null') return null
  if (!event.data || typeof event.data !== 'object') return null

  const data = event.data as Record<string, unknown>
  const validId =
    typeof data.id === 'string' || (typeof data.id === 'number' && Number.isFinite(data.id))
  if (data.type !== BRIDGE_REQUEST || !validId) return null
  return { type: BRIDGE_REQUEST, id: data.id as string | number, path: data.path }
}
