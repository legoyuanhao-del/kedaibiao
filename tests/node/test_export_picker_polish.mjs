import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'
import { test } from 'node:test'
const view = readFileSync(new URL('../../web/src/views/VideoDetailView.vue', import.meta.url), 'utf8')
const body = view.match(/const selectedAnalysisExportTabs = computed\(\(\) => \{([\s\S]*?)\n\}\)/)[1]
function selected(entries, keys) {
  return vm.runInNewContext(`(function(){${body}})()`, {
    analysisExportEntries: { value: entries }, selectedAnalysisExportKeys: { value: keys },
  })
}
test('专题导出 0/1/多项：唯一正式版自动选中，多项保留勾选', () => {
  const official = { key: 'official', tab: { label: '正式版', source: { content_markdown: '正式正文' } } }
  const alternate = { key: 'alternate', tab: { label: '另一个版本' } }
  assert.equal(selected([], []).length, 0)
  assert.equal(selected([official], [])[0], official.tab)
  assert.equal(selected([official], ['stale-old-video'])[0], official.tab)
  assert.equal(selected([official, alternate], ['alternate'])[0], alternate.tab)
  assert.equal(selected([official, alternate], []).length, 0)
  assert.match(view, /v-if="d.activeTab === 'analysis' && analysisExportEntries.length > 1" class="analysis-export-picker"/)
})
