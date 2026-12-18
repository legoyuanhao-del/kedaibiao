// 使用真实store源码，验证关闭时连SDK初始化/会话探测都不发生。
import fs from 'node:fs'
import vm from 'node:vm'
import assert from 'node:assert/strict'
const ref = value => ({value})
const computed = get => ({get value(){return get()}})
let state = {public_accounts_enabled:false,login_available:false,message:'测试期间暂未开放注册和登录'}
let initializations=0, restores=0, meCalls=0
let readError = null
const context=vm.createContext({ref,computed,defineStore:(_,setup)=>setup,Date,
 authApi:{me:async()=>{meCalls++;return {id:8,email_verified:true}}},
 getAccountServiceStatus:async()=>{if(readError)throw readError;return state},
 initialiseAccountSdk:()=>{initializations++},restoreSession:async()=>{restores++;return true},
 verifiedAccountNotice:()=>'',sendVerificationEmail:async()=>({})})
vm.runInContext(fs.readFileSync('web/src/stores/auth.js','utf8').replace(/^import .*\n/gm,'').replace(/^export /gm,'')+'\nglobalThis.store=useAuthStore()',context)
const {store}=context
assert.equal(store.accountServicePhase.value, 'unknown')
assert.equal(store.accountsClosed.value, false)
assert.equal(store.accountActionsReady.value, false)
store.user.value={id:77}
const firstCheck = store.restore()
assert.equal(store.accountServicePhase.value, 'loading')
assert.equal(store.accountActionsReady.value, false)
assert.equal(await firstCheck,false)
assert.equal(store.user.value,null)
assert.equal(store.accountsClosed.value,true)
assert.equal(store.accountServicePhase.value,'closed')
assert.equal(initializations+restores+meCalls,0)
state={public_accounts_enabled:true,login_available:true}
assert.equal(await store.restore(),true)
assert.equal(store.user.value.id,8)
assert.equal(store.accountsClosed.value,false)
assert.equal(store.accountServicePhase.value,'open')
assert.equal(store.accountActionsReady.value,true)
assert.equal(initializations,1)
assert.equal(restores,1)
assert.equal(meCalls,1)
readError = new Error('网络暂时断开')
assert.equal(await store.restore(),false)
assert.equal(store.serviceStatus.value,null)
assert.equal(store.accountsClosed.value,false)
assert.equal(store.accountServicePhase.value,'error')
assert.equal(store.accountActionsReady.value,false)
readError = null
state={public_accounts_enabled:true,login_available:false,phone_available:false}
assert.equal(await store.restore(),false)
assert.equal(store.accountsClosed.value,false)
assert.equal(store.accountServicePhase.value,'error')
assert.equal(store.accountActionsReady.value,false)
assert.equal(initializations,1)
state={public_accounts_enabled:false,login_available:false}
assert.equal(await store.restore(),false)
assert.equal(store.user.value,null)
assert.equal(initializations,1)
assert.equal(restores,1)
const sdk=fs.readFileSync('web/src/auth/supertokens.js','utf8')
assert.ok(sdk.indexOf('export function initialiseAccountSdk()')<sdk.indexOf('ReactSuperTokens.init('))
const result={closedRestoreCallsSdk:false,oldIdentityCleared:true,explicitEnableRestores:true,disabledAgainClears:true}
console.log(JSON.stringify(result))
