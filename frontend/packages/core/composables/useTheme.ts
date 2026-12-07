// 主题:light(晨,现代亮色)/ classic(纸,经典亮色)/ dark / system。
// 首帧由 nuxt.config 的内联脚本决定,这里只做后续切换。
//
// 'system' 跟随操作系统的明暗:系统是亮就落到「晨」,系统是暗就落到「暗」。
// 想固定在纸面风格的人显式选 classic —— 它不会跟着系统走。
export type ThemeMode = 'light' | 'classic' | 'dark' | 'system'

const STORAGE_KEY = 'gwei-theme'

const MODES: ThemeMode[] = ['light', 'classic', 'dark', 'system']

export function isThemeMode(raw: unknown): raw is ThemeMode {
  return typeof raw === 'string' && (MODES as string[]).includes(raw)
}

export function useTheme() {
  const mode = useState<ThemeMode>('gwei-theme-mode', () => 'system')
  const dark = useState<boolean>('gwei-theme-dark', () => false)

  function apply(next: ThemeMode) {
    if (!import.meta.client) return
    const prefers = window.matchMedia('(prefers-color-scheme: dark)').matches
    const isDark = next === 'dark' || (next === 'system' && prefers)
    const el = document.documentElement
    el.classList.toggle('dark', isDark)
    // 经典纸面是「另一种亮色」,不是第三种明暗:只在亮色下生效。
    el.classList.toggle('theme-classic', !isDark && next === 'classic')
    el.style.colorScheme = isDark ? 'dark' : 'light'
    dark.value = isDark
  }

  function set(next: ThemeMode) {
    mode.value = next
    if (!import.meta.client) return
    try {
      localStorage.setItem(STORAGE_KEY, next)
    } catch {
      // 隐私模式下 localStorage 可能不可写,主题退化为会话内
    }
    apply(next)
  }

  function init() {
    if (!import.meta.client) return
    let stored: ThemeMode = 'system'
    try {
      const raw = localStorage.getItem(STORAGE_KEY)
      if (isThemeMode(raw)) stored = raw
    } catch {
      // 读不到就用系统偏好
    }
    mode.value = stored
    apply(stored)

    const mq = window.matchMedia('(prefers-color-scheme: dark)')
    const onChange = () => {
      if (mode.value === 'system') apply('system')
    }
    mq.addEventListener('change', onChange)
    onUnmounted(() => mq.removeEventListener('change', onChange))
  }

  return { mode, dark, set, init }
}
