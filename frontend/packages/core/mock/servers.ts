// packages/core/mock/servers.ts
//
// 演示用的只读清单:两台服务器,身份、健康、运行资源都照 inventory-discovery
// 插件真实产出的字段写(external_id / fingerprint / collected_at / automation_level)。
import type { ResourceNode } from '../types/servers'

function node(
  kind: string,
  key: string,
  slug: string,
  name: string,
  attributes: Record<string, unknown>,
): ResourceNode {
  return {
    id: `${kind}:${key}`,
    kind,
    key,
    slug,
    name,
    attributes,
    created_at: '2026-11-20T09:12:00+08:00',
    relations: [],
  }
}

const ALPHA = 'a1b2c3d4e5f60718'
const BETA = 'f0e1d2c3b4a59687'

export const mockResources: ResourceNode[] = [
  node('server', ALPHA, `server-${ALPHA.slice(0, 12)}`, 'web-01', {
    external_id: ALPHA,
    fingerprint: `ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI${ALPHA}`,
    hostname: 'web-01',
    addresses: ['root@10.0.0.11:22'],
    os: 'Debian GNU/Linux 12 (bookworm)',
    version: 'Debian GNU/Linux 12 (bookworm)',
    health: 'ok',
    last_seen: '2026-11-20T09:12:00+08:00',
    collected_at: '2026-11-20T09:12:00+08:00',
    automation_level: 'L0',
    // 这台机器对应的下游目标:账本按它记账,详情页才能把这台机器动过什么捞出来
    binding: 'compose',
    source: 'inventory-discovery',
    scope: 'inventory-ssh',
    target: 'root@10.0.0.11:22',
    server_external_id: ALPHA,
  }),
  node('server', BETA, `server-${BETA.slice(0, 12)}`, 'batch-02', {
    external_id: BETA,
    fingerprint: `ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI${BETA}`,
    hostname: 'batch-02',
    addresses: ['root@10.0.0.12:22'],
    os: 'Alpine Linux 3.20',
    version: 'Alpine Linux 3.20',
    // 断连过:清单是上一次采集的事实,界面要说"过期",不能说"一切正常"
    health: 'stale',
    stale: true,
    stale_reason: 'connect timeout after 10s',
    last_seen: '2026-11-18T21:40:00+08:00',
    collected_at: '2026-11-18T21:40:00+08:00',
    automation_level: 'L0',
    source: 'inventory-discovery',
    scope: 'inventory-ssh',
    target: 'root@10.0.0.12:22',
    server_external_id: BETA,
  }),
  node('service', `${ALPHA}:service:sshd`, `server-${ALPHA.slice(0, 12)}-service-sshd`, 'sshd', {
    pids: [812],
    version: 'OpenSSH_9.7p1',
    health: 'running',
    source: 'inventory-discovery',
    scope: 'inventory-ssh',
    target: 'root@10.0.0.11:22',
    server_external_id: ALPHA,
  }),
  node('service', `${ALPHA}:service:python3`, `server-${ALPHA.slice(0, 12)}-service-python3`, 'python3', {
    pids: [1455],
    version: 'Python 3.12.7',
    health: 'running',
    source: 'inventory-discovery',
    scope: 'inventory-ssh',
    target: 'root@10.0.0.11:22',
    server_external_id: ALPHA,
  }),
  node('container', `${ALPHA}:container:abc123456789`, `server-${ALPHA.slice(0, 12)}-container-abc123456789`, 'api-gateway', {
    container_id: 'abc123456789abcdef',
    image: 'ghcr.io/acme/api-gateway:v1.4.2',
    status: 'Up 3 days',
    version: 'ghcr.io/acme/api-gateway:v1.4.2',
    source: 'inventory-discovery',
    scope: 'inventory-ssh',
    target: 'root@10.0.0.11:22',
    server_external_id: ALPHA,
  }),
  node('port', `${ALPHA}:port:tcp:22`, `server-${ALPHA.slice(0, 12)}-port-tcp-22`, 'tcp/22', {
    protocol: 'tcp',
    port: 22,
    program: '812/sshd',
    source: 'inventory-discovery',
    scope: 'inventory-ssh',
    target: 'root@10.0.0.11:22',
    server_external_id: ALPHA,
  }),
  node('port', `${ALPHA}:port:tcp:8080`, `server-${ALPHA.slice(0, 12)}-port-tcp-8080`, 'tcp/8080', {
    protocol: 'tcp',
    port: 8080,
    program: '1455/python3',
    source: 'inventory-discovery',
    scope: 'inventory-ssh',
    target: 'root@10.0.0.11:22',
    server_external_id: ALPHA,
  }),
  node('process', `${ALPHA}:pid:812`, `server-${ALPHA.slice(0, 12)}-pid-812`, 'sshd', {
    pid: 812,
    command: 'sshd',
    args: '/usr/sbin/sshd -D',
    health: 'running',
    source: 'inventory-discovery',
    scope: 'inventory-ssh',
    target: 'root@10.0.0.11:22',
    server_external_id: ALPHA,
  }),
  node('process', `${ALPHA}:pid:1455`, `server-${ALPHA.slice(0, 12)}-pid-1455`, 'python3', {
    pid: 1455,
    command: 'python3',
    args: 'python3 -m http.server 8080',
    health: 'running',
    source: 'inventory-discovery',
    scope: 'inventory-ssh',
    target: 'root@10.0.0.11:22',
    server_external_id: ALPHA,
  }),
  node('process', `${BETA}:pid:1`, `server-${BETA.slice(0, 12)}-pid-1`, 'init', {
    pid: 1,
    command: 'init',
    args: 'init',
    health: 'stale',
    source: 'inventory-discovery',
    scope: 'inventory-ssh',
    target: 'root@10.0.0.12:22',
    server_external_id: BETA,
  }),
]
