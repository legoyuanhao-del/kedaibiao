// 账号状态管理真实源码：敏感操作后结束SDK会话，旧异步读取不能复活身份。
import fs from 'node:fs'
import vm from 'node:vm'
import assert from 'node:assert/strict'
const ref = value => ({ value })
const computed = getter => ({ get value() { return getter() } })
let releaseRestore, releaseLogout, logoutFailed = false, logoutCalls = 0
const authApi = {
  me: async () => ({ id: 7, email_verified: true }),
  logout: async () => { logoutCalls++; if (logoutFailed) throw new Error('退出超时，结果未知'); await new Promise(resolve => { releaseLogout = resolve }) },
}
const context = vm.createContext({ ref, computed, defineStore: (_, setup) => setup, authApi,
 initialiseAccountSdk: () => {},
 restoreSession: () => new Promise(resolve => { releaseRestore = resolve }),
 verifiedAccountNotice: (_, notice) => notice, getAccountServiceStatus: async () => ({ public_accounts_enabled: true, login_available: true }), sendVerificationEmail: async () => ({}), Date })
vm.runInContext(fs.readFileSync('web/src/stores/auth.js','utf8').replace(/^import .*\n/gm,'').replace(/^export /gm,'')+'\nglobalThis.store = useAuthStore();', context)
const store=context.store
store.user.value={id:7}
const oldRestore=store.restore()
await new Promise(resolve => setImmediate(resolve))
const cleanup=store.finishSecurityChange()
assert.equal(store.user.value,null)
assert.equal(logoutCalls,1)
releaseRestore(true)
await oldRestore
assert.equal(store.user.value,null,'安全变更后的旧restore不能恢复旧身份')
releaseLogout()
assert.equal(await cleanup,true)
logoutFailed=true
assert.equal(await store.finishSecurityChange(),false)
assert.match(store.error.value,/退出结果尚未确认/)
assert.equal(store.user.value,null)
console.log(JSON.stringify({oldRestoreInvalidated:true,officialLogoutAwaited:true,logoutUnknownPreserved:true}))
