<script setup>
import OpsQueueStatus from '@/components/OpsQueueStatus.vue'
import { useOpsStatus } from '@/composables/useOpsStatus.js'
const { ops, opsError, refreshOps } = useOpsStatus()
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { useAuthStore } from '@/stores/auth.js'
import { subtitleTierLabel } from '@/utils/articlePricing.js'
import { getAnalysisChainQuote, startStandardizeAnalysisChain, startTypedAnalysisChain } from '@/api/videos.js'
const props = defineProps({ videoId: [Number, String], hasSummary: Boolean, hasTopic: Boolean, running: Boolean, state: Object, blockedScopes: { type: Array, default: () => [] } })
const emit = defineEmits(['submitted', 'refresh'])
const auth = useAuthStore()
const route = useRoute()
const selected = ref(['standardize', 'typed'])
const scope = computed(() => selected.value.includes('typed') ? (selected.value.includes('standardize') ? 'both' : 'typed') : 'standardize')
const isBlocked = scope => props.blockedScopes?.includes(scope) === true
watch(() => props.blockedScopes, () => {
  selected.value = selected.value.filter(choice => !isBlocked(choice))
}, { immediate: true, flush: 'sync' })
const quote = ref(null)
const loading = ref(false)
const submitting = ref(false)
const error = ref('')
let epoch = 0
const missingText = computed(() => (quote.value?.missing || []).map(x => x === 'A' ? '全文梳理与分类' : '专题解读与结构整理').join('、'))
const complete = computed(() => quote.value?.existing === true)
const tierLabel = computed(() => subtitleTierLabel(quote.value?.segments?.[0]))
const canSubmit = computed(() => selected.value.length > 0 && !isBlocked(scope.value) && !auth.accountsClosed && auth.isLoggedIn && quote.value?.can_apply && Boolean(quote.value?.quote_key) && !loading.value && !submitting.value && !props.running && !complete.value)
function failure(e) { return typeof e?.detail === 'string' ? e.detail : e?.message || '暂时无法申请，请稍后重试。' }
async function loadQuote() {
  const owner = ++epoch
  if (auth.accountsClosed || !selected.value.length || !auth.isLoggedIn || isBlocked(scope.value)) { quote.value = null; loading.value = false; error.value = ''; return }
  quote.value = null; error.value = ''; loading.value = true
  try {
    const result = await getAnalysisChainQuote(props.videoId, scope.value)
    if (owner === epoch) quote.value = result
  } catch (e) { if (owner === epoch) error.value = failure(e) }
  finally { if (owner === epoch) loading.value = false }
}
async function submit() {
  if (!canSubmit.value) return
  const owner = epoch
  submitting.value = true; error.value = ''
  try {
    const result = scope.value === 'standardize'
      ? await startStandardizeAnalysisChain(props.videoId, quote.value.quote_key)
      : await startTypedAnalysisChain(props.videoId, quote.value.quote_key)
    if (owner !== epoch) return
    emit('submitted', result)
    emit('refresh')
    await loadQuote()
    await auth.restore(); await refreshOps()
  } catch (e) {
    if (owner === epoch) {
      const refresh = loadQuote()
      const refreshOwner = epoch
      await refresh
      if (refreshOwner === epoch) error.value = failure(e)
    }
  }
  finally { submitting.value = false }
}
watch([() => props.videoId, scope, () => selected.value.length, () => auth.isLoggedIn, () => auth.accountsClosed, () => props.hasSummary, () => props.hasTopic, () => props.running], loadQuote, { immediate: true })
</script>
<template>
  <section class="request-box" aria-label="运行分析">
    <header><h3>运行分析</h3></header>
    <OpsQueueStatus :ops="ops" kind="analysis" :error="opsError" />
    <template v-if="auth.accountsClosed">
      <button disabled>测试期间暂未开放申请</button>
      <p role="status">测试期间暂未开放注册和登录；已有分析可直接阅读。</p>
    </template>
    <template v-else-if="auth.isLoggedIn">
      <div class="choices">
        <label class="full"><input v-model="selected" type="checkbox" value="standardize" :disabled="submitting || running || isBlocked('standardize')" />全文梳理<span>{{ isBlocked('standardize') ? '待管理员处理' : hasSummary ? '免费阅读' : '待分析' }}</span></label>
        <label class="topic"><input v-model="selected" type="checkbox" value="typed" :disabled="submitting || running || isBlocked('typed')" />专题解读<span>{{ hasTopic ? '免费阅读' : isBlocked('typed') ? '待管理员处理' : '待分析' }}</span></label>
      </div>
      <p v-if="running" role="status">正在处理，完成后自动更新。</p>
      <p v-else-if="!selected.length">{{ isBlocked('standardize') && isBlocked('typed') ? '已记录，待管理员处理。' : '请选择要申请的分析。' }}</p>
      <p v-else-if="complete">所选结果可免费阅读。</p>
      <p v-else-if="loading" role="status">正在读取 AI 处理费…</p>
      <template v-else-if="quote">
        <p v-if="missingText">本次补齐 {{ missingText }}</p>
        <template v-if="quote.configured">
          <p><strong>AI 处理费（{{ quote.required_credits }} 积分）</strong> · 余额 {{ quote.available_credits }} 积分</p>
          <p v-if="tierLabel">{{ tierLabel }}</p>
          <ul v-if="quote.segments?.length > 1" class="fee-items">
            <li v-for="item in quote.segments" :key="item.segment">
              {{ item.segment === 'A' ? '全文梳理与分类' : '专题解读与结构组件' }} {{ item.amount }} 积分
            </li>
          </ul>
        </template>
        <p v-else>AI 处理费尚未配置，暂不能申请。</p>
        <p v-if="quote.pricing_version?.toLowerCase().includes('test')" class="test-price">当前为开发验收测试价。</p>
        <p v-if="quote.reason && !quote.can_apply" role="status">{{ quote.reason }}</p>
      </template>
      <button :disabled="!canSubmit" @click="submit">{{ submitting ? '提交中…' : running ? '处理中' : complete ? '已有结果' : '确认 AI 处理费并申请' }}</button>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <div v-if="state?.job" class="task">{{ ({ queued: '排队中', running: '处理中', completed: '已完成', failed: '失败', cancelled: '已终止' })[state.job.status] || state.job.status }}<span v-if="state.job.error"> · {{ state.job.error }}</span></div>
    </template>
    <p v-else>注册并登录后可主动分析 <RouterLink :to="{ path: '/login', query: { redirect: route.fullPath } }">登录 / 注册</RouterLink></p>
    <slot />
  </section>
</template>
<style scoped>
.request-box{padding:12px;border:1px solid #e3e7ed;border-radius:10px;background:#fff;color:#414750;font-size:.75rem;line-height:1.6;min-width:0}.request-box header{display:flex;justify-content:space-between;align-items:center;gap:6px}.request-box h3{margin:0;font-size:.875rem}.request-box p{margin:7px 0}.choices{display:grid;gap:7px;margin-top:10px}.choices label{display:flex;gap:5px;align-items:center;padding:7px;border:1px solid;border-radius:6px}.choices span{font-size:.65rem;margin-left:auto;color:#788391}.full{color:#009bd3;background:#eefaff;border-color:#b7e6f8!important}.topic{color:#ef5b8d;background:#fff1f6;border-color:#ffd2e1!important}.full input{accent-color:#009bd3}.topic input{accent-color:#ef5b8d}.request-box button{background:#283a50;color:#fff;border:0;border-radius:6px;padding:8px;width:100%;cursor:pointer;margin:7px 0}.request-box button:disabled{opacity:.5;cursor:default}.fee-items{margin:3px 0;padding-inline-start:1.3em}.request-box a{color:#bd3e68}.error{color:#b83737}.test-price{color:#916100}.task{overflow-wrap:anywhere}</style>
