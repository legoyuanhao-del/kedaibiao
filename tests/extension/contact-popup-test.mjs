import { withSettings } from './fixtures/extension-scripts.mjs'
import assert from 'node:assert/strict'
import vm from 'node:vm'
import {readFileSync} from 'node:fs'
const read=p=>readFileSync(new URL('../../extension/'+p,import.meta.url),'utf8')
let listener,calls=[]
const ctx=vm.createContext({URL,Date,console,AbortSignal,chrome:{runtime:{onMessage:{addListener:f=>listener=f}},storage:{local:{async get(v){return {...v,serverToken:'must-not-send',serverTokenExpiresAt:Date.now()+1e6,serverAuthorizationKind:'extension'}},async remove(){}}}},fetch:async(url,init)=>{calls.push({url,init});return{ok:true,json:async()=>({id:7,public_accounts_enabled:false,contact_email:''})}}})
vm.runInContext(withSettings(read('background.js')),ctx)
const send=m=>new Promise(resolve=>listener(m,{},resolve))
await send({type:'PUBLIC_STATUS'});await send({type:'SEND_FEEDBACK',url:'https://evil.test',payload:{message:'建议',contact:'',source:'web',token:'private',video_key:'BV1MKbY6JECF_p1',website:''}})
assert.deepEqual(calls.map(c=>c.url),['https://kedaibiao.legogogogo.cn/api/auth-status','https://kedaibiao.legogogogo.cn/api/feedback'])
assert.ok(calls.every(c=>c.init.credentials==='omit'&&!c.init.headers.Authorization))
assert.deepEqual(JSON.parse(calls[1].init.body),{message:'建议',contact:'',source:'extension',video_key:'BV1MKbY6JECF_p1',website:''})
const html=read('options.html'),script=read('options.js'),content=read('content.js')
assert.equal((html.match(/data-pane=/g)||[]).length,3);assert.equal((html.match(/data-tab=/g)||[]).length,3)
assert.doesNotMatch(html,/defaultModeSave|保存默认显示/)
assert.match(script,/addEventListener\("change"/);assert.match(script,/publicAccountsEnabled !== true/)
assert.match(script,/tabs\.query\(\{ active: true, currentWindow: true \}\)/)
assert.match(script,/video_key: document\.querySelector\("#feedbackVideo"\)\.checked \? feedbackVideoKey : ""/)
const menu=content.slice(content.indexOf('<details class="blih-menu">'),content.indexOf('</div></details>',content.indexOf('<details class="blih-menu">')))
assert.doesNotMatch(menu,/privacy\.html|support\.html/);assert.match(menu,/联系作者/)
assert.match(content,/blih-disclosure[\s\S]*privacy\.html[\s\S]*support\.html/)
console.log('0.1.54 anonymous fixed API, opt-in BV, 3 panes, autosave, closed gate, clean menu PASS')
