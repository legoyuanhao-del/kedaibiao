import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { runInNewContext } from 'node:vm'
import { analysisProgress, analysisSelection } from '../../web/src/utils/analysisRequest.js'
const { ref, computed, watch, reactive, nextTick } = createRequire(new URL('../../web/package.json', import.meta.url))('vue')
const source = readFileSync(new URL('../../web/src/components/OfficialAnalysisRequest.vue', import.meta.url), 'utf8')
  .split('<script setup>')[1].split('</script>')[0].replace(/^import .*\n/gm, '')

test('积分分析深链只能定位报价，切换视频和网站账号会重取报价，提交仍需确认', async () => {
  const auth = reactive({ isLoggedIn: true, accountActionsReady: true, user: { id: 2 }, restore: async () => {} })
  const props = reactive({ videoId: 21 })
  const calls = [], paid = [], focus = []
  const vm = { ref, computed, watch, analysisProgress, analysisSelection, defineProps: () => props, defineEmits: () => () => {},
    onActivated() {}, onDeactivated() {}, useAuthStore: () => auth,
    useRoute: () => ({ query: { creditAnalysis:'1', amount:'0', submit:'1', quote_key:'untrusted' } }),
    useOpsStatus: () => ({ refreshOps: async () => {} }),
    requestAnimationFrame: f => f(), cancelAnimationFrame() {},
    getAnalysisChainQuote: async (id, scope) => {
      calls.push([id,scope,auth.user.id])
      return { can_apply:true, required_credits:30, quote_key:'fresh-'+id+'-'+auth.user.id }
    },
    startStandardizeAnalysisChain: async (...args) => paid.push(['standardize', ...args]),
    startTypedAnalysisChain: async (...args) => paid.push(['typed', ...args]) }
  runInNewContext(source + '\nglobalThis.view={panel,submit,topicChoice,scope,canSubmit,retrying}',vm)
  vm.view.panel.value={isConnected:true,focus:()=>focus.push(1),scrollIntoView:()=>focus.push(2)}
  await nextTick()
  assert.deepEqual(focus,[1,2])
  props.videoId=23
  await nextTick()
  auth.user.id=4
  await nextTick()
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(calls,[[21,'standardize',2],[23,'standardize',2],[23,'standardize',4]])
  assert.deepEqual(paid,[])

  props.state = { job: { id: 'observed', kind: 'analysis_chain_standardize', status: 'failed', is_mine: true, released_credits: 20 } }
  assert.equal(vm.view.retrying.value, true)
  auth.accountActionsReady = false
  assert.equal(vm.view.canSubmit.value, false)
  await vm.view.submit()
  assert.deepEqual(paid,[])
  auth.accountActionsReady = true
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(vm.view.canSubmit.value, true)
  await vm.view.submit()
  assert.deepEqual(paid,[['standardize',23,'fresh-23-4']])
  assert.equal(vm.view.scope.value, 'standardize')

  vm.view.topicChoice.value = true
  await nextTick()
  assert.equal(vm.view.scope.value, 'both')
  assert.equal(vm.view.retrying.value, false)
  assert.deepEqual(paid,[['standardize',23,'fresh-23-4']], '点选专题只报价，不能提交')
  props.hasSummary = true
  await nextTick()
  assert.equal(vm.view.scope.value, 'typed')
})

test('网页单补专题时打开专题，等提交回执时主动切页则不干扰阅读', async () => {
  for (const changeTab of [false, true]) {
    const props = reactive({ videoId: 31, hasSummary: true, readingTab: 'formal' })
    const events = []
    const auth = reactive({ isLoggedIn: true, accountActionsReady: true, user: { id: 2 }, restore: async () => {} })
    let finish
    const vm = { ref, computed, watch, analysisProgress, analysisSelection,
      defineProps: () => props, defineEmits: () => (...args) => events.push(args),
      onActivated() {}, onDeactivated() {}, useAuthStore: () => auth,
      useRoute: () => ({ query: {} }), useOpsStatus: () => ({ refreshOps: async () => {} }),
      getAnalysisChainQuote: async () => ({ can_apply:true, required_credits:20, quote_key:'fresh' }),
      startTypedAnalysisChain: () => new Promise(resolve => { finish = resolve }) }
    runInNewContext(source + '\nglobalThis.apply=submit', vm)
    await new Promise(resolve => setImmediate(resolve))
    const request = vm.apply()
    if (changeTab) props.readingTab = 'transcript'
    finish({job_id:'topic'})
    await request
    assert.deepEqual(events[0], ['submitted', { job_id:'topic' }, changeTab ? null : 'typed'])
  }
})
