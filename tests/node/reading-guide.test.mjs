import { sourceVideoUrl } from '../../web/src/utils/videoLinks.js'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readingGuide } from '../../web/src/utils/readingGuide.js'

const fields = {
  主题:'两个判断', 视频结构:'开始 → 举例 → 修正', 逻辑来源:'案例限制第一个判断', 核心论点:'结论乙\n结论甲',
  reading_guide: {titles:['甲','乙'], structure:['开始提出判断','随后举例说明','最后修正条件'],
    claims:[1,0],sources:[['最后修正条件','开始提出判断'],['随后举例说明']]},
}
const summary = { content_json: JSON.stringify(fields), content_markdown:'## 甲\n\n起点与修正\n\n## 乙\n案例',source_transcript_hash:'v1' }
const segments = [{start:0,text:'开始提出'}, {start:1,text:'判断'}, {from:64,content:'随后举例说明'}, {start:1200,text:'最后修正条件'}]
const transcript = {segments_json:JSON.stringify(segments), content_hash:'v1'}
test('结构顺原片，论点按关联定位，跨 20 分钟的依据同时保留，零秒有效',()=>{
  const g=readingGuide(summary,transcript)
  assert.deepEqual(g.structure.map(x=>x.time),[0,64,1200])
  assert.deepEqual(g.claims.map(x=>x.target),[1,0])
  assert.deepEqual(g.sections[0],{title:'甲',body:'起点与修正',times:[0,1200]})
})
test('版本、重复引文、合并时间轴、缺定位和旧文安全降级',()=>{
  assert.equal(readingGuide({...summary,content_markdown:'## 错节\n段落'},transcript),null)
  assert.equal(readingGuide({...summary,content_json:'{}'},transcript),null)
  assert.equal(readingGuide(summary,{segments_json:[...segments,...segments]}).structure[0].time,null)
  assert.deepEqual(readingGuide(summary,{...transcript,content_hash:'v2'}).sections[0].times,[])
  assert.deepEqual(readingGuide(summary,transcript,true).sections[0].times,[])
  assert.equal(readingGuide(summary,null).structure[1].time,null)
})

test('原片链接使用真实分 P 和整秒，旧链接里的时间与跟踪参数不沿用', () => {
  const video = { bvid:'BV1234567890', page_number:2, url:'https://www.bilibili.com/video/BV1234567890?p=1&t=9#t=3' }
  const url = 'https://www.bilibili.com/video/BV1234567890?'
  assert.equal(sourceVideoUrl(video,753.89),url+'p=2&t=753')
  assert.equal(sourceVideoUrl({url:video.url},0),url+'p=1&t=0')
  assert.equal(sourceVideoUrl({bvid:video.bvid+'::p3'},64),url+'p=3&t=64')
  for (const s of [NaN,Infinity,-1,null]) assert.equal(sourceVideoUrl(video,s),'')
  assert.equal(sourceVideoUrl({url:'https://example.org/video/BV1234567890'},0),'')
})
test('跨分 P 的截取片段回到实际起点，无映射不能跳错原片', () => {
  const parts = [
    { source_bvid:'BV1234567890',page_number:1,time_offset_sec:0,src_from_sec:5,src_to_sec:35 },
    { source_bvid:'BV1234567890',page_number:3,time_offset_sec:30,src_from_sec:270,src_to_sec:300 },
  ]
  assert.match(sourceVideoUrl({},29.9,parts),/p=1&t=34$/)
  assert.match(sourceVideoUrl({},30,parts),/p=3&t=270$/)
  assert.equal(sourceVideoUrl({},60,parts),'')
  assert.equal(sourceVideoUrl({},0,[parts[1]]),'')
})
