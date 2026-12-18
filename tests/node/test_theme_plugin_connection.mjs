import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import vm from 'node:vm'
import { accountPageDestination, clearCompletedPluginReturn } from '../../web/src/auth/navigation.js'

const read = path => readFileSync(new URL('../../web/' + path, import.meta.url), 'utf8')
const require = createRequire(new URL('../../web/package.json', import.meta.url))
const { computed, ref } = require('vue')
const { parse } = require('@vue/compiler-sfc')
const bootstrap = read('index.html').match(/<script>([\s\S]*?)<\/script>/)[1]

test('首屏和偏好控件共用默认值、持久化与非法值回退', async () => {
  for (const [index, saved] of [null, 'classic', 'invalid'].entries()) {
    const values = new Map([['kedaibiao.theme', saved]])
    globalThis.localStorage = { getItem: k => values.get(k), setItem: (k, v) => values.set(k, v) }
    globalThis.document = { documentElement: { dataset: {} } }
    vm.runInNewContext(bootstrap, { localStorage, document })
    const { useTheme } = await import('../../web/src/composables/useTheme.js?case=' + index)
    const expected = saved === 'classic' ? 'classic' : 'warm-paper'
    const header = useTheme(), account = useTheme()
    assert.equal(document.documentElement.dataset.theme, expected)
    assert.equal(header.theme.value, expected)
    assert.equal(values.get('kedaibiao.theme'), expected)
    header.setTheme('classic')
    assert.equal(account.theme.value, 'classic')
    assert.equal(document.documentElement.dataset.theme, 'classic')
    assert.equal(values.get('kedaibiao.theme'), 'classic')
    account.setTheme('invalid')
    assert.equal(header.theme.value, 'warm-paper')
  }
  delete globalThis.document
  delete globalThis.localStorage
})

const { descriptor } = parse(read('src/components/PluginConnectionCard.vue'))
const states = ['a'.repeat(32), 'b'.repeat(32)]
const CONFIRMED = '插件已自动连接完成。'

function setupCard(query = {}, fullPath = '/me', options = {}) {
  const calls = [], messages = [], status = [], revoked = [], cleared = []
  const route = { query, fullPath, path: '/me' }
  const api = '/me/extension-authorizations'
  let rows = [], mount, unmount, nextRequest = 0
  const listeners = new Map(), timers = new Map()
  const win = {
    location: { origin: 'https://reader.example' },
    crypto: { randomUUID: () => 'request-' + ++nextRequest },
    addEventListener: (event, fn) => listeners.set(event, fn),
    removeEventListener: event => listeners.delete(event),
    postMessage: (...args) => messages.push(args),
  }
  win.top = options.frame ? {} : win
  const ctx = vm.createContext({
    computed, ref, watch() {},
    clearCompletedPluginReturn: path => { cleared.push(path); clearCompletedPluginReturn(path) },
    onMounted(fn) { mount = fn }, onUnmounted(fn) { unmount = fn }, useRoute: () => route,
    defineEmits: () => (event, value) => { if (event === 'connection-status') status.push(value) },
    window: win,
    setTimeout(fn, delay) { timers.set(delay, fn); return delay },
    clearTimeout(delay) { timers.delete(delay) },
    get: async path => { assert.equal(path, api); return rows },
    post: async (path, body) => {
      assert.equal(path, api)
      calls.push(body.ttl_mode)
      const permanent = body.ttl_mode === 'permanent'
      const row = { id: calls.length + 6, ttl_mode: body.ttl_mode, never_expires: permanent,
        expires_at: permanent ? '9999-12-31T23:59:59Z' : '2040-01-01T00:00:00Z' }
      rows = [...rows, row]
      if (options.waitForPost) await options.waitForPost
      return { ...row, token: 'fixture', scopes: body.allow_analysis && !options.oldServer
        ? ['extension:read', 'extension:write', 'extension:analysis'] : ['extension:read', 'extension:write'] }
    },
    del: async path => {
      if (path === api) {
        revoked.push('all')
        rows = []
      } else {
        assert.ok(path.startsWith(api + '/'))
        const id = Number(path.slice(api.length + 1))
        revoked.push(id)
        rows = rows.filter(row => row.id !== id)
      }
    },
  })
  const script = descriptor.scriptSetup.content.replace(/^import .*\n/gm, '')
  const card = vm.runInContext(script + '\n;({ttlMode,allowAnalysis,connectPlugin,disconnect,connections,notice,busy})', ctx)
  mount()
  const send = (type, data, overrides = {}) => listeners.get('message')?.({
    source: win, origin: win.location.origin, data: { source: 'KEDAIBIAO_EXTENSION', type, ...data }, ...overrides,
  })
  const timeout = duration => {
    assert.ok(timers.has(duration))
    timers.get(duration)()
  }
  return { card, calls, messages, status, revoked, cleared, route, send, timeout, unmount }
}

