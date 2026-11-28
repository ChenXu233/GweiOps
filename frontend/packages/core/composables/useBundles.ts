import { BundlesApi } from '../api/client'
import { explainText } from '../api/explain'

export function useBundles() {
  const useMock = useRuntimeConfig().public.useMock === true
  const bundles = ref<Awaited<ReturnType<typeof BundlesApi.list>>>([])
  const loading = ref(true)
  const error = ref<unknown>(null)
  const actionError = ref('')
  const installing = ref('')

  async function fetch() {
    loading.value = true
    error.value = null
    try {
      bundles.value = useMock ? [] : await BundlesApi.list()
    } catch (e) {
      error.value = e
    } finally {
      loading.value = false
    }
  }

  async function install(release: string): Promise<boolean> {
    installing.value = release
    actionError.value = ''
    try {
      await BundlesApi.install(release)
      await fetch()
      return true
    } catch (e) {
      actionError.value = explainText(e)
      return false
    } finally {
      installing.value = ''
    }
  }

  if (import.meta.client) fetch()
  return { bundles, loading, error, actionError, installing, install, refresh: fetch }
}
