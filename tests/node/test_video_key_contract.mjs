import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { parseVideoKey, videoKey, videoPath, canonicalVideoRoute } from '../../web/src/utils/videoLinks.js'
const bv='BV1MKbY6JECF'

test('BV+P 标准键、合成单元、无歧义链接和错误P拒绝',()=>{
  for(const bvid of [bv,bv+'::merge_test']) for(const page of [1,2,10]) {
    const key=bvid+'_p'+page
    assert.deepEqual(parseVideoKey(key),{bvid,page})
    assert.equal(videoKey({id:258,bvid,page_number:page}),key)
    assert.equal(videoPath({bvid,page_number:page},{tab:'motion'}),`/video/${encodeURIComponent(bvid)}?p=${page}&tab=motion`)
    assert.equal(videoPath(key,{query:{p:page+1}}),'/library')
  }
  assert.deepEqual(parseVideoKey(bv+'::p2'),{bvid:bv,page:2})
  for(const invalid of [bv+'_p0',bv+'_p01',bv+'_p-1',bv+'_p9007199254740992',bv+'::p9007199254740992',bv+'::merge_p0','../'+bv+'_p1']) assert.equal(parseVideoKey(invalid),null)
  for(const value of [258,'258',{id:258},{bvid:bv},{bvid:bv,page_number:0}]) assert.equal(videoPath(value),'/library')
})

test('旧数字与标准键规范跳转保留真实P、页签、锚点；不串另一P',async()=>{
  const video={id:258,bvid:bv,page_number:2}
  const get=async()=>({video}),by=async(b,p)=>{assert.equal(b,bv);assert.equal(p,2);return {video}}
  for(const key of ['258',bv+'_p2']) {
    const result=await canonicalVideoRoute({name:'VideoDetail',params:{key},query:{p:'1',tab:'motion'},hash:'#focus'},get,by)
    assert.equal(result.params.key,bv);assert.deepEqual(result.query,{p:'2',tab:'motion'});assert.equal(result.hash,'#focus');assert.equal(result.replace,true)
  }
  assert.equal(await canonicalVideoRoute({name:'VideoDetail',params:{key:bv+'_p1'}},get,by),null)
  assert.equal(await canonicalVideoRoute({name:'VideoDetail',params:{key:'258'}},get,async()=>({video:{...video,id:259}})),null)
})

test('动画客户端实际组装 GET/POST 的 BV+P URL，兼容旧数字',async()=>{
  const source=readFileSync(new URL('../../web/src/api/motions.js',import.meta.url),'utf8').replace(/^import .*\n/gm,'').replaceAll('export ','')
  const calls=[];const request=async(path,options)=>{calls.push({path,options});return {items:[]}}
  const api=new Function('videoKey','request','get','post',source+';return {listVideoMotions,getMotionRequest,applyMotionRequest}')(
    videoKey,request,p=>request(p,{method:'GET'}),(p,b)=>request(p,{method:'POST',body:b}))
  await api.listVideoMotions(bv+'_p2');await api.getMotionRequest(bv+'_p1');await api.applyMotionRequest(bv+'_p2','quote');await api.listVideoMotions(258)
  assert.deepEqual(calls.map(x=>x.path),[`/videos/${bv}_p2/motions`,`/videos/${bv}_p1/motion-request`,`/videos/${bv}_p2/motion-request`,'/videos/258/motions'])
  assert.deepEqual(calls[2].options,{method:'POST',body:{quote_key:'quote'}})
  assert.throws(()=>api.getMotionRequest(bv+'_p0'))
})

test('现役逻辑图UI完全移除；网站和插件导出名都有分P',()=>{
  const detail=readFileSync(new URL('../../web/src/views/VideoDetailView.vue',import.meta.url),'utf8')
  const prompts=readFileSync(new URL('../../web/src/components/admin/SystemPromptEditor.vue',import.meta.url),'utf8')
  assert.doesNotMatch(detail,/legacy-summary-image|summary_image|artifactUrl/)
  assert.doesNotMatch(prompts,/summary_image_gen/)
  assert.match(detail,/businessVideoKey\(d\.video\)/)
  const extension=readFileSync(new URL('../../extension/content.js',import.meta.url),'utf8')
  assert.ok(extension.includes('${getBvid() || "bili"}_p${getPageNumber()}-全文梳理'))
  assert.equal(JSON.parse(readFileSync(new URL('../../extension/manifest.json',import.meta.url))).version,'0.1.56')
})
