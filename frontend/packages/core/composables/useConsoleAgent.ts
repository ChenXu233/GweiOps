// packages/core/composables/useConsoleAgent.ts
//
// 悬浮窗助手的状态:会话、消息、待批调用。
//
// 权限与计数都由引擎定,这里只做显示与转发:
// - 可用工具(`available`)由引擎按会话权限 + 白名单算出;
// - 改世界的调用待批时 `pending` 非空;
// - 动作计数与上限由引擎给出,不在前端累计。
import { computed, ref } from 'vue'
import {
  ConsoleAgentApi,
  streamTurn,
  type ConsolePending,
  type ConsoleSession,
} from '../api/consoleAgent'
import { explainError } from '../api/explain'

export type MessageRole = 'user' | 'agent' | 'tool' | 'error'

export interface ChatMessage {
  id: number
  role: MessageRole
  text: string
  /** 工具调用:参数与结果分开存,分开显示 */
  tool?: { name: string; args: string; result?: string }
  at: number
}

let seq = 0
function nextId() {
  seq += 1
  return seq
}

export function useConsoleAgent() {
  const useMock = useRuntimeConfig().public.useMock === true
  const session = ref<ConsoleSession | null>(null)
  const messages = ref<ChatMessage[]>([])
  const pending = ref<ConsolePending | null>(null)
  const busy = ref(false)
  const error = ref('')
  const loading = ref(false)
  /** 批准 / 拒绝正在提交:按钮转圈,第二次点击无效 */
  const deciding = ref(false)
  /** 改工具白名单正在提交 */
  const narrowing = ref(false)
  let running: { abort: () => void } | null = null

  const tools = computed(() => session.value?.available ?? [])
  const mutatingTools = computed(() => tools.value.filter((t) => t.mutating))
  const readonlyTools = computed(() => tools.value.filter((t) => !t.mutating))
  const actionsLeft = computed(() =>
    session.value ? Math.max(0, session.value.max_actions - session.value.actions) : 0,
  )

  async function ensureSession(): Promise<ConsoleSession | null> {
    if (useMock) return null
    if (session.value) return session.value
    loading.value = true
    try {
      session.value = (await ConsoleAgentApi.openSession({})) as unknown as ConsoleSession
      return session.value
    } catch (e) {
      const why = explainError(e)
      error.value = `${why.message} ${why.next}`.trim()
      return null
    } finally {
      loading.value = false
    }
  }

  function say(role: MessageRole, text: string) {
    messages.value.push({ id: nextId(), role, text, at: Date.now() })
  }

  /**
   * 发一句话。返回是否真的发出去了 —— 调用方靠它决定要不要清输入框:
   * 先清后等,打出去的字就会在会话开不出来时凭空消失。
   */
  async function send(text: string): Promise<boolean> {
    const body = text.trim()
    if (!body) return false
    if (busy.value) {
      error.value = '上一句还在跑,等它结束或者点「停」。'
      return false
    }
    const current = await ensureSession()
    if (!current) {
      // ensureSession 已经写下原因;这里补一句说清"字没发出去"
      error.value = `${error.value || '会话没起来'} 这句话还在输入框里。`
      return false
    }

    say('user', body)
    busy.value = true
    error.value = ''
    // 先占一条空消息,增量往里填
    const agent: ChatMessage = { id: nextId(), role: 'agent', text: '', at: Date.now() }
    messages.value.push(agent)
    let toolIndex = 0

    const stream = streamTurn(current.id, body, {
      delta: (delta) => {
        agent.text += delta
      },
      tool: (name, args) => {
        const tool = { name, args }
        messages.value.push({ id: nextId(), role: 'tool', text: '', tool, at: Date.now() })
        toolIndex = messages.value.length - 1
      },
      toolResult: (result) => {
        const row = messages.value[toolIndex]
        if (row?.tool) row.tool = { ...row.tool, result }
      },
      error: (err) => {
        const why = explainError(err)
        const text = `${why.message} ${why.next}`.trim()
        error.value = text
        say('error', text)
      },
      done: () => {
        if (!agent.text.trim()) {
          agent.text = '(无输出)'
        }
        void refresh()
      },
    })
    running = stream
    await stream.finished
    running = null
    busy.value = false
    pending.value = null
    await refresh()
    return true
  }

  function stop() {
    running?.abort()
    running = null
    busy.value = false
  }

  async function refresh() {
    if (!session.value || useMock) return
    try {
      session.value = (await ConsoleAgentApi.getSession(session.value.id)) as unknown as ConsoleSession
    } catch {
      // 会话已失效,下次发送时重建
      session.value = null
      return
    }
    try {
      const out = (await ConsoleAgentApi.pending(session.value.id)) as unknown as {
        pending: ConsolePending | null
      }
      pending.value = out.pending ?? null
    } catch {
      pending.value = null
    }
  }

  /**
   * 批准 / 拒绝这一次调用。失败时卡片留着(不能让人以为它执行了),
   * 原因写在卡片旁边;deciding 挡住连点。
   */
  async function decide(allow: boolean, reason = ''): Promise<boolean> {
    const current = session.value
    const call = pending.value
    if (!current || !call || deciding.value) return false
    deciding.value = true
    error.value = ''
    try {
      await ConsoleAgentApi.decide(current.id, call.id, allow, reason)
      pending.value = null
      return true
    } catch (e) {
      const why = explainError(e)
      error.value = `${why.message} ${why.next}`.trim()
      return false
    } finally {
      deciding.value = false
    }
  }

  /**
   * 收窄会话工具白名单;放宽不会超出当前权限,由引擎拒。
   * 失败时勾选态退回引擎那一份 —— 界面说改了、引擎没改,比不让点更糟。
   */
  async function narrowTools(names: string[]): Promise<boolean> {
    if (!session.value || narrowing.value) return false
    narrowing.value = true
    error.value = ''
    try {
      session.value = (await ConsoleAgentApi.patchSession(session.value.id, {
        tools: names,
      })) as ConsoleSession
      return true
    } catch (e) {
      const why = explainError(e)
      error.value = `${why.message} ${why.next}`.trim()
      // 引擎那一份才是真的:重读一次,勾选态跟着回退
      await refresh()
      return false
    } finally {
      narrowing.value = false
    }
  }

  async function setConfirm(value: boolean): Promise<boolean> {
    if (!session.value) return false
    error.value = ''
    try {
      session.value = (await ConsoleAgentApi.patchSession(session.value.id, {
        confirm: value,
      })) as ConsoleSession
      return true
    } catch (e) {
      const why = explainError(e)
      error.value = `${why.message} ${why.next}`.trim()
      await refresh()
      return false
    }
  }

  function reset() {
    stop()
    session.value = null
    messages.value = []
    pending.value = null
    error.value = ''
  }

  return {
    useMock,
    session,
    messages,
    pending,
    busy,
    deciding,
    narrowing,
    error,
    loading,
    tools,
    mutatingTools,
    readonlyTools,
    actionsLeft,
    ensureSession,
    send,
    stop,
    refresh,
    decide,
    narrowTools,
    setConfirm,
    reset,
  }
}
