<script setup>
import OpsQueueStatus from '@/components/OpsQueueStatus.vue'
import AccountRequestStatus from '@/components/AccountRequestStatus.vue'
import { useOpsStatus } from '@/composables/useOpsStatus.js'
const { ops, opsError, refreshOps } = useOpsStatus()
import { computed, ref, watch, onUnmounted, onDeactivated, onActivated } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { useAuthStore } from '@/stores/auth.js'
import { voucherTopUpDestination } from '@/auth/navigation.js'
import { getMotionRequest, applyMotionRequest } from '@/api/motions.js'
const props = defineProps({ videoId: [Number, String], hasPlayable: { type: Boolean, default: false } })
const emit = defineEmits(['changed'])
const auth = useAuthStore()
const route = useRoute()
const state = ref(null)
const error = ref('')
const submitting = ref(false)
let epoch = 0
let timer = null
let active = true
const names = { not_requested: '未申请', queued: '待接单', producing: '制作中', awaiting_review: '待验收', playable: '可播放', failed: '失败／无法制作', unavailable: '暂不适合申请' }
const canApply = computed(() => ops.value?.motion_requests_enabled === true && !props.hasPlayable && auth.accountActionsReady && auth.isLoggedIn && !error.value && state.value?.canApply && Boolean(state.value?.quote_key) && Number.isFinite(state.value?.quote?.amount) && state.value.quote.amount >= 0)
const statusText = computed(() => props.hasPlayable ? names.playable : auth.accountsClosed && (!state.value?.binding || state.value.status === 'unavailable') ? '申请暂未开放' : names[state.value?.status] || '正在读取申请状态')
const requestReason = computed(() => !auth.accountActionsReady || props.hasPlayable && state.value?.status === 'unavailable' ? '' : state.value?.reason)
const voucherLink = computed(() => auth.accountActionsReady && ops.value?.motion_requests_enabled === true && !props.hasPlayable && !submitting.value &&
  ['not_requested', 'failed'].includes(state.value?.status)
  ? voucherTopUpDestination(route.fullPath, auth, state.value.reason, state.value.availableCredits, state.value.quote?.amount) : null)
