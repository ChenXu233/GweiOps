<script setup lang="ts">
// 事故:一场从告警到收口的过程。与"信号源"不同——那边说从哪收,这里说收完之后
// 到底发生了什么、结论是什么、落在哪个服务上。
import { api } from '@gwei/core/api/typed'
import { useDomainTargets } from '@gwei/core/composables/useDomainTargets'

const status = ref('')
const severity = ref('')
const owner = ref('')
const environment = ref('')
const service = ref('')
const resource = ref('')

const filters = computed(() => ({
  ...(status.value ? { status: status.value } : {}),
  ...(severity.value ? { severity: severity.value } : {}),
  ...(owner.value.trim() ? { owner: owner.value.trim() } : {}),
  ...(environment.value.trim() ? { environment: environment.value.trim() } : {}),
  ...(service.value.trim() ? { service: service.value.trim() } : {}),
  ...(resource.value.trim() ? { resource: resource.value.trim() } : {}),
}))

const activeFilters = computed(
  () => Object.values(filters.value).filter((v) => v !== '' && v !== undefined).length,
)

function clearFilters() {
  status.value = ''
  severity.value = ''
  owner.value = ''
  environment.value = ''
  service.value = ''
  resource.value = ''
}

// 筛选项来自共享的资源清单:服务、服务器都是同一张表里的对象,不是各页各写一遍的字符串。
const { targets: domainTargets } = useDomainTargets()

const targets = computed(() =>
  domainTargets.value
    .filter((row) => row.kind === 'service' || row.kind === 'server')
    .map((row) => String(row.slug || row.key || row.name || ''))
    .filter(Boolean),
)

const { data, pending, error, refresh } = await useAsyncData(
  'gwei-incidents',
  () => api.get('/api/incidents', { query: filters.value }),
  { watch: [() => JSON.stringify(filters.value)] },
)

type IncidentRow = {
  id: string
  status: 'open' | 'closed'
  severity?: string
  owner?: string
  environment?: string
  summary: string
  signal_title: string
  started_at: string
  location?: { kind?: string; ref?: string; name?: string }
  counts?: Record<string, number>
  exhausted?: boolean
}

const items = computed<IncidentRow[]>(() => (data.value?.items ?? []) as IncidentRow[])

const statusMeta: Record<string, { label: string; cls: string }> = {
  open: { label: '还没收口', cls: 'chip-warn' },
  closed: { label: '已收口', cls: 'chip-ok' },
}

const severityMeta: Record<string, { label: string; cls: string }> = {
  critical: { label: '严重', cls: 'chip-bad' },
  warning: { label: '警告', cls: 'chip-warn' },
  info: { label: '提示', cls: '' },
}

function where(row: IncidentRow): string {
  const location = row.location ?? {}
  const ref = String(location.ref ?? location.name ?? '')
  if (!ref) return '没有定位到具体目标'
  return ref
}
</script>

