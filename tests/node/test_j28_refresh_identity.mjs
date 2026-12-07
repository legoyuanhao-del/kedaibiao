// The actual SFC watcher receives newly normalised API records on poll/focus.
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'
import * as presentationTools from '../../web/src/utils/motionPresentation.js'
const require = createRequire(new URL('../../web/package.json', import.meta.url))
const { reactive, watch } = require('vue')
const sha = 'a'.repeat(64)
const entry = {
  artifactId:'00000000-0000-4000-8000-000000000258',
  playerPath:'/api/motion-player/00000000-0000-4000-8000-000000000258',transport:'isolated',
  analysisId:266,articleSha256:sha,packageSha256:'b'.repeat(64),components:[{componentId:'one',sha256:sha}],
}
entry.presentation={schema:'motion-presentation/v1',binding:{analysisId:entry.analysisId,articleSha256:sha,components:structuredClone(entry.components)},title:'作品',capabilities:{inspect:true,theme:false,accent:false},steps:[{id:'first',title:'第一步',text:'原说明',sourceQuote:'原文',fieldPaths:['analyses[0].content_markdown'],start:0,boundaryEnd:5,motionEnd:3,timeSource:'authored'}]}
const props = reactive({entry:structuredClone(entry),sourceKey:'same-source'})
let resetCount=0
const source=readFileSync(new URL('../../web/src/components/analysis/DynamicMotionFrame.vue',import.meta.url),'utf8')
const watcher=source.split('\n').find(line=>line.startsWith('watch(')&&line.includes('props.entry'))
assert.ok(watcher,'exercise the actual component watcher, not a replacement predicate')
const stop=vm.runInNewContext(watcher,{props,watch,reset:()=>{resetCount++},...presentationTools})
assert.equal(resetCount,1)
props.entry=structuredClone(entry)
assert.equal(resetCount,1,'identical poll response must preserve step, nonce and camera')
props.entry=JSON.parse(JSON.stringify(entry))
assert.equal(resetCount,1,'identical focus response must preserve the mounted scene')
// Payload key order and non-content timestamps do not define a new work.
props.entry={...structuredClone(entry),presentation:Object.fromEntries(Object.entries(entry.presentation).reverse()),publishedAt:123}
assert.equal(resetCount,1)
for(const mutate of [
  e=>{e.presentation.steps[0].text='真实更新后的文字'},
  e=>{e.presentation.steps[0].motionEnd=4},
  e=>{e.presentation.capabilities.inspect=false},
  e=>{e.packageSha256='c'.repeat(64)},
  e=>{e.artifactId='00000000-0000-4000-8000-000000000259';e.playerPath='/api/motion-player/'+e.artifactId},
  e=>{e.components[0].sha256='d'.repeat(64);e.presentation.binding.components[0].sha256='d'.repeat(64)},
  e=>{e.articleSha256='e'.repeat(64);e.presentation.binding.articleSha256='e'.repeat(64)},
]){
  props.entry=structuredClone(entry);const count=resetCount
  const changed=structuredClone(entry);mutate(changed);props.entry=changed
  assert.equal(resetCount,count+1,'real content/work changes must reset and load the new version')
}
const before=resetCount;props.sourceKey='different-source';assert.equal(resetCount,before+1)
stop()
console.log('J28 refresh identity: poll/focus copies preserved; real source/work/text/timing/capability updates reset')