test('网页点击等到本次同源、同窗口就绪消息后才签发，匹配回执才确认连接', async () => {
  const { card, calls, messages, status, send } = setupCard()
  assert.deepEqual(calls, [])
  card.connectPlugin()
  card.connectPlugin()
  assert.deepEqual(calls, [])
  const [[request, dest]] = messages
  assert.equal(dest, 'https://reader.example')
  assert.equal(request.source, 'KEDAIBIAO_WEB_AUTH')
  assert.equal(request.type, 'PLUGIN_AUTH_REQUEST')
  const state = states[0]
  const ready = { requestId: request.requestId, state }
  const connected = { state }
  await send('PLUGIN_AUTH_CONNECTED', connected)
  await send('PLUGIN_AUTH_READY', { ...ready, requestId: 'old' })
  await send('PLUGIN_AUTH_READY', { ...ready, state: 'invalid' })
  await send('PLUGIN_AUTH_READY', ready, { origin: 'https://elsewhere.example' })
  await send('PLUGIN_AUTH_READY', ready, { source: {} })
  assert.deepEqual(calls, [])
  await send('PLUGIN_AUTH_READY', ready)
  await send('PLUGIN_AUTH_READY', ready)
  assert.deepEqual(calls, ['30d'])
  assert.equal(messages[1][0].type, 'PLUGIN_AUTH_RESULT')
  assert.equal(messages[1][0].state, state)
  assert.equal(messages[1][0].token, 'fixture')
  assert.equal(messages[1][1], dest)
  assert.notEqual(card.notice.value, CONFIRMED)
  await send('PLUGIN_AUTH_CONNECTED', { state: states[1] })
  await send('PLUGIN_AUTH_CONNECTED', connected, { origin: 'https://elsewhere.example' })
  await send('PLUGIN_AUTH_CONNECTED', connected, { source: {} })
  assert.notEqual(card.notice.value, CONFIRMED)
  await send('PLUGIN_AUTH_CONNECTED', connected)
  assert.equal(card.notice.value, CONFIRMED)
  assert.equal(card.connections.value.length, 1)
  await card.disconnect(7)
  assert.equal(card.connections.value.length, 0)
  assert.deepEqual(status.filter(value => value !== 'loading'), ['disconnected', 'connected', 'disconnected'])
  assert.doesNotMatch(descriptor.template.content, /连接码|clipboard|\.token|copyCode/)
})

test('插件无响应不签发，迟到的旧请求不得满足第二次点击', async () => {
  const { card, calls, messages, send, timeout } = setupCard()
  card.connectPlugin()
  timeout(3000)
  assert.match(card.notice.value, /更新插件|从插件内发起/)
  assert.equal(card.busy.value, false)
  assert.deepEqual(calls, [])
  card.connectPlugin()
  assert.notEqual(messages[0][0].requestId, messages[1][0].requestId)
  await send('PLUGIN_AUTH_READY', { requestId: messages[0][0].requestId, state: states[0] })
  assert.deepEqual(calls, [])
  timeout(3000)
})

