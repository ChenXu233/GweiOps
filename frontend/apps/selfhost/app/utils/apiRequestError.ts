export interface ApiRequestErrorDescription {
  status: number | null
  forbidden: boolean
  message: string
}

type ErrorWithResponse = {
  status?: unknown
  statusCode?: unknown
  message?: unknown
  response?: { status?: unknown }
  data?: { detail?: unknown, message?: unknown }
}

function textOf(value: unknown): string {
  if (typeof value === 'string') return value.trim()
  if (value === null || value === undefined) return ''
  try {
    return JSON.stringify(value)
  } catch {
    return String(value)
  }
}

/** 同时识别 typed API 的 Error 文本与 $fetch 的原始错误，不修改共享错误类型。 */
export function describeApiRequestError(
  error: unknown,
  fallback = '请求失败，请稍后重试。',
): ApiRequestErrorDescription {
  const source = (typeof error === 'object' && error !== null ? error : {}) as ErrorWithResponse
  const data = source.data
  const rawMessage = textOf(data?.detail) || textOf(data?.message) || textOf(source.message) || textOf(error)
  const explicitStatus = Number(source.status ?? source.statusCode ?? source.response?.status)
  let status = Number.isFinite(explicitStatus) && explicitStatus > 0 ? explicitStatus : null

  if (status === null) {
    const match = rawMessage.match(/API error:\s*(\d{3})/)
      ?? rawMessage.match(/:\s*(\d{3})(?:\s|$)/)
      ?? rawMessage.match(/status(?: code)?\s*(\d{3})/i)
    if (match) status = Number(match[1])
  }

  // typed.ts 把状态码与后端 detail 放在同一条 Error.message 中，展示时去掉前缀。
  const message = rawMessage.replace(/^API error:\s*\d{3}\s*/, '').trim()
  return { status, forbidden: status === 403, message: message || fallback }
}
