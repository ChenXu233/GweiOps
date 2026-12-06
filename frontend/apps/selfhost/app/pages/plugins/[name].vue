<script setup lang="ts">
import { PluginsApi, SettingsScopesApi } from '@gwei/core/api/client'
import { explainText } from '@gwei/core/api/explain'
import { useWorkspaces } from '@gwei/core/composables/useWorkspaces'
import type { PluginManifestDTO } from '@gwei/core/types/plugin'
import { pluginAssetUrl } from '~/components/pluginFrameUtils'
import { useRouteParam } from '~/composables/useRouteParam'

interface ScopeField {
  name: string
  required: boolean
  expose: string
  set: boolean
  value: string | null
  description: string
  multiline: boolean
}
interface Scope {
  name: string
  fields: ScopeField[]
  missing: string[]
}

const name = useRouteParam('name')
const { hrefFor: scopedTo } = useWorkspaces()
const { can } = useAuth()
const canManage = computed(() => can('plugins.write'))
const canSettings = computed(() => can('settings.write'))
const canDeploy = computed(() => can('plugins.deployment.write'))
const detail = ref<Awaited<ReturnType<typeof PluginsApi.detail>> | null>(null)
const loading = ref(true)
const error = ref('')
const actionError = ref('')
const actionMessage = ref('')
const busy = ref('')
const bindingDraft = ref('')
const bindingSaving = ref(false)
const testing = ref(false)
const testResult = ref<Awaited<ReturnType<typeof PluginsApi.test>> | null>(null)
const drafts = reactive<Record<string, Record<string, string>>>({})

const plugin = computed(() => detail.value?.plugin ?? null)
const scopes = computed(() => (detail.value?.scopes ?? []) as unknown as Scope[])
const manifest = computed(() => plugin.value as unknown as PluginManifestDTO | null)
const page = computed(() => manifest.value?.pages?.[0] || null)
const assetUrl = computed(() => manifest.value && page.value ? pluginAssetUrl(manifest.value.name, page.value.entry) : '')
const lifecycleRows = computed<Array<[string, { state: string }]>>(() => {
  const value = plugin.value?.lifecycle
  if (!value) return []
  const candidates: Array<[string, { state: string } | null | undefined]> = [
    ['Release', value.release], ['安装', value.installation], ['激活', value.activation],
    ['授权', value.grant], ['运行时', value.runtime],
  ]
  return candidates.filter((entry): entry is [string, { state: string }] => Boolean(entry[1]))
})

