import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { canonicalVideoRoute, parseVideoKey } from '../../web/src/utils/videoLinks.js'
import { isNonKnowledge } from '../../web/src/utils/videoClassification.js'
import { STATUS_LABELS } from '../../web/src/config/library.js'

test('M2 正式全文与分段概要互不冒充', () => {
  const formal = STATUS_LABELS.find(x => x.key === 'formal')
  const quick = STATUS_LABELS.find(x => x.key === 'quick')
  assert.equal(formal.label, '梳理')
  assert.equal(formal.has({has_formal_summary:false,has_quick_summary:true}),false)
  assert.equal(quick.has({has_formal_summary:false,has_quick_summary:true}),true)
  assert.equal(formal.has({has_formal_summary:true,has_quick_summary:false}),true)
})
test('M2 新分类优先；仅合成占位和缺失记录允许旧字段兜底', () => {
  const old={sub_category:'非知识类',sub_category_status:'not_recommended'}
  assert.equal(isNonKnowledge(old),true)
  assert.equal(isNonKnowledge({...old,classification:{knowledge_status:'knowledge'}}),false)
  assert.equal(isNonKnowledge({...old,classification:{knowledge_status:'unclassified'}}),false)
  assert.equal(isNonKnowledge({...old,classification:{knowledge_status:'unclassified',synthesized:true}}),true)
  assert.equal(isNonKnowledge({classification:{knowledge_status:'non_knowledge'}}),true)
})
test('M2 非视频路由不发视频 API；视频数字链接仍保留分P归一', async () => {
  const calls=[]
  const get=async key=>{calls.push(key);return {video:{id:99,bvid:'BV1234567890',page_number:2}}}
  for(const name of ['CreatorHome','Library','Settings','Login',undefined]) {
    assert.equal(await canonicalVideoRoute({name,params:{key:'99'},query:{}},get,get),null)
  }
  assert.deepEqual(calls,[])
  const to={name:'VideoDetail',params:{key:'99'},query:{tab:'formal'},hash:'#part'}
  const result=await canonicalVideoRoute(to,get,get)
  assert.deepEqual(result.query,{tab:'formal',p:'2'})
  assert.equal(calls.length,2)
})
test('M2 手机原生排序保留；桌面改为依据与方向按钮', () => {
  const mobile=readFileSync(new URL('../../web/src/components/library/MobileLibrary.vue',import.meta.url),'utf8')
  const desktop=readFileSync(new URL('../../web/src/views/LibraryView.vue',import.meta.url),'utf8')
  assert.match(mobile,/<select[^>]*aria-label="文章排序"/)
  assert.match(mobile,/<option value="published">最新发布/)
  assert.match(mobile,/<option value="imported">最近导入/)
  assert.doesNotMatch(mobile,/published_asc|imported_asc|background-image/)
  assert.doesNotMatch(desktop,/<select/)
  assert.match(desktop,/class="sort-fields"/)
  assert.match(desktop,/class="sort-direction"/)
})

test('M2 真实详情状态不被旧字段劫持，待细分可见', async () => {
  const vue = await import('../../web/node_modules/vue/index.mjs')
  let payload = {
    video: {id:1,sub_category:'非知识类',sub_category_status:'not_recommended'},
    classification: {knowledge_status:'knowledge',completion_status:'completed'},
    formal_summary: {content_markdown:'正式全文'},
  }
  const source=readFileSync(new URL('../../web/src/composables/useVideoDetail.js',import.meta.url),'utf8')
    .replace(/^import .*\n/gm,'').replace('export const TABS','const TABS')
    .replace('export function useVideoDetail','function useVideoDetail')
  const create = new Function('reactive','ref','computed','watch','getVideo','getVideoByBvid','currentOfficialAnalysis','classificationIsNonKnowledge','parseVideoKey',
    source+'\nreturn useVideoDetail')
  const useDetail=create(vue.reactive,vue.ref,vue.computed,vue.watch,async()=>payload,async()=>payload,()=>null,isNonKnowledge,parseVideoKey)
  const scope=vue.effectScope()
  const detail=scope.run(()=>useDetail(vue.ref('1')))
  await detail.refresh()
  assert.equal(detail.isNonKnowledge,false)
  assert.equal(detail.isNotRecommended,false)
  payload={...payload,classification:{knowledge_status:'knowledge',completion_status:'pending'}}
  await detail.refresh();assert.equal(detail.isPending,true)
  payload={...payload,classification:{knowledge_status:'unclassified',synthesized:true}}
  await detail.refresh();assert.equal(detail.isNonKnowledge,true)
  scope.stop()
})