const billingText = computed(() => {
  if (!auth.accountActionsReady) return ''
  const b = state.value?.billing
  if (!b) return ''
  if (!b.paidByCurrentUser) return '当前制作任务由其他申请人发起，你无需重复承担 AI 处理费。'
  if (b.status === 'settled') return `已结算 ${b.settledAmount ?? b.amount} 积分。`
  if (b.status === 'released') return `已退回 ${b.releasedAmount ?? b.amount} 积分。`
  return `已预占 ${b.amount} 积分，验收发布后结算；失败或终止时退回。`
})
function historyStatus(status) {
  return ({ queued: '待接单', retry_wait: '等待重试', leased: '已接单', producing: '制作中', execution_unknown: '制作状态待管理员确认', produced: '待交付', uploaded: '待验收', validating: '待验收', integrated: '已交付旧来源作品', failed: '制作失败', cancelled: '已终止', rejected: '无法制作', superseded: '来源已替换' })[status] || status
}
function historyBilling(billing) {
  if (!billing) return '无计费记录'
  if (billing.status === 'settled') return `已结算 ${billing.settledAmount ?? billing.amount} 积分`
  if (billing.status === 'released') return `已退回 ${billing.releasedAmount ?? billing.amount} 积分`
  return `仍预占 ${billing.amount} 积分，可请管理员核查或终止退款`
}
function stop() { clearTimeout(timer); timer = null }
async function load() {
  stop()
  const owner = ++epoch
  const previous = state.value?.status
  try {
    const result = await getMotionRequest(props.videoId)
    if (owner !== epoch) return
    state.value = result; error.value = ''
    if (previous && previous !== result.status) emit('changed')
    if (active && ['queued', 'producing', 'awaiting_review'].includes(result.status)) timer = setTimeout(load, 5000)
  } catch { if (owner === epoch) error.value = '暂时无法读取动画申请状态。' }
}
async function apply() {
  if (submitting.value || !canApply.value) return
  submitting.value = true
  const owner = epoch
  try {
    const result = await applyMotionRequest(props.videoId, state.value.quote_key)
    if (owner !== epoch) return
    state.value = result; error.value = ''; emit('changed')
    await auth.restore(); await refreshOps(); await load()
  } catch {
    if (owner !== epoch) return
    const refresh = load()
    const refreshOwner = epoch
    await refresh
    if (refreshOwner === epoch) error.value = '暂时无法确认申请结果，请重读状态和报价。'
  }
  finally { submitting.value = false }
}
watch([() => props.videoId, () => auth.user?.id, () => auth.accountsClosed], () => { state.value = null; load() }, { immediate: true })
onDeactivated(() => { active = false; epoch++; stop() })
onActivated(() => { active = true; load() })
onUnmounted(() => { active = false; epoch++; stop() })
</script>
<template>
  <section class="motion-request" aria-label="动画制作申请">
    <strong>重点逻辑动画：{{ statusText }}</strong>
    <OpsQueueStatus :ops="ops" kind="motion" :error="opsError" />
    <p v-if="requestReason">{{ requestReason }}</p>
    <p v-if="auth.accountActionsReady && state?.status === 'not_requested' && Number.isFinite(state?.quote?.amount)">申请预占 {{ state.quote.amount }} 积分，制作 Agent 接单、验收发布后才结算。动画独立可选，不影响文章阅读。</p>
    <p v-if="auth.accountActionsReady && state?.quote?.pricing_version?.toLowerCase().includes('test')">当前为测试价，仅用于开发验收。</p>
    <p v-if="auth.accountActionsReady && auth.isLoggedIn && Number.isFinite(state?.availableCredits)">可用余额 {{ state.availableCredits }} 积分。</p>
    <RouterLink v-if="voucherLink" :to="voucherLink">去兑换积分</RouterLink>
    <p v-if="billingText">{{ billingText }}</p>
    <p v-if="state?.binding?.analysisId && state?.status !== 'playable'">来源：当前专题 #{{ state.binding.analysisId }}。专题更新后需要重新确认动画来源。</p>
    <AccountRequestStatus v-if="!auth.accountActionsReady && !hasPlayable" />
    <RouterLink v-else-if="auth.accountActionsReady && !auth.isLoggedIn && state?.status === 'not_requested'" :to="{ path: '/login', query: { redirect: route.fullPath } }">登录或注册后申请动画</RouterLink>
    <button v-if="canApply" :disabled="submitting" @click="apply">{{ submitting ? '提交中…' : `确认 ${state.quote.amount} 积分并申请动画` }}</button>
    <details v-if="state?.previousRequests?.length" class="previous-requests">
      <summary>旧来源申请（非当前专题） {{ state.previousRequests.length }} 项</summary>
      <p>这些申请绑定旧专题，只作任务与账单追溯，不代表当前专题已有动画。</p>
      <article v-for="previous in state.previousRequests" :key="previous.task.taskId">
        <strong>{{ historyStatus(previous.status) }}</strong>
        <p>任务 {{ previous.task.taskId }} · 来源专题 #{{ previous.binding?.analysisId || '见原任务来源' }}</p>
        <p>{{ historyBilling(previous.billing) }}</p>
      </article>
    </details>
    <p v-if="error" class="error" role="alert">{{ error }} <button @click="load">重试读取状态</button></p>
  </section>
</template>
<style scoped>
.motion-request{padding:10px 14px;border:1px solid #e3e5e7;border-radius:8px;background:#fff;margin:8px;color:#505968;font-size:.75rem;line-height:1.5;overflow-wrap:anywhere}.motion-request p{margin:5px 0}.motion-request button{padding:7px 12px;border:0;border-radius:5px;background:#e95d89;color:#fff;cursor:pointer}.motion-request a{color:#bd3e68}.error{color:#b83737}.previous-requests{margin-top:8px}.previous-requests article{border-top:1px solid #e3e5e7;padding:6px 0}
.motion-request strong{display:block;text-wrap:balance;word-break:normal}
.motion-request button{max-width:100%;text-wrap:balance;word-break:normal;overflow-wrap:normal}
.motion-request button:disabled{background:#e3e5e7;color:#727983;cursor:not-allowed;opacity:1}
</style>
