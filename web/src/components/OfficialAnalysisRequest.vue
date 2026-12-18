<script setup>
import { computed, onActivated, onDeactivated, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import AccountRequestStatus from '@/components/AccountRequestStatus.vue'
import OpsQueueStatus from '@/components/OpsQueueStatus.vue'
import AnalysisTaskProgress from '@/components/AnalysisTaskProgress.vue'
import { useOpsStatus } from '@/composables/useOpsStatus.js'
import { useAuthStore } from '@/stores/auth.js'
import { voucherTopUpDestination } from '@/auth/navigation.js'
import { subtitleTierLabel } from '@/utils/articlePricing.js'
import { analysisProgress, analysisSelection } from '@/utils/analysisRequest.js'
import { getAnalysisChainQuote, startStandardizeAnalysisChain, startTypedAnalysisChain } from '@/api/videos.js'

const props = defineProps({
  videoId: [Number, String], readingTab: String, hasSummary: Boolean, hasTopic: Boolean, running: Boolean,
  state: Object, statusError: String, blockedScopes: { type: Array, default: () => [] },
})
const emit = defineEmits(['submitted', 'refresh', 'retry-status'])
const auth = useAuthStore()
const route = useRoute()
const { ops, opsError, refreshOps } = useOpsStatus()

// 兼容旧插件跳转。网页报价和提交只使用当前网站账号。
const fromPlugin = computed(() => route.query?.creditAnalysis === '1')
const panel = ref(null)
watch([panel, fromPlugin, () => props.videoId], ([element, requested], _, cleanup) => {
  if (!element || !requested) return
  const frame = requestAnimationFrame(() => {
    if (!element.isConnected) return
    element.focus({ preventScroll: true })
    element.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  })
  cleanup(() => cancelAnimationFrame(frame))
}, { flush: 'post' })

const topicChoice = ref(null)
watch([() => props.videoId, () => auth.user?.id], () => { topicChoice.value = null }, { flush: 'sync' })
const summaryReady = computed(() => props.hasSummary || props.state?.steps?.formal_summary?.status === 'completed')
const topicReady = computed(() => {
  if (props.state?.steps?.typed_analysis?.status === 'completed' && props.state?.steps?.components) {
    return props.state.steps.components.status === 'completed'
  }
  return props.hasTopic
})
const selection = computed(() => analysisSelection({
  summaryReady: summaryReady.value, topicReady: topicReady.value,
  topicChoice: topicChoice.value, blockedScopes: props.blockedScopes,
}))
const scope = computed(() => selection.value.scope)
const progress = computed(() => analysisProgress(props.state, auth.accountActionsReady && auth.isLoggedIn))
const retrying = computed(() => progress.value?.isMine && progress.value.incomplete && scope.value
  && (scope.value === 'standardize') === (props.state?.job?.kind === 'analysis_chain_standardize'))

const quote = ref(null)
const loading = ref(false)
const submitting = ref(false)
const quoteError = ref('')
const submitError = ref('')
let epoch = 0
let needsQuoteRefresh = false
const tierLabel = computed(() => subtitleTierLabel(quote.value?.segments?.[0]))
const complete = computed(() => quote.value?.existing === true || summaryReady.value && topicReady.value)
const canQuote = computed(() => Boolean(scope.value && auth.accountActionsReady && auth.isLoggedIn && !props.running))
const canSubmit = computed(() => canQuote.value && quote.value?.can_apply === true && Boolean(quote.value.quote_key)
  && !loading.value && !submitting.value && !quoteError.value && !complete.value)
const voucherLink = computed(() => canQuote.value && quote.value?.configured && !submitting.value
  ? voucherTopUpDestination(route.fullPath, auth, quote.value.reason, quote.value.available_credits, quote.value.required_credits) : null)
const reasonText = computed(() => {
  if (quote.value?.can_apply || !quote.value?.configured || quote.value?.existing) return ''
  const known = new Map([
    ['已有任务进行中，复用现有进度', '已有任务正在处理。'],
    ['该环节触发模型安全限制，已记录给管理员处理。', '所选内容待管理员处理。'],
    ['该内容为非知识类，不生成后续分析', '该内容不生成后续分析。'],
    ['请先登录', '请登录后再申请。'],
    ['账号已封禁', '当前账号暂不能申请。'],
    ['请先验证邮箱', '请先完成账号验证。'],
    ['积分不足', '可用积分不足。'],
  ])
  return known.get(quote.value.reason) || '暂时无法申请，请稍后重读报价。'
})

async function loadQuote() {
  const owner = ++epoch
  quote.value = null
  quoteError.value = ''
  loading.value = false
  if (!canQuote.value) return
  loading.value = true
  try {
    const result = await getAnalysisChainQuote(props.videoId, scope.value)
    if (owner !== epoch) return
    if (!result) throw new Error()
    quote.value = result
  } catch {
    if (owner === epoch) quoteError.value = '暂时无法读取 AI 处理费。'
  } finally {
    if (owner === epoch) loading.value = false
  }
}

async function submit() {
  if (!canSubmit.value) return
  const owner = epoch
  const initialTab = props.readingTab
  const requestedScope = scope.value
  submitting.value = true
  submitError.value = ''
  try {
    const result = scope.value === 'standardize'
      ? await startStandardizeAnalysisChain(props.videoId, quote.value.quote_key)
      : await startTypedAnalysisChain(props.videoId, quote.value.quote_key)
    if (owner !== epoch) return
    emit('submitted', result, initialTab === props.readingTab ? requestedScope : null)
    emit('refresh')
    if (!props.running && owner === epoch) await loadQuote()
    await auth.restore()
    await refreshOps()
  } catch (error) {
    if (owner !== epoch) return
    const message = error?.status === 409 ? '申请条件或报价已变化，请查看最新报价。'
      : error?.status === 401 || error?.status === 403 ? '账号暂时无法申请，请重新检查账号状态。'
        : '暂时无法确认提交结果，请先查看处理进度。'
    emit('retry-status')
    const refresh = loadQuote()
    const refreshOwner = epoch
    await refresh
    if (refreshOwner === epoch) submitError.value = message
  } finally {
    submitting.value = false
  }
}

watch([() => props.videoId, scope, canQuote, () => auth.user?.id, summaryReady, topicReady], () => {
  submitError.value = ''
  void loadQuote()
}, { immediate: true, flush: 'sync' })
onDeactivated(() => { needsQuoteRefresh = true })
onActivated(() => {
  if (needsQuoteRefresh && !submitting.value) void loadQuote()
  needsQuoteRefresh = false
})
</script>

<template>
  <section ref="panel" class="request-box" :class="{ 'plugin-entry': fromPlugin }" tabindex="-1" aria-label="运行分析">
    <header><h3>{{ fromPlugin ? '积分分析' : '运行分析' }}</h3></header>
    <OpsQueueStatus :ops="ops" kind="analysis" :error="opsError" />

    <AnalysisTaskProgress v-if="progress" :progress="progress" />
    <p v-else-if="running" role="status">此视频有任务正在处理。</p>
    <div v-if="statusError" class="status-note">
      <p role="status">{{ statusError }}</p>
      <button type="button" class="retry" @click="emit('retry-status')">重读进度</button>
    </div>

    <AccountRequestStatus v-if="!auth.accountActionsReady" />
    <template v-else-if="auth.isLoggedIn">
      <div v-if="!complete && !running" class="application">
        <p v-if="fromPlugin" class="credit-owner">当前网站账号 · {{ auth.user?.nickname || auth.user?.phone_masked || '已登录' }}</p>
        <fieldset class="choices" :disabled="submitting">
          <legend>本次申请</legend>
          <label class="choice full" :class="{ existing: summaryReady }">
            <input v-if="!summaryReady" type="checkbox" :checked="!selection.summaryBlocked" disabled />
            <span class="choice-name">全文梳理</span>
            <span class="choice-note">{{ summaryReady ? '已有，可直接阅读' : selection.summaryBlocked ? '待管理员处理' : '必选' }}</span>
          </label>
          <label class="choice topic" :class="{ existing: topicReady, selectable: !topicReady && !selection.topicBlocked }">
            <input v-if="!topicReady" type="checkbox" :checked="selection.topicSelected" :disabled="topicReady || selection.topicBlocked"
              @change="topicChoice = $event.target.checked" />
            <span class="choice-name">专题解读</span>
            <span class="choice-note">{{ topicReady ? '已有，可直接阅读' : selection.topicBlocked ? '待管理员处理' : hasTopic ? '可补结构' : '可选' }}</span>
          </label>
        </fieldset>
        <p v-if="!scope">{{ selection.summaryBlocked || selection.topicBlocked ? '缺少的内容待管理员处理。' : '勾选专题解读即可查看报价。' }}</p>
        <p v-else-if="loading" role="status">正在读取 AI 处理费…</p>
        <template v-else-if="quote">
          <template v-if="quote.configured">
            <p class="fee"><strong>AI 处理费（{{ quote.required_credits }} 积分）</strong><span>余额 {{ quote.available_credits }} 积分</span></p>
            <p v-if="tierLabel">{{ tierLabel }}</p>
            <ul v-if="quote.segments?.length > 1" class="fee-items">
              <li v-for="item in quote.segments" :key="item.segment">
                {{ item.segment === 'A' ? '全文梳理与分类' : '专题解读与结构整理' }} {{ item.amount }} 积分
              </li>
            </ul>
          </template>
          <p v-else>AI 处理费尚未配置，暂不能申请。</p>
          <p v-if="quote.pricing_version?.toLowerCase().includes('test')" class="test-price">当前为开发验收测试价。</p>
          <p v-if="reasonText" role="status">{{ reasonText }}</p>
          <RouterLink v-if="voucherLink" :to="voucherLink">去兑换积分</RouterLink>
        </template>
        <div v-if="quoteError" class="status-note">
          <p role="status">{{ quoteError }}</p>
          <button type="button" class="retry" @click="loadQuote">重读报价</button>
        </div>
        <button v-if="scope" class="submit" type="button" :disabled="!canSubmit" @click="submit">
          {{ submitting ? '提交中…' : retrying ? '确认 AI 处理费并重试' : '确认 AI 处理费并申请' }}
        </button>
        <p v-if="submitError" class="error" role="alert">{{ submitError }}</p>
      </div>
      <p v-else-if="!running && complete">已有结果可免费阅读。</p>
    </template>
    <p v-else><RouterLink :to="{ path: '/login', query: { redirect: route.fullPath } }">登录后申请分析</RouterLink></p>
  </section>
</template>

<style scoped>
.request-box {
  min-width: 0;
  padding: 12px;
  border: 1px solid var(--ui-line, #e3e7ed);
  border-radius: 10px;
  background: var(--ui-card, #fff);
  color: var(--ui-text, #414750);
  font-size: .75rem;
  line-height: 1.5;
}
.request-box h3 { margin: 0; font-size: .875rem; }
.request-box p { margin: 6px 0; }
.choices { display: grid; gap: 5px; min-width: 0; margin: 8px 0; padding: 0; border: 0; }
.choices legend { padding: 0; font-weight: 600; margin-bottom: 4px; }
.choice {
  display: flex;
  align-items: center;
  gap: 6px;
  min-height: 44px;
  padding: 4px 7px;
  box-sizing: border-box;
  border: 1px solid var(--ui-line);
  border-radius: 6px;
}
.choice input { flex: 0 0 auto; inline-size: 15px; block-size: 15px; margin: 0; }
.choice input:disabled { opacity: 1; }
.choice-name { font-weight: 600; }
.choice-note { margin-inline-start: auto; color: var(--ui-secondary); font-size: .67rem; text-align: end; }
.choice.full { background: var(--paper-blue-soft, #eef8fc); }
.choice.full input { accent-color: var(--paper-blue, #1281a7); }
.choice.topic input { accent-color: var(--paper-accent-hover, #c64d70); }
.selectable { cursor: pointer; }
.selectable:hover, .selectable:has(:checked) { background: var(--ui-accent-soft, #f9e9e9); }
.selectable:focus-within { outline: 2px solid var(--ui-accent); outline-offset: 1px; }
.choice.existing { background: #f3f3f3; border-color: #e3e3e3; color: #666; cursor: default; }
.choice.existing .choice-note { color: inherit; }
.choices:disabled .selectable { cursor: default; }
.fee { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 1px 7px; }
.fee span { color: var(--ui-secondary); }
.fee-items { margin: 3px 0; padding-inline-start: 1.3em; }
.submit {
  width: 100%;
  min-height: 42px;
  margin-top: 5px;
  padding: 6px 8px;
  border: 0;
  border-radius: 6px;
  background: var(--ui-strong, #283a50);
  color: #fff;
  font: inherit;
  font-weight: 600;
  cursor: pointer;
}
.submit:disabled { opacity: .48; cursor: default; }
.status-note { display: flex; flex-wrap: wrap; align-items: center; gap: 0 6px; }
.retry { min-height: 34px; padding: 0 3px; border: 0; color: var(--ui-accent); background: transparent; font: inherit; text-decoration: underline; cursor: pointer; }
.request-box a { color: var(--ui-accent); }
.error { color: var(--ui-error); }
.test-price { color: #916100; }
.request-box.plugin-entry { order: -1; scroll-margin-block: 108px 16px; border-color: var(--ui-accent, #a64831); box-shadow: 0 0 0 2px rgba(166,72,49,.1); }
.request-box.plugin-entry:focus { outline: 2px solid var(--ui-accent, #a64831); outline-offset: -2px; }
.credit-owner { overflow-wrap: anywhere; color: var(--ui-secondary); }
</style>
