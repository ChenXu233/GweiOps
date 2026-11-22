import assert from 'node:assert/strict'
import { test } from 'node:test'
import { bridgeAllowed, pluginAssetUrl, readPluginBridgeRequest } from './pluginFrameUtils.ts'

test('为任意插件名生成同源、编码后的 ui 资产 URL', () => {
  assert.equal(pluginAssetUrl('acme-dock', 'index.html'), '/api/plugins/acme-dock/ui/index.html')
  assert.equal(
    pluginAssetUrl('acme dock', 'nested/main page.html'),
    '/api/plugins/acme%20dock/ui/nested/main%20page.html',
  )
})

test('拒绝插件资产路径逃逸与畸形编码', () => {
  for (const entry of ['', '/index.html', '../secret', 'a/../../secret', 'a\\b.html', '%2e%2e/secret', 'C:/secret']) {
    assert.equal(pluginAssetUrl('acme-dock', entry), '', entry)
  }
  assert.equal(pluginAssetUrl('../other', 'index.html'), '')
  assert.equal(pluginAssetUrl('acme/dock', 'index.html'), '')
  assert.equal(pluginAssetUrl('acme-dock', '%zz'), '')
})

test('消息桥只接受白名单完整路径段及同源相对 GET 路径', () => {
  for (const path of ['/api/plugins', '/api/plugins/acme/ui/index.html', '/api/metrics?prefix=gwei_', '/api/health']) {
    assert.equal(bridgeAllowed(path), true, path)
  }
  for (const path of [
    '/api/pluginsevil',
    '/api/metrics-old',
    'https://example.com/api/metrics',
    '//example.com/api/metrics',
    '/api/plugins/../health',
    '/api/plugins/%2e%2e/health',
    '/api/plugins/%2F..%2Fhealth',
    '/api/plugins\\..\\health',
    '/api/metrics#fragment',
    '/api/issues',
    '',
    null,
  ]) {
    assert.equal(bridgeAllowed(path), false, String(path))
  }
})

test('消息桥同时锁定当前 iframe source 与 opaque origin', () => {
  const frame = {} as Window
  const other = {} as Window
  const data = { type: 'gwei:bridge:fetch', id: 1, path: '/api/metrics' }
  assert.deepEqual(
    readPluginBridgeRequest({ data, origin: 'null', source: frame }, frame),
    { type: 'gwei:bridge:fetch', id: 1, path: '/api/metrics' },
  )
  assert.equal(readPluginBridgeRequest({ data, origin: 'null', source: other }, frame), null)
  assert.equal(readPluginBridgeRequest({ data, origin: 'https://example.com', source: frame }, frame), null)
  assert.equal(readPluginBridgeRequest({ data, origin: 'null', source: frame }, null), null)
  assert.equal(readPluginBridgeRequest({ data: { ...data, id: Number.NaN }, origin: 'null', source: frame }, frame), null)
  assert.equal(readPluginBridgeRequest({ data: { ...data, type: 'other' }, origin: 'null', source: frame }, frame), null)
})
