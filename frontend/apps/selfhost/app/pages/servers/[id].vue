<script setup lang="ts">
// 一台服务器:它是什么、上面跑着什么、动过它什么、以及"能不能进得去"。
//
// 四块对齐 9.18 的判据:列表与详情展示运行资源、连接、健康和变更;远程终端
// 不随只读开放。所以最后一块不是终端界面,而是"你现在这条身份走到哪一步":
// 没有 servers.terminal 就说缺它;有权限但部署里没人声明 server.terminal
// 就说这个部署没有这条通道。两种情况都不画一个点了没反应的框。
import { AgentApi, ChangesApi } from '@gwei/core/api/client'
import { explainError, explainPermissionGap, explainText } from '@gwei/core/api/explain'
import { collectedAtOf, healthOf, useServers } from '@gwei/core/composables/useServers'
import { useWorkspaces } from '@gwei/core/composables/useWorkspaces'
import type { ChangeRow } from '@gwei/core/types/changes'
import type { ResourceNode, ServerView } from '@gwei/core/types/servers'
import { useRouteParam } from '~/composables/useRouteParam'

const id = useRouteParam('id')
const { servers, loading, error, refresh } = useServers()
const { hrefFor: scopedTo } = useWorkspaces()
const { can } = useAuth()

const view = computed<ServerView | null>(
  () => servers.value.find((item) => item.server.id === id.value) ?? null,
)

/**
 * 这一台对应的下游目标 —— 也就是账本里的 `binding`。
 *
 * 只认清单里真写下来的那一栏(`attributes.binding`)。采集器记的 `target` 是
 * SSH 目标(`user@host:port`),它与账本的 binding 不是同一个名字空间;拿它去
 * 查账本只会查出一个空列表,再把空说成"没动过"——那是在编。
 */
const binding = computed(() => String(view.value?.server.attributes.binding ?? ''))

const changes = ref<ChangeRow[]>([])
const changesLoading = ref(false)
const changesError = ref('')

const canTerminal = computed(() => can('servers.terminal'))
const terminalGap = explainPermissionGap('servers.terminal', '在这台机器上开终端或跑命令')

/** 部署里到底有没有终端通道 —— 由出口清单回答,不由前端猜。 */
const terminalExits = ref<string[]>([])
const terminalExitsKnown = ref(false)
const terminalExitsError = ref('')

const healthMeta = {
  ok: { label: '清单有效', chip: 'chip-ok' },
  stale: { label: '清单已过期', chip: 'chip-warn' },
  unknown: { label: '不知道', chip: '' },
} as const

const health = computed(() => (view.value ? healthOf(view.value.server) : 'unknown'))

function attribute(name: string, fallback = '—'): string {
  const value = view.value?.server.attributes[name]
  if (value === undefined || value === null || value === '') return fallback
  if (Array.isArray(value)) return value.length ? value.join(', ') : fallback
  return String(value)
}

function levelOf(): string {
  return attribute('automation_level', 'L0')
}

function collectedAt(): string {
  if (!view.value) return '—'
  const at = collectedAtOf(view.value.server)
  return at ? at.replace('T', ' ').replace(/(\+08:00|Z)$/, '') : '没有采集时间'
}

function runtimeSummary(node: ResourceNode): string {
  const attributes = node.attributes as Record<string, unknown>
  if (node.kind === 'container') return String(attributes.image ?? '—')
  if (node.kind === 'port') return String(attributes.program ?? '—')
  if (node.kind === 'service') return String(attributes.version ?? '—')
  const pid = attributes.pid
  const args = attributes.args
  return [pid !== undefined ? `pid ${pid}` : '', typeof args === 'string' ? args : '']
    .filter(Boolean)
    .join(' · ') || '—'
}

async function loadChanges() {
  if (!binding.value) return
  changesLoading.value = true
  changesError.value = ''
  try {
    const list = await ChangesApi.list({ binding: binding.value, limit: 20 })
    changes.value = list.items ?? []
  } catch (e) {
    changesError.value = explainText(e)
  } finally {
    changesLoading.value = false
  }
}

async function loadTerminalExits() {
  if (!canTerminal.value) return
  try {
    const result = await AgentApi.exits()
    terminalExits.value = (result.tools ?? [])
      .map((spec) => String(spec.function?.name ?? ''))
      .filter((name) => name.includes('terminal') || name.endsWith('.exec'))
    terminalExitsKnown.value = true
  } catch (e) {
    terminalExitsError.value = explainText(e)
  }
}

watch(
  () => [view.value?.server.id, canTerminal.value],
  async () => {
    if (!view.value) return
    await Promise.all([loadChanges(), loadTerminalExits()])
  },
  { immediate: true },
)

