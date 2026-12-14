import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { fileURLToPath, pathToFileURL } from 'node:url'
import vm from 'node:vm'
import { correctionNotesCard, renderCorrectionNotes } from '../../web/src/utils/correctionNotes.js'

const notes = [
  { kind: 'correction', original: '原字幕 <img src=x onerror=alert(1)>', explanation: '词应写为 A & B' },
  { kind: 'uncertain', original: '原字幕末句', explanation: '无法从这里确认 **机构名称**' },
]
const markdown = '## 专题正文\n\n正文先读。'
const source = {
  content_markdown: markdown,
  content_json: JSON.stringify({ structure: { status: 'completed', correction_notes: notes } }),
}

function assertNotes(html) {
  assert.equal((html.match(/data-component-type="correction_notes"/g) || []).length, 1)
  assert.match(html, /校对与纠错/)
  assert.match(html, /字幕原话/)
  assert.match(html, /说明/)
  assert.match(html, /待核实/)
  assert.match(html, /纠正/)
  assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;/)
  assert.match(html, /A &amp; B/)
  assert.match(html, /\*\*机构名称\*\*/)
  assert.doesNotMatch(html, /<img src=x/)
}

test('纠错只读合法的 0 到 3 条，缺省状态可用，未发布结构及错误字段不渲染', () => {
  const bad = [
    null,
    { kind: 'toString', original: '原话', explanation: '说明' },
    { kind: 'correction', original: {}, explanation: '说明' },
    { kind: 'uncertain', original: '   ', explanation: '说明' },
  ]
  assert.equal(correctionNotesCard({ correction_notes: [...bad, ...notes, ...notes] }).items.length, 3)
  assert.equal(correctionNotesCard({ correction_notes: bad }), null)
  assert.equal(correctionNotesCard({ correction_notes: [] }), null)
  for (const status of ['failed', 'queued', 'running', 'draft', 'not_started']) {
    assert.equal(correctionNotesCard({ status, correction_notes: notes }), null)
  }
  assert.equal(renderCorrectionNotes(bad), '')
})

test('专题与概览导出一致，纠错只作一张附页卡片，人物和概念仍在原位置', async (t) => {
  const require = createRequire(new URL('../../web/package.json', import.meta.url))
  const { createServer } = await import(pathToFileURL(require.resolve('vite')).href)
  const vite = await createServer({
    root: fileURLToPath(new URL('../../web/', import.meta.url)),
    configFile: false,
    resolve: { alias: { '@': fileURLToPath(new URL('../../web/src', import.meta.url)) } },
    server: { middlewareMode: true, hmr: false, watch: null },
  })
  t.after(() => vite.close())
  const { buildAnalysisTabsHtml, buildOverviewExportTabsHtml } = await vite.ssrLoadModule('/src/utils/export.js')
  const { buildComponentPlan } = await vite.ssrLoadModule('/src/utils/analysisComponents.js')
  const structure = {
    status: 'completed',
    components: [
      { type: 'concept_collection', items: [{ canonical_name: '概念甲', context: '文中语境', importance_reason: '用途' }] },
      { type: 'role_relation', items: [{ role_name: '人物甲', function: '职责' }] },
    ],
    correction_notes: notes,
  }
  const withOtherAppendices = { ...source, content_json: { structure } }
  const plan = await buildComponentPlan(withOtherAppendices)
  assert.deepEqual(plan.segments, [{ kind: 'md', text: markdown }])
  assert.deepEqual(plan.tail.map(card => card.type), ['role_relation', 'concept_collection', 'correction_notes'])
  assert.equal((await buildComponentPlan(source)).legacyBody, true)
  for (const html of [
    await buildAnalysisTabsHtml([{ label: '专题', source: withOtherAppendices }]),
    await buildOverviewExportTabsHtml(['analysis'], { currentAnalysis: withOtherAppendices }),
  ]) {
    assertNotes(html)
    const order = ['正文先读。', '人物甲', '概念甲', '校对与纠错'].map(text => html.indexOf(text))
    assert.deepEqual(order, [...order].sort((a, b) => a - b))
  }
  const old = { content_markdown: markdown, content_json: { structure: { status: 'completed' } } }
  assert.equal(await buildComponentPlan(old), null)
  assert.doesNotMatch(await buildAnalysisTabsHtml([{ label: '专题', source: old }]), /校对与纠错/)
  assertNotes(await buildAnalysisTabsHtml([{ label: '专题', source: { ...source, content_markdown: '' } }]))
})

test('插件的待发布打包产物正常读取附注，且不会重复或打开 HTML', async () => {
  const js = readFileSync(new URL('../../extension/reading-renderer.js', import.meta.url), 'utf8')
  const { renderAnalysis } = vm.runInNewContext(`${js}\nBlihReading`)
  const html = await renderAnalysis(source)
  assertNotes(html)
  assert.match(html, /正文先读。[\s\S]*<aside class="note-appendix"[\s\S]*校对与纠错/)
  assertNotes(await renderAnalysis({ ...source, content_markdown: '' }))
  assert.doesNotMatch(await renderAnalysis({ content_markdown: markdown }), /note-appendix|校对与纠错/)
})
