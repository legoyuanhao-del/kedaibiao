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
function setupCard(query) {
  const calls = [], messages = [], clipboard = []
  const api = '/me/extension-authorizations'
  let rows = [], mount
  const listeners = new Map()
  const ctx = vm.createContext({
    computed, ref, clearCompletedPluginReturn, onMounted(fn) { mount = fn }, onUnmounted() {}, useRoute: () => ({ query }),
    window: { location: { origin: 'https://reader.example' }, addEventListener: (event, fn) => listeners.set(event, fn), postMessage: (...args) => messages.push(args) },
    navigator: { clipboard: { writeText: text => clipboard.push(text) } },
    get: async path => { assert.equal(path, api); return rows },
    post: async (path, body) => {
      assert.equal(path, api)
      calls.push(body.ttl_mode)
      const permanent = body.ttl_mode === 'permanent'
      const row = { id: 7, ttl_mode: body.ttl_mode, never_expires: permanent,
        expires_at: permanent ? '9999-12-31T23:59:59Z' : '2040-01-01T00:00:00Z' }
      rows = [row]
      return { ...row, token: 'fixture' }
    },
    del: async path => { assert.equal(path, api + '/7'); rows = [] },
  })
  const script = descriptor.scriptSetup.content.replace(/^import .*\n/gm, '')
  const card = vm.runInContext(script + '\n;({ttlMode,issued,createCode,copyCode,disconnect,connections,notice})', ctx)
  mount()
  return { card, calls, messages, clipboard, receive: listeners.get("message"), window: ctx.window }
}

test('旧版手动领取默认 30 天，只有显式点击才签发，折叠区可复制', async () => {
  const { card, calls, messages, clipboard } = setupCard({})
  assert.deepEqual(calls, [])
  await card.createCode()
  assert.deepEqual(calls, ['30d'])
  assert.deepEqual(messages, [])
  assert.match(descriptor.template.content, /<details v-if="issued" class="manual">/)
  assert.match(descriptor.template.content, /@click="copyCode"/)
  await card.copyCode()
  assert.deepEqual(clipboard, ['fixture'])
  await card.disconnect(7)
  assert.equal(card.issued.value, null)
  assert.equal(card.connections.value.length, 0)
})

test('插件确认页原址返回，长期授权只发往本页来源，非法 state 不带入消息', async () => {
  const target = '/me?tab=account&plugin_connect=1&state=nonce-1#plugin-connection'
  assert.equal(accountPageDestination(target), target)
  for (const state of ['nonce-1', '', ['ambiguous'], 'contains a space']) {
    const { card, calls, messages } = setupCard({ plugin_connect: '1', state })
    assert.deepEqual(messages, [])
    card.ttlMode.value = 'permanent'
    await card.createCode()
    assert.deepEqual(calls, ['permanent'])
    const expected = { source: 'KEDAIBIAO_WEB_AUTH', type: 'PLUGIN_AUTH_RESULT',
      token: 'fixture', expires_at: '9999-12-31T23:59:59Z', ttl_mode: 'permanent', never_expires: true }
    if (state === 'nonce-1') expected.state = state
    assert.deepEqual(JSON.parse(JSON.stringify(messages)), [[expected, 'https://reader.example']])
    assert.equal(card.connections.value.length, 1)
  }
})

test('网页只在签发后收到本页同一请求的成功回执才提示连接完成', async () => {
  const { card, receive, window } = setupCard({ plugin_connect: '1', state: 'pending' })
  const data = { source: 'KEDAIBIAO_EXTENSION', type: 'PLUGIN_AUTH_CONNECTED', state: 'pending' }
  const event = { source: window, origin: window.location.origin, data }
  receive(event)
  assert.equal(card.notice.value, '')
  await card.createCode()
  const issuedNotice = card.notice.value
  for (const bad of [{...event,source:{}}, {...event,origin:'https://example.test'}, {...event,data:{...data,state:'old'}}]) {
    receive(bad)
    assert.equal(card.notice.value, issuedNotice)
  }
  receive(event)
  assert.equal(card.notice.value, '插件已自动连接完成。')
})
