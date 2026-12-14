import {parseVideoKey} from '../../web/src/utils/videoLinks.js'
import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import * as vue from '../../web/node_modules/vue/index.mjs'
import {isNonKnowledge} from '../../web/src/utils/videoClassification.js'
const sfc=readFileSync(new URL('../../web/src/views/VideoDetailView.vue',import.meta.url),'utf8')

test('M3 详情离页守卫实际驱动 composable，不会用作者 mid 请求视频',async()=>{
  const line=sfc.split('\n').find(x=>x.startsWith('const videoKey = computed('))
  const route=vue.reactive({name:'VideoDetail',params:{key:'17'}})
  const key=new Function('computed','route',line+';return videoKey')(vue.computed,route)
  const src=readFileSync(new URL('../../web/src/composables/useVideoDetail.js',import.meta.url),'utf8')
    .replace(/^import .*\n/gm,'').replace('export const TABS','const TABS').replace('export function useVideoDetail','function useVideoDetail')
  const calls=[];const get=async key=>{calls.push(key);return {video:{id:17},analyses:[]}}
  const useDetail=new Function('reactive','ref','computed','watch','getVideo','getVideoByBvid','currentOfficialAnalysis','classificationIsNonKnowledge','parseVideoKey',src+';return useVideoDetail')(vue.reactive,vue.ref,vue.computed,vue.watch,get,get,()=>null,isNonKnowledge,parseVideoKey)
  const scope=vue.effectScope();const detail=scope.run(()=>useDetail(key))
  await detail.refresh();const count=calls.length;assert.ok(count>0)
  route.name='CreatorHome';route.params.key='99003';await vue.nextTick();await detail.refresh()
  assert.equal(key.value,null);assert.equal(calls.length,count);assert.ok(!calls.includes('99003'));scope.stop()
})

test('M3 短栏高度不会用自身底边循环缩短，窄屏移除内联高度',()=>{
  const fn=sfc.slice(sfc.indexOf('function measureTools()'),sfc.indexOf('function scheduleToolsMeasure()'))
  let narrow=false
  const tools={isConnected:true,style:{removeProperty(k){delete this.maxHeight}},getBoundingClientRect:()=>({top:218}),closest:()=>({getBoundingClientRect:()=>({bottom:280})})}
  const measure=new Function('toolsRef','window','getComputedStyle',fn+';return measureTools')({value:tools},{innerHeight:800,matchMedia:()=>({matches:narrow})},()=>({top:'218px'}))
  for(let i=0;i<20;i++)measure()
  assert.equal(tools.style.maxHeight,'570px')
  narrow=true;measure();assert.equal(tools.style.maxHeight,undefined)
  assert.match(sfc,/overflow-y:\s*auto/)
  assert.match(sfc,/\.toolbar\[data-detail-tools\][^}]*position:\s*sticky/s)
})

test('M3 真实渲染计划：空结构保留文章；合法锚点只挂一次；过期组件不覆盖正文',async()=>{
  const dir=new URL('../../web/src/utils/',import.meta.url)
  const src=readFileSync(new URL('analysisComponents.js',dir),'utf8')
    .replaceAll("'./correctionNotes.js'",JSON.stringify(new URL('correctionNotes.js',dir).href))
    .replaceAll("'./noteInk.js'",JSON.stringify(new URL('noteInk.js',dir).href))
    .replaceAll("'./componentReadingTitle.js'",JSON.stringify(new URL('componentReadingTitle.js',dir).href))
    .replaceAll("'@/utils/analysisRender.js'",JSON.stringify(new URL('analysisRender.js',dir).href))
    .replaceAll("'@/utils/sha256.js'",JSON.stringify(new URL('sha256.js',dir).href))
  const {buildComponentPlan}=await import('data:text/javascript;base64,'+Buffer.from(src).toString('base64'))
  const text='## 机制\n\n先测量，再验证。\n\n## 结论\n\n证据有边界。'
  const source=comps=>({content_markdown:text,content_json:{structure:{status:'completed',mode:'full_pipeline',components:comps}}})
  assert.equal(await buildComponentPlan(source([])),null)
  const start=text.indexOf('先测量'),excerpt='先测量，再验证。'
  const c={component_id:'one',type:'insight_card',title:'验证',items:[{statement:'先测量，再验证'}],anchor:{start_offset:start,end_offset:start+excerpt.length,excerpt,heading_path:['机制'],heading_occurrence:1}}
  const plan=await buildComponentPlan(source([c]));assert.equal(plan.segments.filter(x=>x.kind==='component').length,1)
  assert.ok(plan.segments.filter(x=>x.kind==='md').map(x=>x.text).join('').includes('证据有边界'))
  const stale=await buildComponentPlan(source([{...c,anchor:{...c.anchor,article_sha256:'f'.repeat(64)}}]));assert.equal(stale.bodyOnly,true);assert.equal(stale.markdown,text)
})