/** 就地显示用:原因 + 下一步,统一由 api/explain.ts 给,不在这里剥前缀。 */
function text(reason: unknown): string {
  return explainText(reason)
}
function draftValue(scope: string, field: string): string {
  return drafts[scope]?.[field] ?? ''
}
function setDraft(scope: string, field: string, value: string) {
  if (!drafts[scope]) drafts[scope] = {}
  drafts[scope][field] = value
}
async function load() {
  loading.value = true
  error.value = ''
  try {
    detail.value = await PluginsApi.detail(name.value)
    const current = plugin.value?.lifecycle?.bindings?.[0]?.resource
    const runtimeBinding = plugin.value?.lifecycle?.runtime?.attributes?.binding
    bindingDraft.value = current || (typeof runtimeBinding === 'string' ? runtimeBinding : '')
  } catch (reason) {
    error.value = text(reason)
  } finally {
    loading.value = false
  }
}
async function toggleGrant() {
  if (!plugin.value || !canManage.value) return
  busy.value = 'grant'
  actionError.value = ''
  try {
    if (plugin.value.tenant_enabled) await PluginsApi.disable(plugin.value.name)
    else await PluginsApi.enable(plugin.value.name)
    actionMessage.value = plugin.value.tenant_enabled ? '已撤销本工作区授权' : '已授予本工作区使用权限'
    await load()
  } catch (reason) { actionError.value = text(reason) } finally { busy.value = '' }
}
async function runTest() {
  if (!plugin.value || !canManage.value) return
  testing.value = true
  actionError.value = ''
  try {
    testResult.value = await PluginsApi.test(plugin.value.name)
    actionMessage.value = testResult.value.ok ? '全部运行实例健康' : '测试已返回,请处理失败实例'
  } catch (reason) { actionError.value = text(reason) } finally { testing.value = false }
}
async function saveBinding() {
  if (!plugin.value || !canDeploy.value || !bindingDraft.value.trim()) return
  bindingSaving.value = true
  actionError.value = ''
  try {
    detail.value = await PluginsApi.bind(plugin.value.name, bindingDraft.value.trim())
    actionMessage.value = '资源目标已保存,后续效果按新目标解析'
  } catch (reason) { actionError.value = text(reason) } finally { bindingSaving.value = false }
}
async function saveScope(scope: Scope) {
  if (!canSettings.value) return
  const values = Object.fromEntries(Object.entries(drafts[scope.name] || {}).filter(([, value]) => value !== ''))
  if (!Object.keys(values).length) {
    actionError.value = '先填写要修改的配置项;留空不会覆盖原值'
    return
  }
  busy.value = scope.name
  actionError.value = ''
  try {
    await SettingsScopesApi.put(scope.name, values)
    delete drafts[scope.name]
    actionMessage.value = '配置已保存,回显仍按字段自己的规则'
    await load()
  } catch (reason) { actionError.value = text(reason) } finally { busy.value = '' }
}
onMounted(load)
watch(name, load)
</script>

