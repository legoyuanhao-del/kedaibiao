import { withSettings } from './fixtures/extension-scripts.mjs'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'
import { webcrypto } from 'node:crypto'

const here = new URL('../../extension/', import.meta.url)
const read = (name) => readFile(new URL(name, here), 'utf8')
const [background, content, options, manifestText] = await Promise.all([
  read('background.js'),
  read('content.js'),
  read('options.js'),
  read('manifest.json'),
])

// 与后台相同的短会话判定。覆盖正常、过期、缺失三种结构状态。
function isActiveToken(token, expiresAt, now) {
  return Boolean(token && Number.isFinite(Number(expiresAt)) && Number(expiresAt) > now)
}

const now = 1_700_000_000_000
assert.equal(isActiveToken('token', now + 1, now), true)
assert.equal(isActiveToken('token', now, now), false)
assert.equal(isActiveToken('token', 0, now), false)
assert.equal(isActiveToken('', now + 1, now), false)

assert.doesNotMatch(background, /SERVER_TOKEN_TTL_MS/)
assert.match(background, /type === "SERVER_AUTH_CALLBACK"/)
assert.doesNotMatch(background, /SERVER_AUTH_LOGIN/)
assert.match(background, /type === "SERVER_AUTH_LOGOUT"/)
assert.match(background, /认证只能由显式授权动作发起/)
assert.match(background, /res\.status === 401\)[\s\S]{0,120}clearStoredServerSession/)
assert.match(background, /chrome\.storage\.local\.remove\("serverPassword"\)/)
assert.doesNotMatch(background, /loginAndGetToken|自动登录失败|重新登录一次|重试请求/)

for (const [name, source] of [['options.js', options], ['content.js', content]]) {
  assert.match(source, /SERVER_AUTH_BEGIN_WEB_CONNECT/)
  assert.doesNotMatch(source, /SERVER_AUTH_LOGIN/)
  assert.match(source, /SERVER_AUTH_LOGOUT/)
  assert.doesNotMatch(source, /serverPassword\s*:/, `${name} 不得写入 serverPassword`)
  assert.doesNotMatch(source, /storage\.local\.get\([^)]*serverPassword/, `${name} 不得读取 serverPassword`)
}

assert.equal(JSON.parse(manifestText).version, '0.1.60')

// 行为验收：在隔离的 Chrome storage/fetch 替身中跑 background，验证显式登录、401 清理
// 与过期令牌不携带 Authorization。这里不请求真实服务器，也不会接触任何账号密码。
const storage = { serverPassword: 'legacy-password' }
let messageListener
let fetchImpl = async () => { throw new Error('未设置 fetch 替身') }
const chrome = {
  storage: {
    local: {
      async get(defaults = {}) {
        if (typeof defaults === 'string') return { [defaults]: storage[defaults] }
        if (Array.isArray(defaults)) return Object.fromEntries(defaults.map((key) => [key, storage[key]]))
        return Object.fromEntries(Object.entries(defaults).map(([key, value]) => [key, storage[key] ?? value]))
      },
      async set(values) { Object.assign(storage, values) },
      async remove(keys) { for (const key of (Array.isArray(keys) ? keys : [keys])) delete storage[key] },
    },
  },
  runtime: { onMessage: { addListener(listener) { messageListener = listener } } },
  tabs: { async create() {} },
  permissions: { async contains() { return true } },
}
vm.runInNewContext(withSettings(background), { chrome, fetch: (...args) => fetchImpl(...args), console, URL, Date, Promise, crypto: webcrypto })
await Promise.resolve()

function dispatch(message, sender = {}) {
  return new Promise((resolve) => {
    assert.equal(messageListener(message, sender, resolve), true)
  })
}

fetchImpl = async (url, options) => {
  assert.equal(url, 'https://kedaibiao.legogogogo.cn/api/me')
  assert.equal(options.headers.Authorization, 'Bearer one-time-extension-code')
  return { ok: true, json: async () => ({ id: 1, email: 'demo@example.com', extension_authorization: { kind: 'extension', expires_at: new Date(Date.now() + 1000000).toISOString(), scopes: ['extension:read','extension:write'] } }) }
}
await dispatch({ type: 'SERVER_AUTH_BEGIN_WEB_CONNECT' })
const login = await dispatch({ type: 'SERVER_AUTH_CALLBACK', token: 'one-time-extension-code', state: storage.pendingWebConnect.state }, { url: 'https://kedaibiao.legogogogo.cn/me', frameId: 0 })
assert.equal(login.ok, true)
assert.equal(storage.serverToken, 'one-time-extension-code')
assert.ok(storage.serverTokenExpiresAt > Date.now())
assert.equal(storage.serverPassword, undefined)

let fetchCount = 0
fetchImpl = async (_url, options) => {
  fetchCount += 1
  assert.equal(options.headers.Authorization, 'Bearer one-time-extension-code')
  return { status: 401, ok: false, statusText: 'Unauthorized', text: async () => JSON.stringify({ detail: 'expired' }) }
}
const unauthorized = await dispatch({ type: 'SERVER_FETCH', url: 'https://kedaibiao.legogogogo.cn/api/private' })
assert.equal(unauthorized.status, 401)
assert.equal(fetchCount, 1, '401 不得自动重登或重试')
assert.equal(storage.serverToken, undefined)
assert.equal(storage.serverTokenExpiresAt, undefined)

storage.serverToken = 'already-expired'
storage.serverTokenExpiresAt = Date.now() - 1
fetchImpl = async (_url, options) => {
  assert.equal(options.headers.Authorization, undefined, '过期令牌不得随请求发送')
  return { status: 200, ok: true, text: async () => '{}' }
}
const expired = await dispatch({ type: 'SERVER_FETCH', url: 'https://kedaibiao.legogogogo.cn/api/public' })
assert.equal(expired.ok, true)
assert.equal(storage.serverToken, undefined)

const rejectedAuthFetch = await dispatch({ type: 'SERVER_FETCH', url: 'https://kedaibiao.legogogogo.cn/api/auth/login' })
assert.equal(rejectedAuthFetch.ok, false)
assert.match(rejectedAuthFetch.error, /显式授权/)

console.log('auth-storage-security PASS: 密码不持久化，令牌短期且 401 只清理不重登')
