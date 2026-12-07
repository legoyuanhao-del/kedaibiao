import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import { validateMotionPresentation, staticMotionArticle, confirmedPresentationStep, presentationMatchesMetadata } from '../../web/src/utils/motionPresentation.js'
import { dynamicMotionCandidates, matchDynamicMotions, invalidDeclaredContentForm } from '../../web/src/utils/componentMotionRegistry.js'
const h = 'a'.repeat(64)
const entry = {analysisId:1,articleSha256:h,components:[{componentId:'c1',sha256:h}]}
const presentation = {schema:'motion-presentation/v1',binding:structuredClone(entry),title:'作品',capabilities:{inspect:true,theme:true,accent:false},steps:[{id:'one',title:'第一步',text:'第一段',sourceQuote:'原文',fieldPaths:['structure.components[0]'],start:0,boundaryEnd:5,motionEnd:3,timeSource:'authored'},{id:'two',title:'第二步',text:'第二段',sourceQuote:'另一段原文',fieldPaths:['structure.components[0]'],start:5,boundaryEnd:10,motionEnd:9,timeSource:'timeline'}]}
assert.ok(validateMotionPresentation(presentation,entry))
assert.equal(validateMotionPresentation(presentation,{...entry,analysisId:2}),null)
assert.equal(validateMotionPresentation(presentation,{...entry,articleSha256:'b'.repeat(64)}),null)
assert.equal(validateMotionPresentation(presentation,{...entry,components:[{componentId:'c2',sha256:h}]}),null)
for (const mutate of [p=>p.steps[1].id='one',p=>p.steps[0].motionEnd=Infinity,p=>p.steps[0].timeSource='guessed',p=>p.steps[0].fieldPaths=[],p=>p.steps[0].text='',p=>p.steps[0].motionEnd=6]) {
  const p=structuredClone(presentation);mutate(p);assert.equal(validateMotionPresentation(p,entry),null)
}
let metadata={steps:2,step:0,stepStart:0,stepEnd:5,duration:10}
let state={step:0,start:0,boundaryEnd:5,motionEnd:3,timeSource:'authored'}
assert.equal(confirmedPresentationStep(presentation,metadata,state,false).text,'第一段')
assert.equal(confirmedPresentationStep(presentation,metadata,state,true),null)
metadata={...metadata,step:1,stepStart:5,stepEnd:10}
assert.equal(confirmedPresentationStep(presentation,metadata,state,false),null)
state={step:1,start:5,boundaryEnd:10,motionEnd:9,timeSource:'timeline'}
assert.equal(confirmedPresentationStep(presentation,metadata,state,false).text,'第二段')
assert.equal(confirmedPresentationStep(null,metadata,state,false),null)
assert.equal(presentationMatchesMetadata(presentation,{...metadata,steps:3}),false)
// Real legacy API responses include presentation:null after the nullable column
// migration. Absence is compatible; a supplied invalid object is not.
const artifactId='06f69441-624b-48da-aca7-0e94b5fe1687'
const legacy={...entry,artifactId,title:'旧成品',transport:'isolated',playerPath:`/api/motion-player/${artifactId}`,packageSha256:h}
for(const optional of [{},{presentation:null},{presentation:structuredClone(presentation)}]) assert.equal(dynamicMotionCandidates([{...legacy,...optional}],1).length,1)
for(const invalid of [{},[],false,0,'',{...presentation,binding:{...entry,analysisId:2}}]) assert.equal(dynamicMotionCandidates([{...legacy,presentation:invalid}],1).length,0)
const legacyNull={...legacy,presentation:null}
const binding={analysisId:1,articleSha256:h,componentFingerprints:{c1:h}}
assert.equal(matchDynamicMotions([legacyNull],binding).length,1)
assert.equal(matchDynamicMotions([legacyNull],{...binding,analysisId:2}).length,0)
assert.equal(matchDynamicMotions([legacyNull],{...binding,articleSha256:'b'.repeat(64)}).length,0)
assert.equal(matchDynamicMotions([legacyNull],{...binding,componentFingerprints:{c1:'b'.repeat(64)}}).length,0)
assert.equal(dynamicMotionCandidates([{...legacyNull,playerPath:'https://example.invalid/player'}],1).length,0)
assert.equal(dynamicMotionCandidates([{...legacyNull,packageSha256:'invalid'}],1).length,0)
const contract=JSON.parse(readFileSync(new URL('../../server/app/services/motion_content_framework.json',import.meta.url)))
const stable=o=>o&&typeof o==='object'?Array.isArray(o)?o.map(stable):Object.fromEntries(Object.keys(o).sort().map(k=>[k,stable(o[k])])):o
const frameworkSha256=createHash('sha256').update(JSON.stringify(stable(contract))).digest('hex')
const contentForm={schema:'motion-content-form/v1',framework:'motion-picture-form/v1',frameworkSha256,slotsPath:'assets/content-slots.json',slotsSha256:h}
const formItem={...legacy,presentation,contentForm}
assert.deepEqual(dynamicMotionCandidates([formItem],1)[0].contentForm,contentForm)
for(const invalid of [null,{},false,{...contentForm,frameworkSha256:h},{...contentForm,slotsPath:'../x'},{...contentForm,schema:'motion-content-form/candidate-1'}])assert.equal(dynamicMotionCandidates([{...formItem,contentForm:invalid}],1).length,0)
assert.equal(dynamicMotionCandidates([{...formItem,presentation:null}],1).length,0)
assert.equal(invalidDeclaredContentForm([{...formItem,contentForm:{}}],1,h),true)
assert.equal(invalidDeclaredContentForm([{...formItem,contentForm:{}}],2,h),false)
assert.equal(invalidDeclaredContentForm([legacyNull],1,h),false)
assert.equal(matchDynamicMotions([formItem],{...binding,articleSha256:'b'.repeat(64)}).length,0)
assert.equal(staticMotionArticle({playerPath:'/component-motion/player.html?article=69&embed=1'}),'69')
assert.equal(staticMotionArticle({playerPath:'/component-motion/standard-player.html?article=258&embed=1'}),'258')
for(const path of ['https://evil.test/player.html','/component-motion/standard-player.html?article=69&embed=1','/component-motion/player.html?article=69&embed=1&url=evil']) assert.equal(staticMotionArticle({playerPath:path}),null)
const host=readFileSync(new URL('../../web/src/components/analysis/DynamicMotionFrame.vue',import.meta.url),'utf8')
const embed=readFileSync(new URL('../../web/src/components/analysis/MotionEmbed.vue',import.meta.url),'utf8')
assert.ok(host.includes('@click="changeStep(index)"'))
assert.equal(embed.includes('<iframe'),false)
assert.ok(host.includes('event.data?.nonce !== nonce.value'))
assert.ok(host.includes('presentationEpoch++; presentationAbort?.abort()'))
console.log('J28 host: binding, malformed input, step jump, pending, switch clearing, static whitelist and single host checks passed')