<template>
  <div class="space-y-5">
    <NuxtLink :to="scopedTo('/marketplace')" class="inline-flex items-center gap-1.5 text-[12px] font-medium text-ink-faint hover:text-ink">
      <AppIcon name="arrow-right" :size="13" class="rotate-180" /> 回到插件
    </NuxtLink>
    <ApiRequestError
      v-if="error"
      :error="error"
      title="读取插件详情失败"
      :retry="() => load()"
      :retrying="loading"
    />
    <div v-else-if="loading && !plugin" class="space-y-3"><div class="h-24 skeleton" /><div class="h-96 skeleton" /></div>
    <template v-else-if="plugin">
      <PageHeader :eyebrow="plugin.type" :title="plugin.name" :description="plugin.description">
        <template #actions>
          <span class="chip" :class="plugin.lifecycle?.status === 'available' ? 'chip-ok' : 'chip-warn'">{{ plugin.lifecycle?.status || 'unknown' }}</span>
          <span class="font-mono text-[11px] text-ink-faint">{{ plugin.release }}</span>
        </template>
      </PageHeader>
      <div v-if="actionError" class="panel border-coral/30 bg-coral/5 p-4 text-[12px] text-coral">{{ actionError }}</div>
      <div v-if="actionMessage" class="panel border-mint/30 bg-mint/5 p-4 text-[12px] text-ink-soft">{{ actionMessage }}</div>

      <!-- 这个插件的「交给 AI」:交出去的是它的清单与生命周期事实。
           装代码、改权限、卸载仍有绑定的包这些事,依旧留给人。 -->
      <AiHandOff
        :goal="`解释插件 ${plugin.name} 的当前状态,并指出还缺什么才能正常用`"
        :context="{
          page: 'plugin',
          name: plugin.name,
          release: plugin.release || '',
          lifecycle: plugin.lifecycle?.status || '',
        }"
      />

      <section class="grid gap-4 lg:grid-cols-3">
        <article class="panel p-5">
          <h2 class="text-[13px] font-semibold">健康测试</h2>
          <p class="mt-1 text-[11.5px] text-ink-faint">逐实例调用真实 health_check,不执行效果。</p>
          <button class="btn-solid btn-sm mt-4" :disabled="!canManage || testing" :title="canManage ? '测试运行实例' : '需要 plugins.write'" @click="runTest">{{ testing ? '测试中…' : '测试连接' }}</button>
          <ul v-if="testResult" class="mt-3 space-y-2 text-[11.5px]">
            <li v-for="check in testResult.checks" :key="check.instance" class="rounded bg-well/60 p-2">
              <span :class="check.ok ? 'text-mint' : 'text-coral'">{{ check.ok ? '正常' : '失败' }}</span>
              <span class="ml-2 font-mono">{{ check.instance }}</span>
              <p v-if="check.error" class="mt-1 text-coral">{{ check.error }}</p>
            </li>
            <li v-if="!testResult.checks.length" class="text-ink-faint">没有运行实例可测试。</li>
          </ul>
        </article>
        <article class="panel p-5">
          <h2 class="text-[13px] font-semibold">工作区授权</h2>
          <p class="mt-1 text-[11.5px] text-ink-faint">平台提供与租户授权是两层;这里只改当前工作区。</p>
          <button class="btn-ghost btn-sm mt-4" :disabled="!canManage || busy === 'grant' || !plugin.platform_available" :title="canManage ? '修改本工作区授权' : '需要 plugins.write'" @click="toggleGrant">
            {{ plugin.tenant_enabled ? '撤销授权' : '授予使用权限' }}
          </button>
          <p class="mt-3 text-[11px] text-ink-faint">部署提供:{{ plugin.platform_available ? '是' : '否' }} · 本工作区:{{ plugin.tenant_enabled ? '已授权' : '未授权' }}</p>
        </article>
        <article v-if="plugin.type !== 'bundle'" class="panel p-5">
          <h2 class="text-[13px] font-semibold">资源目标</h2>
          <p class="mt-1 text-[11.5px] text-ink-faint">部署级覆盖,立即影响目标解析并活过重启。</p>
          <div class="mt-3 flex gap-2">
            <input v-model="bindingDraft" class="field min-w-0 flex-1 font-mono text-[12px]" placeholder="例如 prod" :disabled="!canDeploy">
            <button class="btn-solid btn-sm" :disabled="!canDeploy || bindingSaving || !bindingDraft.trim()" :title="canDeploy ? '保存资源目标' : '需要 plugins.deployment.write'" @click="saveBinding">{{ bindingSaving ? '保存中…' : '绑定' }}</button>
          </div>
          <p v-for="row in plugin.lifecycle?.bindings || []" :key="row.workspace + row.resource" class="mt-2 font-mono text-[11px] text-ink-faint">{{ row.workspace || 'instance' }} → {{ row.resource }}</p>
        </article>
      </section>

      <section class="panel p-5">
        <h2 class="text-[13px] font-semibold">配置</h2>
        <p v-if="detail?.configuration_error" class="mt-3 text-[12px] text-coral">{{ detail.configuration_error }}</p>
        <p v-else-if="!scopes.length" class="mt-3 text-[12px] text-ink-faint">这个插件没有声明配置项,或当前身份没有 settings.read。</p>
        <div v-for="scope in scopes" :key="scope.name" class="mt-4 rounded-panel border border-line/70 p-4">
          <div class="flex items-center justify-between"><h3 class="font-mono text-[12px]">{{ scope.name }}</h3><span class="text-[11px] text-coral">{{ scope.missing.length ? '缺 ' + scope.missing.join('、') : '' }}</span></div>
          <div class="mt-3 grid gap-3 md:grid-cols-2">
            <label v-for="field in scope.fields" :key="field.name" class="block text-[11.5px]">
              <span class="font-medium">{{ field.name }}<span v-if="field.required" class="text-coral"> *</span></span>
              <span class="ml-2 text-ink-faint">{{ field.description }}</span>
              <textarea v-if="field.multiline" rows="3" class="field-area mt-1 w-full font-mono text-[12px]" :value="draftValue(scope.name, field.name)" :placeholder="field.set ? '已设置,留空不修改' : '未设置'" :disabled="!canSettings" @input="setDraft(scope.name, field.name, ($event.target as HTMLTextAreaElement).value)" />
              <input v-else class="field-area mt-1 w-full font-mono text-[12px]" :type="field.expose === 'never' ? 'password' : 'text'" :value="draftValue(scope.name, field.name)" :placeholder="field.set ? '已设置,留空不修改' : (field.value || '未设置')" :disabled="!canSettings" @input="setDraft(scope.name, field.name, ($event.target as HTMLInputElement).value)">
            </label>
          </div>
          <button class="btn-solid btn-sm mt-4" :disabled="!canSettings || busy === scope.name" :title="canSettings ? '保存这个 scope' : '需要 settings.write'" @click="saveScope(scope)">{{ busy === scope.name ? '保存中…' : '保存配置' }}</button>
        </div>
      </section>

      <section v-if="detail?.bundle" class="panel p-5">
        <h2 class="text-[13px] font-semibold">子插件与版本</h2>
        <BundleTree :nodes="detail.bundle.root.children" class="mt-3" />
      </section>
      <p v-if="detail?.bundle_error" class="panel border-coral/30 p-4 text-[12px] text-coral">{{ detail.bundle_error }}</p>

      <section class="grid gap-4 lg:grid-cols-2">
        <article class="panel p-5">
          <h2 class="text-[13px] font-semibold">生命周期与版本</h2>
          <dl class="mt-3 space-y-2 text-[11.5px]">
            <div v-for="[label,row] in lifecycleRows" :key="label" class="flex justify-between gap-3 rounded bg-well/50 p-2"><dt>{{ label }}</dt><dd class="font-mono">{{ row?.state }}</dd></div>
          </dl>
          <div class="mt-3 flex flex-wrap gap-1"><span v-for="release in detail?.releases || []" :key="release" class="rounded bg-well px-2 py-1 font-mono text-[10.5px]">{{ release }}</span></div>
          <p v-if="plugin.lifecycle?.blocking_issues.length" class="mt-3 text-[11.5px] text-coral">{{ plugin.lifecycle.blocking_issues.join('；') }}</p>
        </article>
        <article class="panel p-5">
          <h2 class="text-[13px] font-semibold">操作日志</h2>
          <p v-if="detail?.logs_error" class="mt-3 text-[12px] text-coral">{{ detail.logs_error }}</p>
          <p v-else-if="!detail?.logs.length" class="mt-3 text-[12px] text-ink-faint">还没有这个插件的审计记录。</p>
          <ul class="mt-3 max-h-72 space-y-2 overflow-auto">
            <li v-for="row in detail?.logs || []" :key="row.id" class="rounded bg-well/50 p-2 text-[11px]"><div class="flex justify-between gap-2"><span class="font-mono">{{ row.action }}</span><span class="text-ink-faint">{{ row.created_at }}</span></div><p class="mt-1 text-ink-faint">{{ row.actor_name || 'system' }}</p><code v-if="Object.keys(row.detail).length" class="mt-1 block break-all">{{ JSON.stringify(row.detail) }}</code></li>
          </ul>
        </article>
      </section>

      <section v-if="manifest && page && assetUrl" class="panel overflow-hidden">
        <header class="flex items-center justify-between border-b border-line p-4"><h2 class="text-[13px] font-semibold">{{ page.title }}</h2><span class="chip font-mono text-[10.5px]">沙箱运行</span></header>
        <PluginFrame :plugin="manifest.name" :entry="page.entry" :title="page.title" class="block h-[70vh] w-full" />
      </section>
      <!-- 清单读到了、但没有声明页面:这跟「读失败」是两件事,各说各的 -->
      <section v-else-if="!manifest?.pages?.length" class="panel px-5 py-4 text-[12.5px] text-ink-faint">
        这个插件在清单里,但没有声明任何页面。
      </section>
    </template>
  </div>
</template>
