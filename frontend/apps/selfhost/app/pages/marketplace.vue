<script setup lang="ts">
import { useRepoList } from '@gwei/core/composables/useRepoList'
import { useWorkspaces } from '@gwei/core/composables/useWorkspaces'
import { explainPermissionGap } from '@gwei/core/api/explain'
import { useBundles } from '@gwei/core/composables/useBundles'

const { plugins, loading, pluginError, actionError, toggling, setEnabled, rescan, refresh: refreshPlugins } =
  useRepoList()
const {
  bundles, error: bundleError, actionError: bundleActionError, installing, install,
} = useBundles()
// 插件页面也在工作区之内:链接带上那一段,刷新与转发才落回同一道账。
const { hrefFor: scopedTo } = useWorkspaces()

const { can } = useAuth()
const canManage = computed(() => can('plugins.write'))
// 开关按钮与其禁用理由:缺哪一条权限,写成一句挂得上 title、也摆在页面上
const gap = explainPermissionGap('plugins.write', '启停插件')

const LIFECYCLE_LABELS: Record<string, string> = {
  not_installed: '待安装',
  needs_configuration: '待配置',
  needs_grant: '待授权',
  needs_binding: '待绑定',
  degraded: '已降级',
  error: '运行异常',
  available: '可用',
}
function lifecycleLabel(status?: string): string {
  return LIFECYCLE_LABELS[status || ''] || '状态未知'
}
function lifecycleClass(status?: string): string {
  if (status === 'available') return 'chip-ok'
  if (status === 'error' || status === 'degraded') return 'chip-warn'
  return ''
}

function forgot(reason: string): string {
  return reason || '未启用'
}
const bundledReleases = computed(() => new Set(bundles.value.flatMap(plan => plan.releases)))
const visiblePlugins = computed(() => plugins.value.filter(plugin => !plugin.release || !bundledReleases.value.has(plugin.release)))
const availableVisibleCount = computed(() => visiblePlugins.value.filter(plugin => plugin.enabled).length)
const canInstall = computed(() => can('plugins.deployment.write'))
const BUNDLE_LABELS: Record<string, string> = {
  planned: '待安装', not_installed: '待安装', inactive: '待激活',
  available: '可用', degraded: '已降级', error: '异常',
}
function permissionSummary(node: { permissions?: Record<string, string[]> }): string {
  return Object.entries(node.permissions ?? {})
    .flatMap(([group, values]) => values.map(value => `${group}:${value}`))
    .join('、')
}
async function installBundle(release: string) {
  if (await install(release)) await refreshPlugins()
}
</script>

