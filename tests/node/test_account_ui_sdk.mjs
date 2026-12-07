// 真实auth-react→web-js recipe链，替换最底层网络，不连接用户身份服务。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import vm from 'node:vm'
import assert from 'node:assert/strict'
import { boundedRecipes, reportAuthRequest } from '../../web/src/auth/officialRequest.js'
import { usernameError } from '../../web/src/auth/username.js'
import { accountDestination, accountPageDestination } from '../../web/src/auth/navigation.js'
import { zh } from '../../web/src/auth/zh.js'
import { SITE_NAME } from '../../web/src/config/brand.js'
const require = createRequire(new URL('../../web/package.json', import.meta.url))
globalThis.window={localStorage:{getItem:()=>null,setItem:()=>{},removeItem:()=>{}},location:{origin:'http://127.0.0.1',hostname:'127.0.0.1',port:'80',protocol:'http:',href:'http://127.0.0.1/auth'}}
const ReactSuperTokens=require('supertokens-auth-react').default, ReactEmailPassword=require('supertokens-auth-react/recipe/emailpassword').default, ReactEmailVerification=require('supertokens-auth-react/recipe/emailverification').default, ReactSession=require('supertokens-auth-react/recipe/session').default
const EmailPassword=require('supertokens-web-js/recipe/emailpassword').default, EmailVerification=require('supertokens-web-js/recipe/emailverification').default, Session=require('supertokens-web-js/recipe/session').default, Website=require('supertokens-website').default
let sessionConfig
Website.init = config => {sessionConfig=config}
let sessionChecks=0
Website.doesSessionExist=async()=>{sessionChecks++;return false}
Website.attemptRefreshingSession=async()=>{throw new Error('不应强制刷新刚登录的新会话')}
Website.getAccessTokenPayloadSecurely=async()=>({})
Website.validateClaims=async()=>[]
let mode='ok',calls=[]
globalThis.fetch=async (url, request={})=> {
 calls.push({url,signal:request.signal,body:request.body})
 if(mode==='pending') return new Promise((resolve,reject)=>{ request.signal.addEventListener('abort',()=>reject(Object.assign(new Error('cancelled'),{name:'AbortError'})),{once:true}) })
 return new Response(JSON.stringify({status:url.includes('signin')?'WRONG_CREDENTIALS_ERROR':url.includes('signup')?'FIELD_ERROR':url.includes('verify')?'EMAIL_VERIFICATION_INVALID_TOKEN_ERROR':'OK'}),{status:200,headers:{'content-type':'application/json'}})
}
// Import时真实SDK包装已载入；保留SDK取消行为。
const requestSource=fs.readFileSync('web/src/auth/request.js','utf8').replace(/^export /gm,'')
const context=vm.createContext({ReactSuperTokens,ReactEmailPassword,ReactEmailVerification,ReactSession,EmailPassword,EmailVerification,Session,Website,boundedRecipes,reportAuthRequest,usernameError,accountDestination,accountPageDestination,zh,SITE_NAME,window:globalThis.window,fetch:globalThis.fetch,AbortController,AbortSignal,Response,console,setTimeout,clearTimeout})
vm.runInContext(requestSource,context)
vm.runInContext(fs.readFileSync('web/src/auth/supertokens.js','utf8').replace(/^import .*\n/gm,'').replace(/^export /gm,'')+'\nglobalThis.subject={initialiseAccountSdk,signOut,restoreSession};',context)
context.subject.initialiseAccountSdk()
assert.ok(sessionConfig.preAPIHook)
assert.equal(await context.subject.restoreSession(),false)
assert.ok(sessionChecks>0)
assert.equal((await ReactEmailPassword.signIn({formFields:[{id:'email',value:'username_01'},{id:'password',value:'test12345'}]})).status,'WRONG_CREDENTIALS_ERROR')
assert.equal(JSON.parse(calls[0].body).formFields[0].value,'username_01')
assert.ok(calls[0].signal instanceof AbortSignal)
await ReactEmailPassword.sendPasswordResetEmail({formFields:[{id:'email',value:'test@example.com'}]})
assert.ok(calls.at(-1).signal instanceof AbortSignal)
await ReactEmailPassword.signUp({formFields:[{id:'email',value:'new@example.com'},{id:'password',value:'test12345'},{id:'username',value:'new_user'}]})
assert.ok(calls.at(-1).signal instanceof AbortSignal)
await ReactEmailVerification.verifyEmail({token:'synthetic-invalid-token'})
assert.ok(calls.at(-1).signal instanceof AbortSignal)
mode='pending'
await assert.rejects(ReactEmailPassword.sendPasswordResetEmail({formFields:[{id:'email',value:'test@example.com'}]}),/超时/)
assert.ok(calls.at(-1).signal.aborted)
console.log(JSON.stringify({actualReactWebSDK:'通过',usernameCarriedInEmailField:true,resetSignal:true,sessionInitHook:true,transportCalls:calls.length}))
