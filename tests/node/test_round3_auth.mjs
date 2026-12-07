// 不创建账号、不访问网络：用实际前端包装捕捉身份服务无限等待。
import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
const callbacks = []
const pending = () => new Promise(() => {})
const sdk = { init: () => ({}), signIn: pending, signUp: pending, signOut: pending, doesSessionExist: pending, sendPasswordResetEmail: pending, submitNewPassword: pending, verifyEmail: pending, sendVerificationEmail: pending }
const context = vm.createContext({ console, AbortController, AbortSignal, Response, window: { location: { origin: 'http://127.0.0.1' } }, ReactEmailPassword: sdk, ReactEmailVerification: sdk, EmailPassword: sdk, EmailVerification: sdk, Session: sdk, setTimeout: (fn, ms) => setTimeout(fn, Math.min(ms, 30)), clearTimeout, fetch: pending })
vm.runInContext(fs.readFileSync('web/src/auth/request.js', 'utf8').replace(/^export /gm, ''), context)
vm.runInContext(fs.readFileSync('web/src/auth/supertokens.js', 'utf8').replace(/^import .*\n/gm, '').replace(/^export /gm, '') + '\nglobalThis.subject={signUp,signIn,sendVerificationEmail,sendResetEmail,verifyEmail,restoreSession};', context)
for (const name of Object.keys(context.subject)) {
 const result = await Promise.race([context.subject[name]('round3-qa@preview.example','RandomTest123').then(() => 'success', e => e.message), new Promise(resolve => setTimeout(() => resolve('still waiting'), 200))])
 assert.match(result, /超时/, `${name}: 身份服务无响应时仍无限等待: ${result}`)
 callbacks.push(name)
}
console.log(`PASS ${callbacks.length}个实际账号调用在无响应时有界结束`)

// 实际store的服务状态和部分成功处理；不伪造生产验收。
const require = (await import('node:module')).createRequire(new URL('../../web/package.json', import.meta.url))
const vue = require('vue')
let state = { login_available: true, registration_available: false, email_available: false, message: '邮件尚未配置' }, registerCalls = 0, sendCalls = 0
const user = { id: 1, email_verified: true }
let mailError = null
const api = { me: async () => user, login: async () => ({ status: 'OK' }), register: async () => { registerCalls++;return {status:'OK'} }, logout: async()=>{} }
const storeContext=vm.createContext({ref:vue.ref,computed:vue.computed,defineStore:(_,setup)=>setup,authApi:api,initialiseAccountSdk:()=>{},verifiedAccountNotice:()=>'',restoreSession:async()=>true,sendVerificationEmail:async()=>{sendCalls++;if(mailError)throw mailError;return {status:'OK'}},getAccountServiceStatus:async()=>state,Date})
vm.runInContext(fs.readFileSync('web/src/stores/auth.js','utf8').replace(/^import .*\n/gm,'').replace(/^export /gm,'')+'\nglobalThis.makeStore=useAuthStore;',storeContext)
const a=storeContext.makeStore();assert.equal(await a.login('x','pw'),true);assert.equal(a.user.value.id,1);assert.equal(registerCalls,0)
assert.equal(await a.login('x','pw',true),false);assert.equal(registerCalls,0);assert.equal(sendCalls,0)
state={login_available:false,registration_available:false,email_available:false,message:'账号服务暂不可用'};assert.equal(await a.login('x','pw'),false);assert.match(a.error.value,/暂不可用/);assert.equal(a.loading.value,false)
state={login_available:true,registration_available:true,email_available:true};mailError=new Error('邮件服务未接受');const b=storeContext.makeStore();assert.equal(await b.login('x','pw',true),true);assert.equal(b.user.value.id,1);assert.match(b.error.value,/未接受/);assert.doesNotMatch(b.notice.value,/已交给/);assert.equal(b.loading.value,false)
mailError=null;const c=storeContext.makeStore();assert.equal(await c.resendVerification(),true);const sent=sendCalls;assert.equal(await c.resendVerification(),false);assert.equal(sendCalls,sent);assert.match(c.notice.value,/交给邮件服务/)
console.log('PASS 实际store：未配置邮件仍可登录、拒绝虚假注册、服务故障可重试、部分成功不丢反馈、重发节流')

api.logout=async()=>{throw new Error('服务超时')};const d=storeContext.makeStore();d.user.value=user;assert.equal(await d.logout(),false);assert.equal(d.user.value.id,1);assert.match(d.error.value,/退出结果尚未确认/)
api.logout=async()=>{};let resolveMe;api.me=()=>new Promise(resolve=>{resolveMe=resolve});const e=storeContext.makeStore();e.user.value=user;const restoring=e.restore();await new Promise(resolve=>setImmediate(resolve));assert(resolveMe);assert.equal(await e.logout(),true);resolveMe(user);await restoring;assert.equal(e.user.value,null,'迟到restore不能覆盖确认退出')
console.log('PASS store退出失败保留未知状态并提示；迟到restore不重新伪装登录')
