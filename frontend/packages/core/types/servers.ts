// packages/core/types/servers.ts
//
// 服务器 = 通用资源模型里 kind=server 的那一批,加上它名下 runs / listens 的
// 运行资源。形状全部来自 GET /api/resources,这里只补页面要算的东西。
import type { components } from '../api/schema'

type S = components['schemas']

export type ResourceNode = S['ResourceNodeDTO']
export type ResourceLink = S['ResourceLinkDTO']

/** 一台服务器 + 它名下的运行资源。清单只读,过期了也不改写它。 */
export interface ServerView {
  server: ResourceNode
  processes: ResourceNode[]
  services: ResourceNode[]
  containers: ResourceNode[]
  ports: ResourceNode[]
}

/** 清单的健康状况。过期不是"没见过",是"上次见过、现在不知道"。 */
export type ServerHealth = 'ok' | 'stale' | 'unknown'
