import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { analysisProgress, analysisSelection } from '../../web/src/utils/analysisRequest.js'

const stepState = statuses => Object.fromEntries(
  Object.entries(statuses).map(([key, status]) => [key, { status }]),
)

test('仅显示真实运行阶段，排队和等待时不模拟步骤', () => {
  const state = {
    overall_status: 'running',
    job: { id: 'task', kind: 'analysis_chain_typed', status: 'running', stage: 'running' },
    steps: stepState({ formal_summary: 'running', classification: 'not_started' }),
  }
  assert.equal(analysisProgress(state, true).title, '处理中')
  assert.ok(!analysisProgress(state, true).nodes.some(node => node.status === 'running'))
  state.job.stage = 'chain_classification'
  state.steps = stepState({ formal_summary: 'completed', classification: 'running', typed_analysis: 'not_started', components: 'not_started' })
  assert.deepEqual(analysisProgress(state, true).nodes.map(node => node.status),
    ['completed', 'running', 'not_started', 'not_started'])
  state.job.status = 'queued'
  state.job.stage = 'queued'
  state.steps.classification.status = 'queued'
  assert.equal(analysisProgress(state, true).title, '排队中')
  assert.ok(!analysisProgress(state, true).nodes.some(node => ['queued', 'running'].includes(node.status)))
  const component = readFileSync(new URL('../../web/src/components/AnalysisTaskProgress.vue', import.meta.url), 'utf8')
  assert.match(component, /@media\s*\(prefers-reduced-motion: reduce\)[\s\S]*?animation: none/)
})

test('失败只展示本次有证据的阶段与本人实退，舍弃异常内容和未选步骤', () => {
  const exception = '502 https://service.invalid/private'
  const state = {
    overall_status: 'failed',
    job: { id: 'task', kind: 'analysis_chain_standardize', status: 'failed', failed_step: 'formal_summary', error: exception, is_mine: true, released_credits: 20 },
    steps: { ...stepState({ formal_summary: 'not_started', classification: 'not_started', typed_analysis: 'not_started' }) },
  }
  const actual = analysisProgress(state, true)
  assert.equal(actual.title, '全文梳理未完成')
  assert.match(actual.message, /无法确认具体原因/)
  assert.deepEqual(actual.nodes.map(node => node.status), ['failed', 'not_started'])
  assert.equal(actual.released, 20)
  assert.doesNotMatch(JSON.stringify(actual), /502|service\.invalid/)
  assert.equal(analysisProgress(state, false).released, 0)
  state.job.is_mine = false
  assert.equal(analysisProgress(state, true).released, 0)
  state.job.failed_step = null
  state.steps.classification.status = 'failed'
  const unknown = analysisProgress(state, true)
  assert.equal(unknown.title, '处理未完成')
  assert.match(unknown.message, /无法确认具体原因/)
  assert.deepEqual(unknown.nodes.map(node => node.status), ['unknown', 'unknown'])
  state.job.is_mine = true
  delete state.job.released_credits
  assert.equal(analysisProgress(state, true).released, 0)
})

test('新申请独立选择，缺全文只能全文或全文加专题，已有全文只补专题', () => {
  const missing = { summaryReady: false, topicReady: false }
  assert.equal(analysisSelection(missing).scope, 'standardize')
  assert.equal(analysisSelection({ ...missing, topicChoice: true }).scope, 'both')
  assert.equal(analysisSelection({ ...missing, topicChoice: true, blockedScopes: ['typed', 'both'] }).scope, 'standardize')
  assert.equal(analysisSelection({ ...missing, topicChoice: true, blockedScopes: ['standardize'] }).scope, null)
  assert.equal(analysisSelection({ ...missing, summaryReady: true }).scope, 'typed')
  assert.equal(analysisSelection({ ...missing, summaryReady: true, topicChoice: false }).scope, null)
  assert.equal(analysisSelection({ ...missing, topicReady: true, topicChoice: true }).scope, 'standardize')
  assert.equal(analysisSelection({ summaryReady: true, topicReady: true }).scope, null)
})

test('成功让位给正文，全文单项成功不被缺失的专题误报为部分失败', () => {
  for (const [kind, overall_status] of [['analysis_chain_standardize', 'not_started'], ['analysis_chain_typed', 'completed']]) {
    const job = { id: 'done', kind, status: 'succeeded', is_mine: true }
    assert.equal(analysisProgress({ job, overall_status }, true), null)
  }
})

test('失败、部分完成与取消都有原因，只读安全说明，不透传原始异常', () => {
  for (const status of ['failed','partial','cancelled']) {
    const job = { id: 'j', kind: 'analysis_chain_typed', status, failed_step: 'typed_analysis',
      failure_reason: '生成的内容不完整，请稍后重试。', error: '502: private', released_credits: 40, is_mine: true }
    const result = analysisProgress({job}, true)
    assert.match(result.message, /生成的内容不完整/)
    assert.equal(result.released, 40)
    assert.doesNotMatch(JSON.stringify(result), /private/)
    delete job.failure_reason
    assert.ok(analysisProgress({job}, true).message)
    job.failure_reason = '502: https://private.invalid/?secret=123'
    assert.doesNotMatch(analysisProgress({job}, false).message, /502|private/)
  }
})

test('只补专题时梳理和分类标已有，同一任务新完成的步骤仍标已完成', () => {
  const job = { id:'t', kind:'analysis_chain_typed', status:'running', stage:'chain_typed_analysis', reused_summary:true }
  const steps = stepState({formal_summary:'completed', classification:'completed', typed_analysis:'running', components:'not_started'})
  const labels = () => analysisProgress({job,steps},true).nodes.map(n => n.statusLabel)
  assert.deepEqual(labels(), ['已有','已有','进行中','未开始'])
  job.reused_summary = false
  assert.deepEqual(labels(), ['已完成','已完成','进行中','未开始'])
})
