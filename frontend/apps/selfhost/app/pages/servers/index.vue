<script setup lang="ts">
// 服务器:只读清单摊开来看。
//
// 这一页只有一个动作 —— 再采一次。它不是"操作服务器",是把平台手里的清单
// 重新读一遍;真正在那台机器上跑命令要走 servers.terminal,那是另一条通道,
// 不在这一页出现(否则"能看见"就等于"能进得去")。
import { collectedAtOf, healthOf, useServers } from '@gwei/core/composables/useServers'
import { explainPermissionGap } from '@gwei/core/api/explain'
import { useWorkspaces } from '@gwei/core/composables/useWorkspaces'
import type { ServerView } from '@gwei/core/types/servers'

const { servers, counts, loading, error, collecting, collectNote, collectError, collect, refresh } =
  useServers()
const { hrefFor: scopedTo } = useWorkspaces()
const { can } = useAuth()

// 采集要 changes.approve(它写平台里的清单)。禁用要说清缺哪一条,不是灰掉就走。
const canCollect = computed(() => can('changes.approve'))
const collectGap = explainPermissionGap('changes.approve', '重新采集清单')

const healthMeta = {
  ok: { label: '清单有效', chip: 'chip-ok', hint: '这是最近一次采集的事实' },
  stale: { label: '清单已过期', chip: 'chip-warn', hint: '断连或未再出现,不知道现在怎样' },
  unknown: { label: '不知道', chip: '', hint: '这条清单里没有健康结论' },
} as const

const stats = computed(() => [
  { label: '服务器', value: counts.value.total, hint: '按 SSH 主机公钥认身份,不是按 IP。' },
  { label: '过期', value: counts.value.stale, hint: '过期清单不能当写入目标。' },
  { label: '运行资源', value: counts.value.runtime, hint: '进程、服务、容器、端口。' },
])

function lastSeen(view: ServerView): string {
  const at = collectedAtOf(view.server)
  if (!at) return '没有采集时间'
  return at.replace('T', ' ').replace(/(\+08:00|Z)$/, '')
}

function healthText(view: ServerView): string {
  const health = healthOf(view.server)
  if (health === 'stale') {
    const reason = String(view.server.attributes.stale_reason ?? '')
    return reason ? `已过期:${reason}` : '已过期'
  }
  return healthMeta[health].hint
}

function addressOf(view: ServerView): string {
  const addresses = view.server.attributes.addresses
  return Array.isArray(addresses) && addresses.length ? String(addresses[0]) : view.server.slug
}

function levelOf(view: ServerView): string {
  return String(view.server.attributes.automation_level ?? 'L0')
}
</script>

<template>
  <div class="space-y-5">
    <PageHeader
      eyebrow="SERVERS"
      title="服务器"
      description="只读清单:每台机器上的进程、服务、容器与端口。身份是 SSH 主机公钥,不是 IP。"
    >
      <template #actions>
        <button class="btn-outline btn-sm" :disabled="loading" @click="refresh">
          <AppIcon name="refresh" :size="13" :class="loading ? 'animate-spin' : ''" />
          刷新
        </button>
        <button
          class="btn-outline btn-sm"
          :disabled="collecting || !canCollect"
          :title="canCollect ? '按当前配置的 SSH 目标再采集一次' : collectGap.message"
          @click="collect"
        >
          <AppIcon name="activity" :size="13" :class="collecting ? 'animate-spin' : ''" />
          {{ collecting ? '采集中…' : '重新采集' }}
        </button>
      </template>
    </PageHeader>

    <p v-if="!canCollect" class="text-[12px] leading-relaxed text-ink-faint">
      {{ collectGap.message }}{{ collectGap.next }}
    </p>

    <StatBand :columns="3" :stats="stats" />

    <p v-if="collectError" class="text-[12px] text-coral">{{ collectError }}</p>
    <p v-if="collectNote" class="text-[12px] text-ink-soft">{{ collectNote }}</p>

    <!-- 读失败不能退化成「没有服务器」:两件事长得一样,人就会去别处找 -->
    <ApiRequestError
      v-if="error"
      :error="error"
      title="拉不到资源清单"
      :retry="() => refresh()"
      :retrying="loading"
    />

    <div v-else-if="loading && !servers.length" class="grid gap-4 sm:grid-cols-2">
      <div v-for="i in 4" :key="i" class="h-[132px] skeleton" />
    </div>

    <EmptyState
      v-else-if="!servers.length"
      icon="server"
      title="还没有服务器的清单"
      hint="装好 inventory-discovery 插件、配好 SSH 目标之后点「重新采集」。清单只读接入,不等于能在上面执行命令。"
    />

    <div v-else class="grid gap-4 sm:grid-cols-2">
      <NuxtLink
        v-for="view in servers"
        :key="view.server.id"
        :to="scopedTo(`/servers/${encodeURIComponent(view.server.id)}`)"
        class="panel panel-lift flex flex-col gap-3 p-5"
      >
        <div class="flex items-start justify-between gap-3">
          <div class="min-w-0">
            <p class="truncate text-[13.5px] font-semibold">{{ view.server.name }}</p>
            <p class="mt-0.5 truncate font-mono text-[11.5px] text-ink-faint">
              {{ addressOf(view) }}
            </p>
          </div>
          <span class="chip" :class="healthMeta[healthOf(view.server)].chip">
            {{ healthMeta[healthOf(view.server)].label }}
          </span>
        </div>

        <p class="text-[12px] leading-relaxed text-ink-soft">{{ healthText(view) }}</p>

        <dl class="grid grid-cols-4 gap-2 border-t border-line/60 pt-3 text-center">
          <div>
            <dt class="eyebrow">进程</dt>
            <dd class="num mt-1 text-[13px]">{{ view.processes.length }}</dd>
          </div>
          <div>
            <dt class="eyebrow">服务</dt>
            <dd class="num mt-1 text-[13px]">{{ view.services.length }}</dd>
          </div>
          <div>
            <dt class="eyebrow">容器</dt>
            <dd class="num mt-1 text-[13px]">{{ view.containers.length }}</dd>
          </div>
          <div>
            <dt class="eyebrow">端口</dt>
            <dd class="num mt-1 text-[13px]">{{ view.ports.length }}</dd>
          </div>
        </dl>

        <p class="text-[11.5px] text-ink-faint">
          自动化等级 {{ levelOf(view) }} · 采集于 {{ lastSeen(view) }}
        </p>
      </NuxtLink>
    </div>
  </div>
</template>
