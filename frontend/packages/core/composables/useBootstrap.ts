// 首屏元数据只读一份:身份、工作区、健康、可见功能与推荐动作共享同一个请求。
import { BootstrapApi } from '../api/client'

export type BootstrapData = Awaited<ReturnType<typeof BootstrapApi.get>>

type Flight = { slug: string, promise: Promise<BootstrapData | null> }
let inFlight: Flight | null = null
let newestRequest = 0

export function useBootstrap() {
  const data = useState<BootstrapData | null>('gwei-bootstrap-data', () => null)
  const loading = useState<boolean>('gwei-bootstrap-loading', () => true)
  const error = useState<unknown>('gwei-bootstrap-error', () => null)
  const currentSlug = useState<string>('gwei-workspace-slug', () => '')

  async function load(force = false): Promise<BootstrapData | null> {
    if (import.meta.server) return null
    const slug = currentSlug.value
    if (!force && data.value && (!slug || data.value.workspace.slug === slug)) return data.value
    if (inFlight?.slug === slug) return inFlight.promise

    const request = ++newestRequest
    const run = (async () => {
      loading.value = true
      error.value = null
      try {
        const response = await BootstrapApi.get()
        // 换工作区后旧响应不写回;调用方也会按 workspace.slug 再核对一次。
        if (request === newestRequest) data.value = response
        return response
      } catch (e) {
        if (request === newestRequest) error.value = e
        return null
      } finally {
        if (request === newestRequest) loading.value = false
      }
    })()
    inFlight = { slug, promise: run }
    try {
      return await run
    } finally {
      if (inFlight?.promise === run) inFlight = null
    }
  }

  return { data, loading, error, load }
}