const runtimeBlocks = computed(() => {
  if (!view.value) return []
  return [
    { key: 'service', title: '服务', rows: view.value.services, hint: '按进程名归堆的常驻程序与版本' },
    { key: 'container', title: '容器', rows: view.value.containers, hint: 'docker ps 读到的镜像与状态' },
    { key: 'port', title: '端口', rows: view.value.ports, hint: '监听着谁、被谁占' },
    { key: 'process', title: '进程', rows: view.value.processes, hint: '采集那一刻在跑的进程' },
  ]
})

const errorText = computed(() => (error.value ? explainError(error.value).message : ''))
</script>

<template>
  <div class="space-y-5">
    <PageHeader
      eyebrow="SERVER"
      :title="view?.server.name || '服务器'"
      :description="
        view
          ? `${attribute('os')} · ${attribute('addresses')}`
          : loading
            ? '正在读这台机器的清单…'
            : '这个工作区里没有这条资源。'
      "
    >
      <template #actions>
        <NuxtLink :to="scopedTo('/servers')" class="btn-ghost btn-sm">返回服务器</NuxtLink>
      </template>
    </PageHeader>

    <template v-if="view">
      <!-- 过期先说,别让人对着上次的事实做决定 -->
      <div
        v-if="health === 'stale'"
        class="panel border-amber/30 bg-amber/5 p-4 text-[12.5px] text-amber"
      >
        <p class="font-medium">这台机器的清单已经过期。</p>
        <p class="mt-1 leading-relaxed">
          {{ attribute('stale_reason', '断连或未再出现') }}。下面显示的是
          {{ collectedAt() }} 的事实,不是现在。过期清单不参与写:要动它得先重新采集。
        </p>
      </div>

      <!-- 这台机器的「交给 AI」:交出去的是它的身份、健康与自动化等级。
           过期清单照实交出去 —— 让计划者知道这是"上次的事实"比替它隐瞒有用。 -->
      <AiHandOff
        :goal="`看这台服务器(${view.server.name})的运行资源与健康,指出值得处理的问题`"
        :context="{
          page: 'server',
          slug: view.server.slug,
          health,
          automation_level: levelOf(),
          collected_at: collectedAt(),
        }"
      />

      <section class="panel overflow-hidden">
        <div class="flex items-center gap-2 border-b border-line px-5 py-3.5">
          <AppIcon name="server" :size="14" class="text-ink-faint" />
          <h2 class="text-[13px] font-semibold">身份与健康</h2>
          <span class="chip ml-auto" :class="healthMeta[health].chip">
            {{ healthMeta[health].label }}
          </span>
        </div>
        <dl class="grid gap-x-6 gap-y-3 px-5 py-4 sm:grid-cols-2 lg:grid-cols-3">
          <div>
            <dt class="eyebrow">主机名</dt>
            <dd class="mt-1 font-mono text-[12px]">{{ attribute('hostname') }}</dd>
          </div>
          <div>
            <dt class="eyebrow">地址</dt>
            <dd class="mt-1 break-all font-mono text-[12px]">{{ attribute('addresses') }}</dd>
          </div>
          <div>
            <dt class="eyebrow">系统</dt>
            <dd class="mt-1 text-[12px]">{{ attribute('os') }}</dd>
          </div>
          <div>
            <dt class="eyebrow">采集时间</dt>
            <dd class="mt-1 font-mono text-[12px]">{{ collectedAt() }}</dd>
          </div>
          <div>
            <dt class="eyebrow">自动化等级</dt>
            <dd class="mt-1 font-mono text-[12px]">{{ attribute('automation_level', 'L0') }}</dd>
          </div>
          <div>
            <dt class="eyebrow">采集目标</dt>
            <dd class="mt-1 break-all font-mono text-[12px]">{{ attribute('target') }}</dd>
          </div>
          <div>
            <dt class="eyebrow">下游目标(binding)</dt>
            <dd class="mt-1 break-all font-mono text-[12px]">{{ binding || '清单没记' }}</dd>
          </div>
          <div class="sm:col-span-2 lg:col-span-3">
            <dt class="eyebrow">主机公钥指纹</dt>
            <dd class="mt-1 break-all font-mono text-[11.5px] text-ink-soft">
              {{ attribute('fingerprint') }}
            </dd>
          </div>
        </dl>
        <p class="border-t border-line/60 px-5 py-3 text-[11.5px] leading-relaxed text-ink-faint">
          身份是 SSH 主机公钥的哈希,不是 IP:同一台机器换地址还是同一台,换机器换了钥匙就是新的一台。
        </p>
      </section>

      <section
        v-for="block in runtimeBlocks"
        :key="block.key"
        class="panel overflow-hidden"
      >
        <div class="flex items-baseline gap-2 border-b border-line px-5 py-3.5">
          <h2 class="text-[13px] font-semibold">{{ block.title }}</h2>
          <span class="font-mono text-[11.5px] text-ink-faint">{{ block.rows.length }}</span>
          <span class="ml-auto text-[11.5px] text-ink-faint">{{ block.hint }}</span>
        </div>
        <p v-if="!block.rows.length" class="px-5 py-4 text-[12px] text-ink-faint">
          这次采集没有读到{{ block.title }}。断连的机器和被读干净的机器在这里长得不一样 ——
          上面那条健康说明是哪一种。
        </p>
        <ul v-else class="divide-y divide-line/60">
          <li
            v-for="row in block.rows"
            :key="row.id"
            class="flex flex-wrap items-baseline gap-x-3 gap-y-1 px-5 py-2.5"
          >
            <span class="font-mono text-[12px]">{{ row.name }}</span>
            <span class="text-[11.5px] text-ink-soft">{{ runtimeSummary(row) }}</span>
          </li>
        </ul>
      </section>

      <section class="panel overflow-hidden">
        <div class="flex items-baseline gap-2 border-b border-line px-5 py-3.5">
          <h2 class="text-[13px] font-semibold">变更</h2>
          <span class="font-mono text-[11.5px] text-ink-faint">{{ changes.length }}</span>
          <NuxtLink
            :to="scopedTo(binding ? `/changes?binding=${encodeURIComponent(binding)}` : '/changes')"
            class="ml-auto text-[11.5px] text-ink-soft hover:underline"
          >
            {{ binding ? '在账本里看全部' : '去账本里找' }}
          </NuxtLink>
        </div>
        <p v-if="changesError" class="px-5 py-4 text-[12px] text-coral">{{ changesError }}</p>
        <p v-else-if="changesLoading" class="px-5 py-4 text-[12px] text-ink-faint">正在读账本…</p>
        <p v-else-if="!binding" class="px-5 py-4 text-[12px] text-ink-faint">
          这条清单里没有记下它对应的下游目标(binding),所以对不上账本里的任何一行。
          这不是「没动过」,是「说不清是哪一台」—— 账本按下游目标记账,不按主机名。
        </p>
        <p v-else-if="!changes.length" class="px-5 py-4 text-[12px] text-ink-faint">
          这个目标上还没有变更记录。
        </p>
        <ul v-else class="divide-y divide-line/60">
          <li v-for="row in changes" :key="row.id" class="flex flex-wrap items-baseline gap-x-3 gap-y-1 px-5 py-2.5">
            <span class="font-mono text-[11.5px]">{{ row.effect?.capability || row.effect?.task }}</span>
            <span class="text-[11.5px] text-ink-soft">{{ row.reason || row.intent?.summary }}</span>
            <span class="chip ml-auto">{{ row.verdict }}</span>
          </li>
        </ul>
      </section>

      <section class="panel overflow-hidden">
        <div class="flex items-center gap-2 border-b border-line px-5 py-3.5">
          <AppIcon name="key-round" :size="14" class="text-ink-faint" />
          <h2 class="text-[13px] font-semibold">连接与终端</h2>
        </div>
        <div class="space-y-2 px-5 py-4 text-[12.5px] leading-relaxed">
          <p class="text-ink-soft">
            只读接入与"在上面跑命令"是两件事。这条清单是只读采集来的;终端需要单独的
            <span class="font-mono text-[11.5px]">servers.terminal</span> 权限,不随任何只读权限带出来。
          </p>
          <p v-if="!canTerminal" class="text-ink-faint">
            {{ terminalGap.message }}{{ terminalGap.next }}
          </p>
          <p v-else-if="terminalExitsError" class="text-coral">
            读不到出口清单:{{ terminalExitsError }}
          </p>
          <p v-else-if="terminalExitsKnown && !terminalExits.length" class="text-ink-faint">
            你有这条权限,但这个部署里没有插件声明终端能力(出口清单里没有 server.terminal)。
            装一个提供它的插件之后,这里才有入口。
          </p>
          <ul v-else-if="terminalExits.length" class="space-y-1">
            <li v-for="name in terminalExits" :key="name" class="font-mono text-[11.5px] text-ink-soft">
              {{ name }}
            </li>
            <li class="text-[11.5px] text-ink-faint">
              走出口调用:每次执行落成一个变更单元,和账本里别的变更同一条路。
            </li>
          </ul>
        </div>
      </section>
    </template>

    <!-- 读失败不能被说成「没有这台机器」 -->
    <ApiRequestError
      v-else-if="error"
      :error="error"
      title="拉不到这台机器的清单"
      :retry="() => refresh()"
      :retrying="loading"
    />

    <div v-else-if="!loading" class="panel p-6">
      <p class="text-[13px] font-medium">没有这条资源</p>
      <p class="mt-1 text-[12px] text-ink-soft">
        {{ errorText || '它可能属于另一个工作区,或者已经被重新采集换掉了身份。' }}
      </p>
    </div>
  </div>
</template>
