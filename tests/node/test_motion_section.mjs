import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import vm from 'node:vm'
import {validMotionExtra} from '../../web/src/utils/motionPlayerProtocol.js'
const nonce='a'.repeat(32), good={cm:'jumpSection',nonce,section:'核验与完成'}
assert.equal(validMotionExtra(good),true)
for(const changes of [{nonce:'wrong'},{section:''},{section:'文'.repeat(61)},{section:'标题\n'},{section:12},{url:'https://evil.test'},{cm:'jumpURL'}])assert.equal(validMotionExtra({...good,...changes}),false)
// Exercise the real outer player validator, not a copied JS predicate.
const html=readFileSync(new URL('../../server/app/services/motion_player.html',import.meta.url),'utf8')
const start=html.indexOf('const finite='),end=html.indexOf("window.addEventListener('message'",start)
const context=vm.createContext({canJump:true,steps:2,currentStep:0,currentStart:0,currentEnd:2,duration:4,canTheme:true,canAccent:false})
vm.runInContext(html.slice(start,end)+';globalThis.check=valid',context)
assert.equal(context.check(good,true),true);assert.equal(context.check(good,false),false)
context.canJump=false;assert.equal(context.check(good,true),false);context.canJump=true
for(const changes of [{section:'x'.repeat(61)},{section:' x'},{section:'x\0'},{url:'javascript:evil()'}])assert.equal(context.check({...good,...changes},true),false)
assert.match(html,/event\.source===inner\.contentWindow/);assert.match(html,/event\.origin!=='null'/)
const host=readFileSync(new URL('../../web/src/components/analysis/DynamicMotionFrame.vue',import.meta.url),'utf8')
assert.match(host,/event\.source !== frame\.value\.contentWindow/);assert.match(host,/event\.data\?\.nonce !== nonce\.value/)
assert.match(host,/props\.active && pictureV2\.value && props\.allowSectionJump && props\.mode !== 'plugin'/)
const inbox=readFileSync(new URL('../../web/src/views/FeedbackAdminView.vue',import.meta.url),'utf8');assert.doesNotMatch(inbox,/v-html|localStorage|sessionStorage/)
console.log('sourceSection: exact protocol, child-only, host capability, nonce/source gate; inbox text-only')

// A late inbox response must not reopen a deliberately disconnected private inbox.
const inboxScript=inbox.split('<script setup>')[1].split('</script>')[0].replace(/^import .* from .*$/gm,'');
let completeInbox;
const sandbox={ref:value=>({value}),onBeforeUnmount(){},fetch:()=>new Promise(resolve=>completeInbox=resolve)};
const inboxContext=vm.createContext(sandbox);vm.runInContext(inboxScript,inboxContext);
const pendingInbox=vm.runInContext("token.value='synthetic';load()",inboxContext);
vm.runInContext('disconnect()',inboxContext);completeInbox({ok:true,json:async()=>({items:[{id:1,message:'private'}]})});await pendingInbox;
assert.equal(vm.runInContext('connected.value',inboxContext),false);assert.equal(vm.runInContext('items.value.length',inboxContext),0);
