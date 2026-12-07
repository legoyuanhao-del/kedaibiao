import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'
import { withSettings } from './fixtures/extension-scripts.mjs'

const script = withSettings(readFileSync(new URL('../../extension/content.js', import.meta.url), 'utf8'))
const defaults = ['analysis', 'model', 'official', 'transcript', 'motion']
const bvid = 'BV1A12345678'
const tick = () => new Promise(resolve => setImmediate(resolve))
function deferred() {
  let resolve
  const promise = new Promise(done => { resolve = done })
  return { resolve, promise }
}

// 运行初始化、真实优先顺序扫描、手动切签及过期检查，只替换数据来源和正文绘制。
function reader({ project, priority, official, transcript, motions = [], preferences } = {}) {
  const reads = [], switches = []
  const ctx = vm.createContext({
    URL, location: new URL('https://www.bilibili.com/video/' + bvid),
    window: { addEventListener() {} }, document: { readyState: 'loading', addEventListener() {}, querySelector() { return null } },
    chrome: { storage: { onChanged: { addListener() {} } } },
    saved: async () => { await preferences; return { priority: vm.runInContext('normalizeTabPriority',ctx)(priority) } },
    detail: async () => { reads.push('server'); if (!project) throw Object.assign(Error('未收录'), {status:404}); return project },
    paragraph: async () => { reads.push('official'); return await official ?? {code:0, has_conclusion:false} },
    subtitle: async () => { reads.push('transcript'); if (!transcript) throw Error('暂时没有可用字幕'); return transcript },
    motion: async () => { reads.push('motion'); return motions },
    rendered: tab => { switches.push(tab) },
  })
  const run = code => vm.runInContext(code, ctx)
  run(script)
  run(`panel={classList:{remove(){},contains:()=>false},querySelector:()=>null,querySelectorAll:()=>[]};
    restorePanelBodyHeight=saved; loadProjectDetailForPanel=detail; loadPanelMotions=motion;
    readPublicPanelConclusion=paragraph; readPublicPanelTranscript=subtitle; setBody=()=>{};
    renderAnalysisTab=()=>rendered('analysis'); renderModelSummaryTab=()=>rendered('model');
    renderMotionTab=()=>rendered('motion'); loadAndRenderOfficialConclusion=()=>rendered('official');
    loadAndRenderTranscript=()=>rendered('transcript');`)
  return { reads, switches, run, start: () => run('initializePanelReading()') }
}
const analysis = { analyses: [{content_markdown:'专题'}], formal_summary: {content_markdown:'梳理'} }
const model = { formal_summary: {content_markdown:'梳理'} }
for (const [input, expected, probes] of [
  [{project:analysis}, 'analysis', []],
  [{project:model}, 'model', []],
  [{official:{has_conclusion:true}}, 'official', ['official']],
  [{transcript:{subtitle_text:'字幕'}}, 'transcript', ['official','transcript']],
  [{}, 'analysis', ['official','transcript']],
  [{priority:['transcript'], official:{has_conclusion:true}}, 'official', ['transcript','official']],
  [{priority:['motion'],project:analysis,motions:[{}]}, 'motion', []],
  [{priority:['motion'],project:analysis}, 'analysis', []],
  [{priority:['official'],project:analysis,official:{has_conclusion:true}}, 'official', ['official']],
  [{priority:['transcript'],project:analysis,transcript:{subtitle_text:'字幕'}}, 'transcript', ['transcript']],
]) {
  const e = reader(input)
  await e.start()
  assert.deepEqual(e.switches,[expected])
  assert.equal(e.run('autoTabSettled'), true)
  assert.deepEqual(e.reads.filter(x => ['official','transcript'].includes(x)), probes)
  await e.run('checkSavedStatus()')
  assert.deepEqual(e.switches,[expected], '重复状态回执不再切签')
}
const invalid = reader()
for (const raw of [null, {}, 'model', [], ['model','bad','model','analysis']]) {
  const order = Array.from(invalid.run(`normalizeTabPriority(${JSON.stringify(raw)})`))
  assert.deepEqual(order, Array.isArray(raw) && raw.length ? ['model','analysis',...defaults.slice(2)] : defaults)
}
for (const phase of ['preferences','official','motion']) {
  const gate = deferred()
  const input = phase === 'preferences' ? {project:analysis,preferences:gate.promise}
    : phase === 'motion' ? {project:analysis,priority:['motion'],motions:gate.promise} : {official:gate.promise}
  const e = reader(input)
  const running = e.start()
  await tick()
  assert.deepEqual(e.switches,[])
  if (phase === 'preferences') assert.deepEqual(e.reads,[])
  await e.run('switchPanelTab("model", {userInitiated:true})')
  gate.resolve(phase === 'motion' ? [{}] : {has_conclusion:true})
  await running
  assert.deepEqual(e.switches,['model'])
  assert.equal(e.run('userSelectedPanelTab'),true)
}
const late = deferred(), stale = reader({official:late.promise})
const work = stale.start()
await tick()
stale.run('++readerIdentityEpoch; location.search="?p=2"')
late.resolve({has_conclusion:true})
await work
assert.deepEqual(stale.switches,[], '旧分P的本地探测不得切换新页签')
console.log('默认与自定义排序、空结果降级、延迟回执、手动选择及分P隔离通过')
