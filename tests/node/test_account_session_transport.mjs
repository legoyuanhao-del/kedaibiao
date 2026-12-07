// 真实 SDK 初始化与 Session 包装，网络传输由可取消的替身承担。
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import vm from 'node:vm'
import { boundedRecipes, reportAuthRequest } from '../../web/src/auth/officialRequest.js'
import { zh } from '../../web/src/auth/zh.js'
import { SITE_NAME } from '../../web/src/config/brand.js'

const require = createRequire(new URL('../../web/package.json', import.meta.url))
globalThis.window = {
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  location: { origin: 'http://127.0.0.1', hostname: '127.0.0.1', port: '80', protocol: 'http:', href: 'http://127.0.0.1/' },
}
const ReactSuperTokens = require('supertokens-auth-react').default
const ReactEmailPassword = require('supertokens-auth-react/recipe/emailpassword').default
const ReactEmailVerification = require('supertokens-auth-react/recipe/emailverification').default
const ReactSession = require('supertokens-auth-react/recipe/session').default
const Session = require('supertokens-web-js/recipe/session').default
const Website = require('supertokens-website').default

let sessionConfig
let pending = true
let changes = 0
const signals = []
Website.init = config => { sessionConfig = config }

async function transport(action) {
  const { requestInit } = await sessionConfig.preAPIHook({
    action, url: 'http://127.0.0.1/api/auth/' + action, requestInit: { method: 'POST' }, userContext: {},
  })
  const { signal } = requestInit
  assert.ok(signal instanceof AbortSignal)
  signals.push(signal)
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { changes++; resolve(true) }, pending ? 100 : 1)
    signal.addEventListener('abort', () => {
      clearTimeout(timer)
      reject(Object.assign(new Error('test transport cancelled'), { name: 'AbortError' }))
    }, { once: true })
  })
}

Website.signOut = () => transport('SIGN_OUT')
Website.doesSessionExist = () => transport('READ_SESSION')
const timeout = ms => Math.min(ms, 25)
const context = vm.createContext({
  ReactSuperTokens, ReactEmailPassword, ReactEmailVerification, ReactSession, Session,
  boundedRecipes, reportAuthRequest, zh, SITE_NAME, window: globalThis.window,
  AbortController, AbortSignal: { timeout: ms => AbortSignal.timeout(timeout(ms)) },
  setTimeout: (fn, ms) => setTimeout(fn, timeout(ms)), clearTimeout,
})
const source = name => readFileSync(new URL('../../web/src/auth/' + name, import.meta.url), 'utf8')
  .replace(/^import .*\n/gm, '').replace(/^export /gm, '')
vm.runInContext(source('request.js'), context)
vm.runInContext(source('supertokens.js') + '\nglobalThis.subject={initialiseAccountSdk,signOut,restoreSession};', context)
const { initialiseAccountSdk, signOut, restoreSession } = context.subject
initialiseAccountSdk()
await assert.rejects(restoreSession(), /超时/)
await assert.rejects(signOut(), { name: 'AbortError' })
assert.equal(signals.length, 2)
assert.ok(signals.every(signal => signal.aborted))
await new Promise(resolve => setTimeout(resolve, 110))
assert.equal(changes, 0, '被取消的迟到响应不能修改会话')
pending = false
assert.equal(await restoreSession(), true)
await signOut()
assert.equal(changes, 2)
console.log('PASS 会话读取与退出信号传至 SDK、超时取消、迟到响应未覆盖会话、正常调用成功')
