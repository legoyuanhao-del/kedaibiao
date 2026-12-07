import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import { formatTimestamp } from '../../web/src/utils/format.js'
import { parseSummaryJson } from '../../web/src/utils/overview.js'
import * as display from '../../web/src/utils/paragraphDisplay.js'

const view = readFileSync(new URL('../../web/src/views/VideoDetailView.vue', import.meta.url), 'utf8')
const formatters = view.slice(view.indexOf('function paragraphSourceLabel('), view.indexOf('const mobileMaterials ='))
assert.ok(formatters.includes('function formatParagraphSummaryContract('))
const desktop = vm.runInNewContext(`${formatters}\nformatParagraphSummaryContract`, {
  ...display, formatTimestamp, parseSummaryJson, mobile: { isMobile: false },
})

// BV1t21iz2Eov 把同一个 quick（811）用于概要和章节，Markdown 中已含全套时间点。
const outline = [
  { timestamp: 0, title: '引入年末压力', part_outline: [
    { timestamp: 0, content: '提出“渡劫期”' }, { timestamp: 6, content: '解释主要压力' },
  ] },
  { timestamp: 67, title: '工作与生活负担', part_outline: [
    { timestamp: 67, content: '总结工作量变化' }, { timestamp: 79, content: '描述生活负担' },
  ] },
]
const storedQuick = {
  id: 811,
  content_markdown: '# 模拟B站段落摘要\n\n## 概要\n\n年底工作与生活压力叠加。\n\n## 章节\n\n' +
    '### 00:00 引入年末压力\n- 00:00 提出“渡劫期”\n- 00:06 解释主要压力\n\n' +
    '### 01:07 工作与生活负担\n- 01:07 总结工作量变化\n- 01:19 描述生活负担',
  content_json: { summary: ['年底工作与生活压力叠加。'], outline },
}

test('相同 quick 作为概要与章节时桌面只保留一套按序时间点', () => {
  const markdown = desktop({ overview: storedQuick, outline_summary: { ...storedQuick },
    overview_source: 'project', outline_source: 'project', outline })
  assert.match(markdown, /总体摘要（来源：站内整理\/模拟段落摘要）/)
  assert.match(markdown, /年底工作与生活压力叠加。/)
  assert.deepEqual([...markdown.matchAll(/\b\d{2}:\d{2}\b/g)].map(match => match[0]),
    ['00:00','00:00','00:06','01:07','01:07','01:19'])
})

test('已有 B 站纯文字概要与独立项目分段均保留', () => {
  const markdown = desktop({
    overview: { id: 100, content_markdown: '原有 B 站概要，没有独立章节。' },
    outline_summary: storedQuick,
    overview_source: 'bilibili', outline_source: 'project', outline,
  })
  assert.match(markdown, /总体摘要（来源：B站官方）\n\n原有 B 站概要/)
  assert.match(markdown, /时间章节（来源：站内整理\/模拟段落摘要）/)
  assert.equal((markdown.match(/引入年末压力/g) || []).length, 1)
})

test('无时间轴且概要与章节说明同文时只保留一份；独立章节说明保留', () => {
  const quick = { id: 100, content_markdown: '原有 B 站概要，没有独立章节。' }
  const onlyOverview = desktop({ overview: quick, outline_summary: { ...quick },
    overview_source: 'bilibili', outline_source: 'bilibili', outline: [] })
  assert.equal((onlyOverview.match(/原有 B 站概要/g) || []).length, 1)
  const independent = desktop({ overview: quick, outline_summary: { id: 101, content_markdown: '独立的旧章节说明。' },
    overview_source: 'bilibili', outline_source: 'project', outline: [] })
  assert.match(independent, /独立的旧章节说明。/)
})

test('保留真实 B 站来源，兼容旧标题把官方摘要写成模拟的记录', () => {
  // BV1XQySzdEDr 的原始结论通过 B 站浏览器入口收录。
  const saved = {
    ...storedQuick,
    id: 792,
    content_json: {
      source: 'bilibili-official-browser',
      summary: '年轻一代转向实用价值消费。',
      raw: { code: 0, model_result: { result_type: 2, outline, summary: '年轻一代转向实用价值消费。' } },
    },
  }
  const result = desktop({ overview: saved, outline_summary: saved,
    overview_source: 'bilibili', outline_source: 'bilibili', outline })
  assert.match(result, /总体摘要（来源：B站官方）/)
  assert.match(result, /时间章节（来源：B站官方）/)
  assert.match(result, /年轻一代转向实用价值消费。/)
  assert.doesNotMatch(result, /模拟段落摘要/)
  assert.equal(display.paragraphOrigin('bilibili', storedQuick.content_markdown,
    '已保存内容', { source: 'project-generated', outline }), '站内整理/模拟段落摘要')
})
