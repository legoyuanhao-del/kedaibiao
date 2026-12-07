import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'

const source = await readFile(new URL('../../extension/content.js', import.meta.url), 'utf8')
const start = source.indexOf('function escapeHtml')
const end = source.indexOf('function officialConclusionUnavailableMessage')
assert.ok(start >= 0 && end > start, '未找到插件摘要渲染函数')

const context = vm.createContext({})
vm.runInContext(source.slice(start, end), context)
const { renderSummary, formatOfficialConclusion } = vm.runInContext('({ renderSummary, formatOfficialConclusion })', context)

const project = formatOfficialConclusion({
  has_conclusion: true,
  source: 'library-project',
  summary_source: 'project',
  summary: '项目生成摘要',
  outline: [{ title: '第一节', timestamp: 70, part_outline: [{ timestamp: 95, content: '细节' }] }],
})
assert.match(project, /^段落总结/m)
assert.match(project, /来源：服务器项目生成的段落总结/)
assert.doesNotMatch(project, /B站官方结构/)

const official = formatOfficialConclusion({
  has_conclusion: true,
  source: 'library-cache',
  summary_source: 'bilibili',
  outline: [],
})
assert.match(official, /来源：服务器已保存的 B站官方结构/)

const rendered = renderSummary(project)
assert.match(rendered, /data-seek="70"/)
assert.match(rendered, /data-seek="95"/)
assert.match(source, /分段概要/)
assert.match(source, />全文梳理<\/span>/)
console.log('插件段落总结渲染与时间跳转标记：通过')
