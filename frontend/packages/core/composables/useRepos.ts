// 仓库与项目:范围闸的两档从这两个列表里长出来。
//
// 两者都是"当前工作区里有什么"的答案,不是新的数据边界:换工作区才换一整套,
// 换档只是把同一批数据收窄。所以它们跟工作区走,不跟范围闸走。
import { computed, onMounted, ref } from 'vue'
import { apiUrl, request } from '../api/typed'
import { explainError } from '../api/explain'
import { mockProjects, mockRepos } from '../mock'
import type { Project, Repo } from '../types/repos'

export function useRepos() {
  const useMock = useRuntimeConfig().public.useMock === true
  // 工作区由调用层补进路径(typed.ts 的 scopePath),这里不带参数
  const repos = ref<Repo[]>([])
  const projects = ref<Project[]>([])
  const loading = ref(true)
  /** 人话:页面那一行要显示原因,不是「确认引擎在跑」 */
  const error = ref('')

  async function fetch() {
    loading.value = true
    error.value = ''
    try {
      if (useMock) {
        repos.value = mockRepos
        projects.value = mockProjects
      } else {
        // 首屏就要:范围闸的两档在服务端渲染时也得是最终值,否则水合前先画空,
        // 水合时又长出选项 —— 那正是对不上的一种。
        const [r, p] = await Promise.all([
          request<Repo[]>(apiUrl('/api/repos')),
          request<{ items?: Project[] }>(apiUrl('/api/projects')),
        ])
        repos.value = r
        projects.value = p.items ?? []
      }
    } catch (e) {
      const why = explainError(e)
      error.value = `${why.message} ${why.next}`.trim()
    } finally {
      loading.value = false
    }
  }

  // 服务端与客户端都跑一次:服务端那一次的结果随 payload 下发,客户端水合读的
  // 就是它;水合完再取一次,是为了这一屏停留期间数据变了也能自己更新。
  fetch()
  if (import.meta.client) {
    // 首屏已经有答案,重取放到挂载之后,别在水合过程中改 DOM。
    onMounted(() => fetch())
  }

  /** 当前档里的仓库:选了仓库就是那一个,选了项目就是那个项目下面的。 */
  function inScope(project: string, repo: string): Repo[] {
    if (repo) return repos.value.filter((r) => r.slug === repo)
    if (project) return repos.value.filter((r) => r.project === project)
    return repos.value
  }

  return { repos, projects, loading, error, inScope, refresh: fetch }
}