test('插件长效授权走旧深链，确认后只清理原返回地址并仍可撤销', async () => {
  const state = states[0]
  const original = '/me?tab=account&plugin_connect=1&state=' + state + '#plugin-connection'
  assert.equal(accountPageDestination(original), original)
  const { card, calls, messages, route, send, cleared, revoked } = setupCard({ plugin_connect: '1', state }, original)
  route.fullPath = '/me?tab=settings&plugin_connect=1&state=' + state
  assert.deepEqual(calls, [])
  route.fullPath = '/me?tab=credits&plugin_connect=1&state=' + state
  card.ttlMode.value = 'permanent'
  await card.connectPlugin()
  assert.deepEqual(calls, ['permanent'])
  assert.deepEqual(JSON.parse(JSON.stringify(messages)), [[{
    source: 'KEDAIBIAO_WEB_AUTH', type: 'PLUGIN_AUTH_RESULT', state, token: 'fixture',
    expires_at: '9999-12-31T23:59:59Z', ttl_mode: 'permanent', never_expires: true,
  }, 'https://reader.example']])
  assert.deepEqual(cleared, [])
  await send('PLUGIN_AUTH_CONNECTED', { state })
  assert.deepEqual(cleared, [original])
  assert.equal(card.connections.value[0].never_expires, true)
  await card.disconnect()
  assert.deepEqual(revoked, ['all'])
  assert.equal(card.connections.value.length, 0)
})

test('插件深链非法 state 与嵌入窗口均不能发起或签发', async () => {
  for (const state of ['', ['ambiguous'], 'contains a space', 'short']) {
    const { card, calls, messages } = setupCard({ plugin_connect: '1', state })
    await card.connectPlugin()
    assert.deepEqual(calls, [])
    assert.deepEqual(messages, [])
    assert.match(card.notice.value, /重新发起/)
  }
  const { card, calls, messages } = setupCard({}, '/me', { frame: true })
  await card.connectPlugin()
  assert.deepEqual(calls, [])
  assert.deepEqual(messages, [])
})

test('插件未确认时撤回本次新授权，保留前一次已确认授权', async () => {
  const { card, send, timeout, messages, revoked } = setupCard()
  card.connectPlugin()
  await send('PLUGIN_AUTH_READY', { requestId: messages[0][0].requestId, state: states[0] })
  await send('PLUGIN_AUTH_CONNECTED', { state: states[0] })
  card.connectPlugin()
  await send('PLUGIN_AUTH_READY', { requestId: messages[2][0].requestId, state: states[1] })
  timeout(15000)
  await send('PLUGIN_AUTH_CONNECTED', { state: states[1] })
  assert.deepEqual(revoked, [8])
  assert.match(card.notice.value, /未确认/)
  assert.deepEqual(card.connections.value.map(row => row.id), [7])
})

test('退出本页后迟到的签发结果不交给插件，并撤回该授权', async () => {
  let finishPost
  const waitForPost = new Promise(resolve => { finishPost = resolve })
  const { card, send, messages, unmount, revoked } = setupCard({}, '/me', { waitForPost })
  card.connectPlugin()
  const signing = send('PLUGIN_AUTH_READY', { requestId: messages[0][0].requestId, state: states[0] })
  unmount()
  finishPost()
  await signing
  assert.equal(messages.length, 1)
  assert.deepEqual(revoked, [7])
})

test('允许分析默认关闭，勾选后须新版插件及网站配合，旧网站返回的无效授权会撤销', async () => {
  for (const mode of ['oldPlugin', 'oldServer', 'new']) {
    const { card, calls, messages, send, revoked } = setupCard({}, '/me', { oldServer: mode === 'oldServer' })
    assert.equal(card.allowAnalysis.value, false)
    card.allowAnalysis.value = true
    card.connectPlugin()
    await send('PLUGIN_AUTH_READY', {
      requestId: messages[0][0].requestId, state: states[0], panelAnalysis: mode !== 'oldPlugin',
    })
    assert.equal(calls.length, mode === 'oldPlugin' ? 0 : 1)
    assert.equal(messages.length, mode === 'new' ? 2 : 1)
    assert.deepEqual(revoked, mode === 'oldServer' ? [7] : [])
    if (mode === 'new') {
      await send('PLUGIN_AUTH_CONNECTED', { state: states[0] })
      assert.equal(card.notice.value, CONFIRMED)
    }
  }
})
