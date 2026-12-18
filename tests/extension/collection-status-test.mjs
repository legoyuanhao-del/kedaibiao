import { withSettings } from './fixtures/extension-scripts.mjs'
import assert from 'node:assert/strict'
import vm from 'node:vm'
import { readFileSync, writeFileSync } from 'node:fs'
const source = readFileSync(new URL('../../extension/content.js', import.meta.url), 'utf8')
const css = readFileSync(new URL('../../extension/content.css', import.meta.url), 'utf8')
const checks = []
function check(value, label) { checks.push({ label, pass: Boolean(value) }); assert.ok(value, label) }
const tick = async () => { for (let i = 0; i < 70; i++) await Promise.resolve() }
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r }); return { resolve, promise } }
const bvid = 'BV1yr3i6gEK6'
function project({ subtitle = true, summary = false, cid = 11, page = 1 } = {}) {
  return { video: { bvid, cid, page_number: page, title: '当前标题', creator_name: 'UP', creator_mid: 123 }, transcript: subtitle ? { content_text: '服务器已存字幕', segments_json: '[{"start":0,"text":"服务器已存字幕"}]' } : null, quick_summary: summary ? { content_markdown: '已存B站概要原件', model_provider: 'bilibili-official' } : null, paragraph_summary: { has_outline: summary }, analyses: [] }
}
function make(data = project(), status = 200) {
  let getResult = data, getStatus = status, bodyOverride = null
  const requests = [], rendered = [], button = { disabled: false, textContent: '', title: '', dataset: {} }, footer = { textContent: '', title: '', dataset: {} }, statusNode = {}, notice = { getClientRects: () => [{}] }
  const location = { pathname: '/video/' + bvid, href: 'https://www.bilibili.com/video/' + bvid }
  const panel = { querySelector(key) { return key === '#blih-save-all' ? button : key === '#blih-inline-consent' ? notice : key === '#blih-reading-state' ? footer : key === '.blih-local-status' ? statusNode : null }, classList: { contains: () => false } }
  const context = vm.createContext({ console, URL, setTimeout, clearTimeout, location, document: { readyState: 'loading', addEventListener() {}, querySelector: () => null }, window: { addEventListener() {}, setTimeout, clearTimeout, confirm: () => false }, chrome: { storage: { local: { get: async defaults => defaults, remove: async () => {} }, onChanged: { addListener() {} } }, runtime: { async sendMessage(m) {
    requests.push(m)
    if (m.type !== 'SERVER_FETCH') throw Error('意外调用：' + m.type)
    if (m.method === 'POST') { if (bodyOverride) return bodyOverride(m); return { ok: true, data: { transcript_count: 1, official_summary_used: Boolean(m.body?.official_conclusion?.has_conclusion) } } }
    if (getResult?.then) return getResult
    return getStatus === 200 ? { ok: true, data: getResult } : { ok: false, status: getStatus, error: 'server test error' }
  } } } })
  vm.runInContext(withSettings(source), context)
  context.testPanel = panel; context.rendered = rendered
  vm.runInContext('panel=testPanel;createPanel=()=>panel;capturedPlayer={bvid:getBvid(),cid:11};setBody=(text)=>rendered.push(text);getBiliIdentity=async()=>({});', context)
  return { context, panel, button, footer, statusNode, requests, location, rendered, run: code => vm.runInContext(code, context), setResult(value, nextStatus = 200) { getResult = value; getStatus = nextStatus; this.run('projectDetailLoader.clear()') }, setPost(fn) { bodyOverride = fn }, writes() { return requests.filter(m => m.method === 'POST') }, async refresh() { await this.run('checkSavedStatus()') }, async click(extra = {}) { context.event = { isTrusted: true, currentTarget: button, ...extra }; return this.run('collectCurrentVideo(event)') }, fact(available, patch = {}) { context.official = { bvid, cid: 11, page_number: 1, code: 0, source: 'bilibili-official-browser', has_conclusion: available, summary: available ? '当前B站官方概要' : '', ...patch }; this.run('rememberOfficialCollection(official,getBvid(),getPageNumber())') } }
}
{
 const e = make(project({ summary: true })); await e.refresh()
 check(e.button.disabled && e.button.textContent === '已收录 ✓', '双有server对应字段灰禁精确完成文案')
 check(!e.requests.some(x => x.type !== 'SERVER_FETCH'), '判按钮不新增B站抓取')
 await e.click(); e.button.disabled = false; await e.click(); await e.click({ isTrusted: false })
 check(e.writes().length === 0, 'disabled handler和人为移除disabled及脚本点击均0写')
}
{
 const e = make(); await e.refresh()
 check(!e.button.disabled && e.button.textContent==='补全缺失资料' && e.footer.title.includes('分段待确认'), '字幕存官方未知时可在主动补全时核对')
 e.fact(false); check(e.button.disabled && e.footer.title.includes('B站暂无概要'), '明确B站无概要不妨碍字幕完成')
 await e.click(); check(e.writes().length === 0, '字幕only且确认无概要不空点/不重复传字幕')
}
{
 const e = make(); await e.refresh(); e.fact(true)
 check(!e.button.disabled && e.button.textContent === '补全缺失资料' && e.footer.title.includes('仅补分段概要'), '字幕已存可补官方概要仍用准确主按钮并说明差异')
 e.run('getVideoData=async()=>{throw Error("不得重新抓已存字幕") }'); await e.click()
 const body = e.writes()[0]?.body
 check(e.writes().length === 1 && body?.subtitle_text === '' && body.subtitle_segments.length === 0, '仅补概要不传服务器已存字幕')
 check(body?.official_conclusion?.summary === '当前B站官方概要' && body.metadata.cid === 11, '补的确为当前B站原件并绑定对应cid')
}
{
 const e = make(project({ subtitle: false, summary: true })); await e.refresh()
 check(!e.button.disabled && e.footer.title.includes('仅补字幕'), '概要已存缺字幕反向只补缺')
 e.run('getVideoData=async()=>({bvid:getBvid(),metadata:{bvid:getBvid(),cid:11,title:"当前标题",owner:{name:"UP"}},subtitle_segments:[{start:0,text:"当前字幕"}],subtitle_text:"当前字幕"})'); await e.click()
 const body = e.writes()[0]?.body
 check(body?.subtitle_text === '当前字幕' && !body.official_conclusion?.has_conclusion, '反向补字幕不重传已有概要')
}
{
 const noVideo = project(); delete noVideo.video; const e = make(noVideo); await e.refresh()
 check(e.button.dataset.collectionState !== 'saved', '缺video身份的回包不能灰server已存')
 const noCid = project({ cid: null }); const c = make(noCid); await c.refresh()
 check(c.button.dataset.collectionState !== 'saved', '播放cid已知而server无cid时不假确认对应')
}
for (const code of [500, 401, 404]) {
 const e = make(null, code); await e.refresh()
 check(e.button.textContent !== '已收录 ✓' && e.button.dataset.collectionState !== 'saved', code + '不能把未知/失败当server已存')
 if (code !== 404) { await e.click(); check(e.writes().length === 0, code + '状态失败禁止不知情写入') }
}
for (const [label, data] of [['错P', project({ page: 2 })], ['错cid', project({ cid: 22 })]]) {
 const e = make(data); await e.refresh(); await e.click()
 check(e.button.textContent !== '已收录 ✓' && e.writes().length === 0, label + '不能显示已存或沿旧状态提交')
}
{
 const e = make(); await e.refresh(); e.fact(false, { code: -403 }); check(e.footer.title.includes('分段待确认'), 'B站失败的空结果不是确认无概要')
 e.fact(true, { source: 'library-project', summary: '本站AI补充' }); check(e.run('collectionOfficialFact===null'), '本站项目生成概要不能充当B站可补原件')
 e.fact(true, { cid: 99 }); check(e.run('collectionOfficialFact===null'), '另一cid官方结果不能作为当前事实')
}
{
 const e = make(project({ subtitle: false })); await e.refresh(); e.fact(true)
 const pending = deferred(); e.context.captureWait = pending.promise
 e.run('getVideoData=()=>captureWait'); const work = e.click(); await tick()
 e.location.href += '?p=2'; pending.resolve({ bvid, metadata: { cid: 22 }, subtitle_segments: [{ text: 'P2' }], subtitle_text: 'P2' }); await work
 check(e.writes().length === 0, '同BV切P不沿原同意提交新P')
}
{
 const e = make(project({ subtitle: false })); await e.refresh(); e.fact(true)
 const pending = deferred(); e.context.captureWait = pending.promise
 e.run('getVideoData=()=>captureWait'); const work = e.click(); await tick()
 e.run('capturedPlayer={bvid:getBvid(),cid:22}'); pending.resolve({ bvid, metadata: { cid: 11 }, subtitle_segments: [{ text: 'old cid' }], subtitle_text: 'old cid' }); await work
 check(e.writes().length === 0, '同BV/P但实际cid切换写前仍拒旧票据')
}
{
 const e = make(project({ subtitle: false })); await e.refresh(); e.fact(true)
 const pending = deferred(); e.context.captureWait = pending.promise
 e.run('getVideoData=()=>captureWait'); const work = e.click(); await tick()
 e.run('++readerIdentityEpoch'); pending.resolve({ bvid, metadata: { cid: 11 }, subtitle_segments: [{ text: 'A' }], subtitle_text: 'A' }); await work
 check(e.writes().length === 0, '换身份后旧资料准备不能借B身份提交')
}
{
 const e = make(), pending = deferred(); e.setResult(pending.promise); const old = e.refresh(); await tick()
 e.location.href += '?p=2'; e.run('capturedPlayer={bvid:getBvid(),cid:22};updateCollectionButton()')
 pending.resolve({ ok: true, data: project({ summary: true }) }); await old
 check(e.button.dataset.collectionState !== 'saved', 'P1 server慢回包不灰P2完成')
 e.fact(true, { page_number: 1, cid: 11 }); check(e.run('collectionOfficialFact===null'), '旧P官方慢回包不污染新P事实')
}
{
 const e = make(null, 404); await e.refresh(); e.fact(true)
 e.run('getVideoData=async()=>({bvid:getBvid(),metadata:{bvid:getBvid(),cid:11,title:"当前标题",owner:{name:"UP"}},subtitle_segments:[{start:0,text:"当前字幕"}],subtitle_text:"当前字幕"})')
 e.setPost(async () => { e.setResult(project({ summary: true })); return { ok: true, data: { transcript_count: 1, official_summary_used: true } } }); await e.click()
 check(e.writes().length === 1 && e.button.disabled && e.button.textContent === '已收录 ✓', '新收录仅在POST后对应server回读确认才灰完成')
}
{
 const e = make(project({ summary: true })); const partial = project({ summary: true }); partial.paragraph_summary.has_outline = false; e.setResult(partial); await e.refresh(); await e.click()
 check(e.button.disabled && e.footer.title.includes('总体摘要已收录，章节待补') && !e.footer.title.includes('字幕及分段概要已收录'), '仅quick文字不冒称完整分段且不能空点写覆盖原件')
 check(e.writes().length === 0, '已有quick缺章节而旧capture无法补时不重复空写')
}
{
 const e = make(project({ subtitle: false, summary: true })); await e.refresh()
 const a = deferred(), b = deferred(); e.context.waitA = a.promise; e.context.waitB = b.promise
 e.run('let savedCalls=0;saveAllToServer=()=>++savedCalls===1?waitA:waitB')
 const workA = e.click(); await tick()
 // 模拟导航新建面板：旧操作未完成，新B有自己的提交。
 e.run('collectionWritePending=null;capturedPlayer={bvid:getBvid(),cid:22}')
 e.setResult(project({ subtitle: false, summary: true, cid: 22 })); await e.refresh(); const workB = e.click(); await tick()
 a.resolve(); await workA
 check(e.run('collectionWritePending!==null') && e.button.disabled, '旧A finally不能清新B请求token及禁点状态')
 await e.click(); check(e.run('savedCalls===2'), '新B仍在途时旧A结束也不能二点第三次')
 b.resolve(); await workB
}
{
 const e = make(null, 404); await e.refresh(); e.fact(true, { metadata: { bvid, cid: 11, page_number: 1, title: '当前标题', owner: { name: 'UP' } } })
 e.run('getVideoData=async()=>{throw Error("这个视频暂无可读取字幕")}'); await e.click()
 check(e.writes().length === 0, '只有官方概要且站内无原文时，禁止发起写请求')
}
{
 const p = project(); p.quick_summary = null; p.paragraph_summary = { has_outline: true, overview: null, outline_source: 'project', outline_summary: { content_markdown: '本站完整章节' } }
 const e = make(p); await e.refresh()
 check(!e.button.disabled && e.footer.title.includes('分段待确认') && !e.footer.title.includes('B站分段概要已收录'), '仅项目完整outline的已存状态准确且不冒充B站')
 e.fact(true); check(!e.button.disabled && e.footer.title.includes('仅补B站总体摘要'), '项目章节已有但官方总体摘要缺时仍按原缺字段守卫补原件')
}
for (const [label, expression] of [
 ['网络', 'Object.assign(Error("ASR network unavailable"),{status:500})'],
 ['身份', 'Object.assign(Error("连接已变化"),{readingCancelled:true})'],
 ['归属', 'Object.assign(Error("当前视频已变化"),{collectionChanged:true})'],
 ['伪无字幕服务器错误', 'Object.assign(Error("这个视频暂无可读取字幕"),{status:500})'],
]) {
 const e = make(null, 404); await e.refresh(); e.fact(true)
 e.run('getVideoData=async()=>{throw '+expression+'}'); await e.click()
 check(e.writes().length === 0, label + '错误不因有概要被吞掉后错写')
}
{
 const e = make(null, 404); await e.refresh(); e.fact(true, { metadata: { bvid, cid: 99, title: '错cid', owner: { name: 'UP' } } })
 e.run('getVideoData=async()=>{throw Error("这个视频暂无可读取字幕")}'); await e.click()
 check(e.writes().length === 0, '没有字幕且概要 CID 不符时不写入')
}
{
 const e = make(null, 404); await e.refresh(); e.fact(true, { metadata: { bvid, cid: 11, title: '当前标题', owner: { name: 'UP' } } })
 e.run('window.postMessage=()=>{};triggerSubtitleLoad=()=>{};waitForSubtitleCapture=async()=>false;let originalSend=chrome.runtime.sendMessage;chrome.runtime.sendMessage=m=>m.type==="LOAD_BILI_VIDEO"?Promise.resolve({ok:false,error:"ASR network unavailable"}):originalSend(m)')
 await e.click()
 check(e.writes().length === 0, '真实getVideoData泛ASR错误不得被改写无字幕后降级概要写入')
}
{
 const e = make(null, 404); await e.refresh(); e.fact(true, { metadata: { bvid, cid: 11, title: '当前标题', owner: { name: 'UP' } } })
 e.run('window.postMessage=()=>{};triggerSubtitleLoad=()=>{};waitForSubtitleCapture=async()=>false;let originalSend=chrome.runtime.sendMessage;chrome.runtime.sendMessage=m=>m.type==="LOAD_BILI_VIDEO"?Promise.resolve({ok:false,error:"B站API未找到可读取字幕，可能为B站临时关闭或UP主未开启B站自动字幕。考虑合规性，暂不提供语音识别字幕功能。"}):originalSend(m)')
 await e.click()
 check(e.writes().length === 0, '真实getVideoData明确无字幕时仍停止收录')
}
check(source.includes('data-primary="model"><span>全文梳理</span>') && source.includes('data-primary="analysis"><span>专题分析</span>'), '主签保全称')
check(!/activeFormalSubTab|blih-reader-subtabs|READING_IMAGE/.test(source), '二级页签与图像请求已移除')
check(source.includes('点击顶部收录或补全按钮表示同意本次将') && source.includes('此主动点击只同意本次当前视频'), '页内披露同步按钮且仍当次可信同意')
check(/if \(action === "collect"\) panel\.querySelector\("#blih-save-all"\)\?\.focus/.test(source), '缺结果CTA仍只定位按钮')
check(css.includes('.blih-tabs button { min-width:0;padding:0 3px;white-space:nowrap;overflow:visible; }') && css.includes('#blih-save-all:disabled:hover'), '窄全称不截断且灰状态hover不恢复主色')
{
 const e = make(); await e.refresh()
 e.run('biliConclusionLoader.get=async()=>({bvid:getBvid(),cid:11,page_number:1,code:0,has_conclusion:true,summary:"当前P的官方概要",source:"bilibili-official-browser"});getVideoData=()=>{throw Error("不得重复抓字幕")}')
 await e.click()
 assert.equal(e.writes().length,1)
 assert.equal(e.writes()[0].body.official_conclusion.summary,'当前P的官方概要')
 assert.deepEqual(Array.from(e.writes()[0].body.subtitle_segments),[])
}
{
 const e = make(null, 404); await e.refresh()
 assert.equal(e.button.textContent, '收录本视频')
 e.location.href += '?p=2'
 e.run('partsCount=4;capturedPlayer=null;collectionServerFact={...collectionIdentity(),state:"absent"};updateCollectionButton()')
 assert.equal(e.button.textContent, '收录当前 P2')
 e.run('rememberNoSubtitle(getBvid(),2)')
 assert.equal(e.button.textContent, '暂无可收录字幕')
 assert.equal(e.button.disabled,true)
 e.run('collectionServerFact.state="blocked";updateCollectionButton()')
 assert.equal(e.button.textContent,'暂不收录')
}
{
 const row = source.match(/<div class="blih-actions">([\s\S]*?)<\/div>/)[1]
 assert.deepEqual(Array.from(row.matchAll(/<button id="([^"]+)"/g), match => match[1]), [
   'blih-save-all', 'blih-library',
 ])
 const e=make(), nodes=new Map()
 const bar={querySelector(key){if(!nodes.has(key)) nodes.set(key,{dataset:{}}); return nodes.get(key)}}
 e.context.bar=bar
 e.run('panel={querySelector:key=>key===".blih-context-bar"?bar:null};renderContextBar()')
 assert.equal(bar.hidden,true)
 e.run('partsCount=3;mergedUnit="BV1yr3i6gEK6::merged_p1";renderContextBar()')
 assert.equal(bar.hidden,false)
 assert.match(nodes.get('#blih-parts').textContent,/共3集/)
 assert.equal(nodes.get('#blih-merged').hidden,false)
 e.run('knownProject={classification:{knowledge_status:"non_knowledge"}};renderContextBar()')
 assert.match(nodes.get('#blih-special').textContent,/非知识类 · 留言申诉/)
 e.run('knownProject.safety_refusals={analysis:true};renderContextBar()')
 assert.match(nodes.get('#blih-special').textContent,/安全限制 · 反馈管理员/)
 e.run('collectionServerFact={...collectionIdentity(),state:"blocked"};renderContextBar()')
 assert.equal(nodes.get('#blih-parts').hidden,true)
 assert.match(nodes.get('.blih-context-hint').textContent,/该 UP 主已设暂不收录/)
 e.run('partsCount=0;knownProject=null;collectionServerFact=null;publicAccountsEnabled=true;needsAccount=true;renderContextBar()')
 assert.equal(nodes.get('#blih-special').dataset.action,'login')
 assert.equal(bar.hidden,false)
 e.run('publicAccountsEnabled=false;renderContextBar()')
 assert.equal(bar.hidden,true)
}
const result = { checks, total: checks.length, failed: checks.filter(x => !x.pass), browser: false, network: '纯VM替身，未请求模型/真实API' }
if (process.env.BLIH_COLLECTION_PROOF) writeFileSync(process.env.BLIH_COLLECTION_PROOF, JSON.stringify(result, null, 2))
console.log(JSON.stringify({ total: result.total, failed: result.failed, browser: false }))
