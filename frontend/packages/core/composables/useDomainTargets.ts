// packages/core/composables/useDomainTargets.ts
//
// 领域对象的唯一一份清单:服务、服务器、仓库、项目都在 /api/resources 里。
//
// 各页曾经各写一遍"这个目标叫什么",于是同一个服务在事故页叫 `gwei-acceptance`、
// 在账本里叫 `local`、在服务器页叫它的显示名。这个 composable 只做一件事:
// 把引用(ref)翻回对象,让所有视图指向同一个东西。
import { ResourcesApi } from '../api/client'

export type DomainTarget = {
  kind?: string
  key?: string
  slug?: string
  name?: string
}

export function useDomainTargets() {
  const { data } = useAsyncData('gwei-domain-targets', () => ResourcesApi.list(), {
    default: () => null,
  })

  const targets = computed<DomainTarget[]>(() => {
    const payload = data.value as { data?: { items?: DomainTarget[] } } | null
    return payload?.data?.items ?? []
  })

  /** ref → 对象。一个对象可能用 slug/key/name 三种写法被引用,三种都收。 */
  const byRef = computed(() => {
    const map = new Map<string, DomainTarget>()
    for (const row of targets.value) {
      for (const value of [row.slug, row.key, row.name]) {
        const ref = String(value ?? '').trim()
        if (ref) map.set(ref, row)
      }
    }
    return map
  })

  /** 引用翻成人能读的名字;翻不到就原样返回 —— 不假装它是个已登记的对象。 */
  function labelFor(ref: string): string {
    const value = String(ref ?? '').trim()
    if (!value) return ''
    const row = byRef.value.get(value)
    return row ? String(row.name || row.key || value) : value
  }

  function kindOf(ref: string): string {
    return String(byRef.value.get(String(ref ?? '').trim())?.kind ?? '')
  }

  return { targets, byRef, labelFor, kindOf }
}
