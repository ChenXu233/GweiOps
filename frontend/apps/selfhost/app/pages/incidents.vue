<script setup lang="ts">
// 事故:一场从告警到收口的过程。与"信号源"不同——那边说从哪收,这里说收完之后
// 到底发生了什么、结论是什么、落在哪个服务上。
import { api } from '@gwei/core/api/typed'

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

// 筛选项来自共享的资源清单:服务、服务器都是同一张表里的对象,不是各页各写一遍的字符串。
const { data: resources } = await useAsyncData('gwei-incident-targets', () =>
  api.get('/api/resources', { query: {} }),
)

const targets = computed(() => {
  const rows = (resources.value?.data?.items ?? []) as { kind?: string; key?: string; slug?: string; name?: string }[]
  return rows
    .filter((row) => row.kind === 'service' || row.kind === 'server')
    .map((row) => String(row.slug || row.key || row.name || ''))
    .filter(Boolean)
})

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

const items = computed<IncidentRow[]>(() => (data.value?.data?.items ?? []) as IncidentRow[])

const statusMeta: Record<string, { label: string; cls: string }> = {
  open: { label: '还没收口', cls: 'chip-warn' },
  closed: { label: '已收口', cls: 'chip-ok' },
}

function where(row: IncidentRow): string {
  const location = row.location ?? {}
  const ref = String(location.ref ?? location.name ?? '')
  if (!ref) return '没有定位到具体目标'
  return ref
}
</script>

<template>
  <section class="page">
    <header class="page-head">
      <div>
        <h1>事故</h1>
        <p class="muted">告警收进来之后发生了什么:定位到哪、做了什么、结论是什么。</p>
      </div>
      <div class="head-actions">
        <!-- 结构化动作的两个入口:手动刷新(看),或把这一批交给 AI(查)。 -->
        <AiHandOff
          :goal="`按当前筛选(状态 ${status || '全部'}、严重度 ${severity || '全部'})排查这批事故:先读定位与证据,再指出最该先处理的一条`"
          :context="{ page: 'incidents', filters: filters, incidents: items.map((row) => ({ id: row.id, severity: row.severity, location: row.location })) }"
          label="交给 AI 排查"
        />
        <button class="btn" :disabled="pending" @click="refresh()">刷新</button>
      </div>
    </header>

    <div class="filters">
      <label>
        状态
        <select v-model="status">
          <option value="">全部</option>
          <option value="open">还没收口</option>
          <option value="closed">已收口</option>
        </select>
      </label>
      <label>
        严重度
        <select v-model="severity">
          <option value="">全部</option>
          <option value="critical">严重</option>
          <option value="warning">警告</option>
          <option value="info">提示</option>
        </select>
      </label>
      <label>
        负责人
        <input v-model="owner" placeholder="按负责人筛" />
      </label>
      <label>
        环境
        <input v-model="environment" placeholder="按环境筛" />
      </label>
      <label>
        服务
        <input v-model="service" list="gwei-targets" placeholder="从资源里选,或手打" />
      </label>
      <label>
        资源
        <input v-model="resource" list="gwei-targets" placeholder="从资源里选,或手打" />
      </label>
      <datalist id="gwei-targets">
        <option v-for="target in targets" :key="target" :value="target" />
      </datalist>
    </div>

    <p v-if="error" class="error">读取失败:{{ error.message }}</p>
    <p v-else-if="pending" class="muted">读取中…</p>
    <p v-else-if="!items.length" class="muted">这个范围里还没有事故。</p>

    <ul v-else class="rows">
      <li v-for="row in items" :key="row.id" class="row">
        <div class="row-head">
          <span class="chip" :class="statusMeta[row.status]?.cls">{{ statusMeta[row.status]?.label ?? row.status }}</span>
          <span v-if="row.severity" class="chip chip-warn">{{ row.severity }}</span>
          <strong>{{ row.signal_title || row.summary || row.id }}</strong>
          <span class="muted mono">{{ row.started_at }}</span>
        </div>
        <p class="summary">{{ row.summary || '没有结论摘要' }}</p>
        <p class="muted">
          定位:{{ where(row) }}
          <span v-if="row.owner"> · 负责人 {{ row.owner }}</span>
          <span v-if="row.environment"> · 环境 {{ row.environment }}</span>
          <span v-if="row.exhausted"> · 没能确定位置,转人工</span>
        </p>
        <div class="row-actions">
          <AiHandOff
            :goal="`接着查这一场事故(${row.id}):它定位到 ${where(row)},结论是 ${row.summary || '还没有结论'}`"
            :context="{ page: 'incidents', incident_id: row.id, severity: row.severity, owner: row.owner, environment: row.environment, location: row.location }"
            label="查这一场"
          />
        </div>
        <p v-if="row.counts && Object.keys(row.counts).length" class="muted">
          变更:<span v-for="(value, key) in row.counts" :key="key" class="count">{{ key }} {{ value }}</span>
        </p>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.page { display: flex; flex-direction: column; gap: 16px; }
.page-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.head-actions { display: flex; align-items: center; gap: 8px; }
.row-actions { margin-top: 6px; }
.page-head h1 { margin: 0 0 4px; font-size: 20px; }
.filters { display: flex; flex-wrap: wrap; gap: 12px; }
.filters label { display: flex; flex-direction: column; gap: 4px; font-size: 13px; }
.filters select, .filters input { min-width: 160px; }
.rows { display: flex; flex-direction: column; gap: 10px; margin: 0; padding: 0; list-style: none; }
.row { border: 1px solid var(--line, #2a2a2a); border-radius: 10px; padding: 12px; }
.row-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.summary { margin: 6px 0; }
.muted { color: var(--muted, #9a9a9a); font-size: 13px; margin: 2px 0; }
.mono { font-family: var(--mono, monospace); }
.count { margin-right: 8px; }
.error { color: var(--bad, #e5534b); }
</style>