<template>
  <div class="space-y-5">
    <PageHeader
      eyebrow="PLUGINS"
      title="插件"
      description="引擎只负责编排，监控、金丝雀、通知都由插件提供。"
    >
      <template #meta>
        <span class="eyebrow">{{ pluginError || (loading && !plugins.length) ? '数量未知' : availableVisibleCount + ' / ' + visiblePlugins.length + ' 可用' }}</span>
      </template>
      <template #actions>
        <button
          class="btn-outline btn-sm"
          :disabled="!canManage || toggling === '*'"
          :title="canManage ? '重新扫描插件目录' : gap.message"
          @click="rescan"
        >
          <AppIcon name="refresh" :size="13" :class="toggling === '*' ? 'animate-spin' : ''" />
          {{ toggling === '*' ? '扫描中…' : '重扫描' }}
        </button>
      </template>
    </PageHeader>

    <!-- 「发现 ≠ 启用」是这一页唯一需要先讲清的事,但它不该占一整块面板:
         收进页头说明里的一句话,真要细看再展开。 -->
    <details class="group rounded-card border border-line bg-well/40 px-4 py-2.5">
      <summary class="flex cursor-pointer list-none items-center gap-2 text-[12px] text-ink-soft">
        <AppIcon name="shield-check" :size="14" class="text-ink-faint" />
        <span>发现不等于启用:平台提供一层,租户再选一层,两层都成立才会真的动手。</span>
        <AppIcon name="chevron-down" :size="13" class="ml-auto text-ink-faint transition-transform group-open:rotate-180" />
      </summary>
      <p class="mt-2 border-t border-line pt-2 text-[12px] leading-relaxed text-ink-soft">
        上面那层是部署:这个平台提不提供它(改环境变量或清单)。下面那层是这个租户选没选它——
        租户只能在自己的集合里选,开不了平台关掉的插件。
      </p>
    </details>

    <ApiRequestError
      v-if="pluginError"
      :error="pluginError"
      title="拉不到插件清单"
      :retry="() => refreshPlugins()"
      :retrying="loading"
    />

    <div
      v-if="actionError"
      class="callout callout-bad p-4"
    >
      {{ actionError }}
    </div>

    <!-- 没有 plugins.write:先说清缺什么,别让人对着一排灰按钮猜 -->
    <div
      v-if="!canManage && !pluginError"
      class="callout callout-warn px-4 py-3"
    >
      {{ gap.message }} {{ gap.next }}
    </div>

    <ApiRequestError
      v-if="bundleError"
      :error="bundleError"
      title="拉不到能力包"
    />
    <div v-if="bundleActionError" class="callout callout-bad p-4">
      {{ bundleActionError }}
    </div>
    <section v-if="bundles.length" class="space-y-3">
      <div class="flex items-center justify-between">
        <h2 class="text-[13px] font-semibold">能力包</h2>
        <span class="eyebrow">递归组合 · 权限收紧</span>
      </div>
      <article v-for="plan in bundles" :key="plan.root.release" class="panel p-5">
        <div class="flex items-start justify-between gap-3">
          <div class="min-w-0">
            <div class="flex flex-wrap items-center gap-2">
              <h2 class="font-mono text-[13px] font-medium">{{ plan.root.name }}</h2>
              <span class="font-mono text-[11px] text-ink-faint">v{{ plan.root.version }}</span>
              <span class="chip" :class="plan.root.state === 'available' ? 'chip-ok' : plan.root.state === 'error' || plan.root.state === 'degraded' ? 'chip-warn' : ''">
                {{ BUNDLE_LABELS[plan.root.state] || plan.root.state }}
              </span>
            </div>
            <p class="mt-1 break-all font-mono text-[10.5px] text-ink-faint">{{ plan.root.digest }}</p>
          </div>
          <button
            class="btn-solid btn-sm shrink-0"
            :disabled="!canInstall || installing === plan.root.release || plan.root.state === 'available' || plan.root.state === 'degraded'"
            :title="canInstall ? '全图验证通过后安装并激活' : '需要部署维护权限 plugins.deployment.write'"
            @click="installBundle(plan.root.release)"
          >
            {{ installing === plan.root.release ? '安装中…' : plan.root.state === 'available' || plan.root.state === 'degraded' ? '已安装' : '安装并启用' }}
          </button>
        </div>
        <p v-if="permissionSummary(plan.root)" class="mt-3 text-[11.5px] text-ink-soft">
          聚合权限：{{ permissionSummary(plan.root) }}
        </p>
        <p v-if="plan.root.error" class="mt-2 text-[11.5px] text-coral">{{ plan.root.error }}</p>
        <details v-if="plan.root.children?.length" class="mt-4 border-t border-line/70 pt-3">
          <summary class="cursor-pointer text-[12px] font-medium text-ink-soft">展开子插件、版本与权限</summary>
          <BundleTree :nodes="plan.root.children" class="mt-3" />
        </details>
      </article>
    </section>

    <div v-if="loading && !plugins.length" class="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
      <div v-for="i in 6" :key="i" class="h-[210px] skeleton" />
    </div>

    <EmptyState
      v-else-if="!pluginError && !plugins.length"
      icon="plugins"
      title="插件目录是空的"
      hint="把 manifest v2 插件放进 plugins/ 目录，重启后即可被发现。"
    />

    <div v-else-if="!pluginError" class="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
      <article
        v-for="plugin in visiblePlugins"
        :key="plugin.id"
        class="panel panel-lift flex flex-col p-5"
      >
        <div class="flex items-start justify-between gap-3">
          <span
            class="grid h-9 w-9 place-items-center rounded-tile bg-well text-ink-soft transition-colors duration-200 ease-[var(--ease)]"
          >
            <AppIcon :name="plugin.enabled ? 'plugins' : 'box'" :size="16" />
          </span>
          <span
            class="chip"
            :class="plugin.lifecycle ? lifecycleClass(plugin.lifecycle.status) : plugin.error ? 'chip-warn' : plugin.enabled ? 'chip-ok' : ''"
            :title="plugin.lifecycle?.blocking_issues.join('；') || plugin.error || plugin.reason"
          >
            {{ plugin.lifecycle ? lifecycleLabel(plugin.lifecycle.status) : plugin.error ? '起不来' : plugin.enabled ? '已启用' : '未启用' }}
          </span>
        </div>

        <h2 class="mt-4 font-mono text-[13px] font-medium">{{ plugin.name }}</h2>
        <p class="mt-1.5 line-clamp-3 text-[12px] leading-relaxed text-ink-soft">
          {{ plugin.description }}
        </p>

        <p v-if="plugin.lifecycle" class="mt-2 text-[11px] leading-relaxed text-ink-faint">
          {{ plugin.lifecycle.blocking_issues.join('；') || 'release / activation / grant / runtime 均已就绪' }}
        </p>
        <template v-else>
        <p v-if="plugin.error" class="mt-2 font-mono text-[11px] text-coral">
          {{ plugin.error }}
        </p>
        <p
          v-else-if="!plugin.platform_available"
          class="mt-2 font-mono text-[11px] text-ink-faint"
          title="租户改不了这一层:平台没提供就是没提供"
        >
          平台未提供 · 改部署配置才谈得上启用
        </p>
        <p v-else-if="!plugin.enabled" class="mt-2 font-mono text-[11px] text-ink-faint">
          {{ forgot(plugin.reason) }}
        </p>
        <p v-else-if="plugin.instances.length" class="mt-2 font-mono text-[11px] text-ink-faint">
          实例 {{ plugin.instances.join(', ') }}
        </p>
        </template>

        <div class="mt-3 flex flex-wrap gap-1">
          <span
            v-for="cap in plugin.capabilities.slice(0, 3)"
            :key="cap"
            class="rounded bg-well px-1.5 py-0.5 font-mono text-[10.5px] text-ink-faint"
          >
            {{ cap }}
          </span>
          <span
            v-if="plugin.capabilities.length > 3"
            class="px-1 font-mono text-[10.5px] text-ink-faint"
          >
            +{{ plugin.capabilities.length - 3 }}
          </span>
        </div>

        <div class="mt-auto flex items-center justify-between border-t border-line/70 pt-3.5">
          <NuxtLink
            :to="scopedTo('/plugins/' + encodeURIComponent(plugin.id))"
            class="inline-flex items-center gap-1 text-[12px] font-medium text-ink-soft transition-colors hover:text-ink"
          >
            查看详情
            <AppIcon name="external-link" :size="12" />
          </NuxtLink>
          <span class="font-mono text-[11px] text-ink-faint">v{{ plugin.version }}</span>

          <button
            class="inline-flex items-center gap-1.5 rounded border border-line px-2.5 py-1 text-[11.5px] font-medium transition-colors hover:border-ink/40 disabled:opacity-40"
            :disabled="!canManage || toggling === plugin.id || !plugin.platform_available"
            :title="!plugin.platform_available
              ? '平台没提供这个插件,先在部署里打开它'
              : canManage ? '' : gap.message"
            @click="setEnabled(plugin.id, !plugin.tenant_enabled)"
          >
            {{ toggling === plugin.id ? '…' : plugin.tenant_enabled ? '撤销授权' : '授权' }}
          </button>
        </div>
      </article>
    </div>
  </div>
</template>
