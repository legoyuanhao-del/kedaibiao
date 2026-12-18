import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'
const require=createRequire(new URL('../../web/package.json',import.meta.url))
const {ref,reactive,computed}=require('vue')
const source=readFileSync(new URL('../../web/src/components/MotionRequest.vue',import.meta.url),'utf8')
const declarations=source.split('\n').filter(line=>/^const (names|canApply|statusText|requestReason) = /.test(line)).join('\n')
const props=reactive({hasPlayable:true}),auth=reactive({accountsClosed:true,isLoggedIn:false, accountActionsReady:false})
const state=ref({status:'unavailable',binding:null,reason:'当前没有可制作的正式专题或有效结构组件',canApply:true,quote_key:'q',quote:{amount:10}})
const ops=ref({motion_requests_enabled:true});const scope={props,auth,state,computed,ops,error:ref('')};vm.runInNewContext(declarations+'\nresult={canApply,statusText,requestReason}',scope)
assert.equal(scope.result.statusText.value,'可播放')
assert.equal(scope.result.requestReason.value,'')
assert.equal(scope.result.canApply.value,false)
props.hasPlayable=false
assert.equal(scope.result.statusText.value,'申请暂未开放')
assert.equal(scope.result.requestReason.value,'')
auth.accountsClosed=false;auth.isLoggedIn=true
assert.notEqual(scope.result.statusText.value,'申请暂未开放','账号未知不冒充明确关闭')
assert.equal(scope.result.canApply.value,false,'未确认的账号状态不能申请')
auth.accountActionsReady=true
assert.equal(scope.result.statusText.value,'暂不适合申请')
assert.equal(scope.result.requestReason.value,state.value.reason)
assert.equal(scope.result.canApply.value,true)
props.hasPlayable=true
assert.equal(scope.result.canApply.value,false,'confirmed current work cannot prompt duplicate application')
state.value={...state.value,status:'producing',binding:{analysisId:1}}
props.hasPlayable=false;auth.accountsClosed=true;auth.accountActionsReady=false
assert.equal(scope.result.statusText.value,'制作中','real existing task remains readable')
console.log('J28 request display: confirmed playback, closed mode, unknown source and real task branches passed')

ops.value.motion_requests_enabled=false;auth.accountsClosed=false;auth.accountActionsReady=true;props.hasPlayable=false;assert.equal(scope.result.canApply.value,false);
