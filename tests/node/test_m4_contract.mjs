import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {parse,compileStyle} from '../../web/node_modules/@vue/compiler-sfc/dist/compiler-sfc.esm-browser.js'
import {loadStaticMotionEntries,matchAnalysisMotions} from '../../web/src/utils/componentMotionRegistry.js'
const entry={videoId:69,analysisId:477,articleSha256:'a'.repeat(64),status:'published',title:'测试',components:[{componentId:'c',sha256:'b'.repeat(64)}],playerPath:'/component-motion/player.html?article=69&embed=1'}
let url
const original=globalThis.fetch
globalThis.fetch=async u=>{url=u;return {ok:true,json:async()=>({items:[entry,{...entry,playerPath:'https://example.invalid/evil'}]})}}
try {
 const entries=await loadStaticMotionEntries({videoId:69});assert.equal(url,'/api/videos/69/static-motions');assert.deepEqual(entries,[entry])
 assert.equal(matchAnalysisMotions({analysisId:477,articleSha256:entry.articleSha256,componentFingerprints:{c:'b'.repeat(64)}},entries).length,1)
 assert.equal(matchAnalysisMotions({analysisId:478,articleSha256:entry.articleSha256,componentFingerprints:{c:'b'.repeat(64)}},entries).length,0)
 globalThis.fetch=async()=>({ok:false});assert.deepEqual(await loadStaticMotionEntries({videoId:69}),[])
}finally{globalThis.fetch=original}
const {descriptor}=parse(readFileSync(new URL('../../web/src/components/MotionRequest.vue',import.meta.url),'utf8'))
const style=compileStyle({source:descriptor.styles[0].content,id:'m4',scoped:true});assert.deepEqual(style.errors,[])
assert.match(style.code,/button[^}]*:disabled[^}]*background:#e3e5e7/)
assert.match(descriptor.template.content,/<AccountRequestStatus v-if="!auth.accountActionsReady && !hasPlayable"/)
const accountStatus = readFileSync(new URL('../../web/src/components/AccountRequestStatus.vue', import.meta.url),'utf8')
assert.match(accountStatus,/accountServicePhase === 'closed'/)
assert.match(accountStatus,/重新检查账号状态/)
console.log('M4: data-backed static registry and disabled style contracts passed')