<template>
  <div class="space-y-5">
    <PageHeader
      eyebrow="INCIDENTS"
      title="事故"
      description="告警收进来之后发生了什么:定位到哪、做了什么、结论是什么。"
    >
      <template #meta>
        <span class="eyebrow">
          {{ error || (pending && !data) ? '数量未知' : items.length + ' 场' }}
        </span>
      </template>
      <template #actions>
        <button class="btn-outline btn-sm" :disabled="pending" @click="refresh()">
          <AppIcon name="refresh" :size="13" :class="pending ? 'animate-spin' : ''" />
          刷新
        </button>
      </template>
    </PageHeader>

    <!-- 结构化动作的入口:把这一批交给 AI(查),或手动刷新(看) -->
    <AiHandOff
      :goal="`按当前筛选(状态 ${status || '全部'}、严重度 ${severity || '全部'})排查这批事故:先读定位与证据,再指出最该先处理的一条`"
      :context="{ page: 'incidents', filters: filters, incidents: items.map((row) => ({ id: row.id, severity: row.severity, location: row.location })) }"
      label="交给 AI 排查"
    />

    <!-- 筛选:六个框一口气铺开看不出主次,收进「筛选」里,有几个在用就标几个 -->
    <div class="panel p-4">
      <div class="flex flex-wrap items-end gap-3">
        <label class="block">
          <span class="label">状态</span>
          <select v-model="status" class="field-select h-8 w-[132px] text-[12.5px]">
            <option value="">全部</option>
            <option value="open">还没收口</option>
            <option value="closed">已收口</option>
          </select>
        </label>
        <label class="block">
          <span class="label">严重度</span>
          <select v-model="severity" class="field-select h-8 w-[132px] text-[12.5px]">
            <option value="">全部</option>
            <option value="critical">严重</option>
            <option value="warning">警告</option>
            <option value="info">提示</option>
          </select>
        </label>
        <label class="block">
          <span class="label">负责人</span>
          <input v-model="owner" class="field h-8 w-[150px] text-[12.5px]" placeholder="按负责人筛" />
        </label>
        <label class="block">
          <span class="label">环境</span>
          <input v-model="environment" class="field h-8 w-[130px] text-[12.5px]" placeholder="按环境筛" />
        </label>
        <label class="block">
          <span class="label">服务</span>
          <input v-model="service" list="gwei-targets" class="field h-8 w-[170px] text-[12.5px]" placeholder="从资源里选" />
        </label>
        <label class="block">
          <span class="label">资源</span>
          <input v-model="resource" list="gwei-targets" class="field h-8 w-[170px] text-[12.5px]" placeholder="从资源里选" />
        </label>

        <button v-if="activeFilters" class="btn-ghost btn-sm" @click="clearFilters">
          清空 {{ activeFilters }} 个筛选
        </button>
      </div>
      <datalist id="gwei-targets">
        <option v-for="target in targets" :key="target" :value="target" />
      </datalist>
    </div>

    <ApiRequestError v-if="error" :error="error" title="拉不到事故" :retry="() => refresh()" :retrying="pending" />

    <div v-if="pending && !data" class="panel space-y-px overflow-hidden">
      <div v-for="i in 4" :key="i" class="h-[92px] animate-pulse bg-well/50" />
    </div>

    <div v-else-if="!error && !items.length" class="panel">
      <EmptyState
        icon="siren"
        :title="activeFilters ? '这个范围里没有事故' : '还没有事故'"
        :hint="activeFilters ? '放宽筛选条件,或者清空看全部。' : '外部系统推一条告警进来,这里就会出现第一场。'"
      />
    </div>

    <ul v-else class="space-y-3">
      <li v-for="row in items" :key="row.id" class="panel p-4">
        <div class="flex flex-wrap items-center gap-2">
          <span class="chip" :class="statusMeta[row.status]?.cls">
            {{ statusMeta[row.status]?.label ?? row.status }}
          </span>
          <span v-if="row.severity" class="chip" :class="severityMeta[row.severity]?.cls ?? ''">
            {{ severityMeta[row.severity]?.label ?? row.severity }}
          </span>
          <strong class="min-w-0 flex-1 truncate text-[13.5px] font-medium">
            {{ row.signal_title || row.summary || row.id }}
          </strong>
          <span class="num shrink-0 font-mono text-[11.5px] text-ink-faint">{{ row.started_at }}</span>
        </div>

        <p class="mt-2 text-[12.5px] leading-relaxed text-ink-soft">{{ row.summary || '没有结论摘要' }}</p>

        <div class="mt-2.5 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[11.5px] text-ink-faint">
          <span class="flex items-center gap-1.5">
            <AppIcon name="server" :size="12" />{{ where(row) }}
          </span>
          <span v-if="row.owner" class="flex items-center gap-1.5">
            <AppIcon name="users" :size="12" />{{ row.owner }}
          </span>
          <span v-if="row.environment" class="flex items-center gap-1.5">
            <AppIcon name="layers" :size="12" />{{ row.environment }}
          </span>
          <span v-if="row.exhausted" class="text-amber">没能确定位置,转人工</span>
          <span
            v-for="(value, key) in row.counts ?? {}"
            :key="key"
            class="font-mono"
          >{{ key }} {{ value }}</span>
        </div>

        <div class="mt-3 border-t border-line pt-3">
          <AiHandOff
            :goal="`接着查这一场事故(${row.id}):它定位到 ${where(row)},结论是 ${row.summary || '还没有结论'}`"
            :context="{ page: 'incidents', incident_id: row.id, severity: row.severity, owner: row.owner, environment: row.environment, location: row.location }"
            label="查这一场"
            compact
          />
        </div>
      </li>
    </ul>
  </div>
</template>
