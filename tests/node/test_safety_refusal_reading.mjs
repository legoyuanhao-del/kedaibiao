import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import { SAFETY_STAGE_TABS, blockedAnalysisScopes, safetyStages } from '../../web/src/utils/safetyRefusals.js'

const require = createRequire(new URL('../../web/package.json', import.meta.url))
const { parse, compileScript, compileTemplate } = require('@vue/compiler-sfc')
const path = name => new URL('../../web/src/' + name, import.meta.url)
const read = name => readFileSync(path(name), 'utf8')

test('仅受拒环节及依赖范围停止普通用户申请，管理员和其它环节保持原能力', () => {
  const marker = { reason: '模型拒答' }
  assert.deepEqual(blockedAnalysisScopes({ paragraph: marker }, false), [])
  assert.deepEqual(blockedAnalysisScopes({ analysis: marker }, false), ['typed', 'both'])
  assert.deepEqual(blockedAnalysisScopes({ formal_summary: marker }, false), ['standardize', 'typed', 'both'])
  assert.deepEqual(blockedAnalysisScopes({ formal_summary: marker, analysis: marker }, true), [])
  assert.deepEqual(safetyStages({ analysis: marker, paragraph: marker, raw: true }), ['paragraph', 'analysis'])
  assert.deepEqual(SAFETY_STAGE_TABS, { formal_summary:'formal', paragraph:'quick', analysis:'analysis' })
})

test('提示接到详情、申请按钮与私有后台，沿用带 BV 的留言窗口', () => {
  const details = read('views/VideoDetailView.vue')
  assert.match(details, /SAFETY_STAGE_TABS\[stage\] === d\.activeTab/)
  assert.match(details, /<VideoFeedbackDialog v-if="d\.isNonKnowledge \|\| refusedStages\.length"/)
  assert.match(details, /:blocked-scopes="unavailableScopes"/)
  assert.match(details, /:refused="Boolean\(d\.safetyRefusals\.paragraph\)"/)
  assert.match(read('components/ParagraphSummaryRequest.vue'), /!props\.refused/)
  assert.match(read('components/admin/SafetyRefusalAdminPanel.vue'), /props\.request\('\/api\/admin\/safety-refusals\?status=pending'\)/)
  for (const file of ['views/VideoDetailView.vue', 'components/OfficialAnalysisRequest.vue',
    'components/ParagraphSummaryRequest.vue','views/FeedbackAdminView.vue','components/reading/SafetyRefusalNotice.vue','components/admin/SafetyRefusalAdminPanel.vue']) {
    const { descriptor, errors } = parse(read(file), { filename: file })
    assert.deepEqual(errors, [])
    const script = compileScript(descriptor, { id:'safety-test' })
    assert.deepEqual(compileTemplate({ source:descriptor.template.content, filename:file, id:'safety-test',
      compilerOptions:{bindingMetadata:script.bindings} }).errors, [])
  }
})
