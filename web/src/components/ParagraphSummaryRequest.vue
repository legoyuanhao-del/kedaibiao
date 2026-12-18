<script setup>
import { computed, onActivated, onDeactivated, onUnmounted, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { useAuthStore } from '@/stores/auth.js'
import { getJob } from '@/api/jobs.js'
import { generateParagraphSummary, getParagraphSummaryQuote, startParagraphSummary } from '@/api/videos.js'
import { subtitleTierLabel } from '@/utils/articlePricing.js'
import { hasVerifiedIdentity, voucherTopUpDestination } from '@/auth/navigation.js'

const props = defineProps({
  videoId: { type: [Number, String], required: true },
  existing: Boolean,
  refused: Boolean,
  nonKnowledge: Boolean,
})
const emit = defineEmits(['changed'])
const auth = useAuthStore()
const route = useRoute()
const quote = ref(null)
const loading = ref(false)
const submitting = ref(false)
const jobId = ref(null)
const message = ref('')
const failed = ref(false)
let timer
let epoch = 0
let needsQuoteRefresh = false
const tierLabel = computed(() => subtitleTierLabel(quote.value))
const available = computed(() => auth.isLoggedIn && auth.accountActionsReady && !props.nonKnowledge && !props.refused)
const ready = computed(() => props.existing || quote.value?.existing === true)
const active = computed(() => Boolean(jobId.value || quote.value?.active))
const canSubmit = computed(() => !ready.value && !submitting.value && !active.value
  && available.value && (auth.isAdmin || (!loading.value && quote.value?.can_apply && Boolean(quote.value?.quote_key))))
const voucherLink = computed(() => available.value && !auth.isAdmin && !active.value && !loading.value && !submitting.value && quote.value?.configured
  ? voucherTopUpDestination(route.fullPath, auth, quote.value.reason, quote.value.available_credits, quote.value.required_credits) : null)

function errorText(error) {
  return typeof error?.detail === 'string' ? error.detail : error?.message || '暂时无法处理分段概要，请稍后重试。'
}

function poll(owner) {
  if (owner === epoch) timer = setTimeout(() => loadQuote(owner, true), 3000)
}

async function loadQuote(owner, polling = false) {
  clearTimeout(timer)
  if (owner !== epoch || !available.value || auth.isAdmin || props.existing) return
  const wasActive = active.value
  if (!polling) loading.value = true
  try {
    if (jobId.value) {
      const job = await getJob(jobId.value)
      if (owner !== epoch) return
      if (['queued', 'running'].includes(job.status)) {
        poll(owner)
        return
      }
      jobId.value = null
      failed.value = job.status !== 'succeeded'
      message.value = failed.value ? (job.error || '分段概要未完成，已退回预占积分。') : '分段概要可免费阅读。'
      emit('changed')
      void auth.restore()
    }
    const offer = await getParagraphSummaryQuote(props.videoId)
    if (owner !== epoch) return
    quote.value = offer
    if (offer.active) {
      jobId.value = offer.active_job_id || null
      poll(owner)
    } else if (wasActive) {
      emit('changed')
    }
  } catch (error) {
    if (owner !== epoch) return
    failed.value = true
    message.value = errorText(error)
    if (wasActive) poll(owner)
  } finally {
    if (owner === epoch) loading.value = false
  }
}

async function submit() {
  if (!canSubmit.value) return
  const owner = epoch
  submitting.value = true
  message.value = ''
  failed.value = false
  try {
    const result = auth.isAdmin
      ? await generateParagraphSummary(props.videoId)
      : await startParagraphSummary(props.videoId, quote.value.quote_key)
    if (owner !== epoch) return
    if (result.status === 'existing' || auth.isAdmin) emit('changed')
    else {
      jobId.value = result.job_id || null
      quote.value = { active: true }
      void loadQuote(owner, true)
    }
  } catch (error) {
    if (owner !== epoch) return
    message.value = errorText(error)
    failed.value = true
    await loadQuote(owner)
  } finally {
    if (owner === epoch) submitting.value = false
  }
}

watch([available, () => auth.isAdmin, () => auth.user?.id, () => hasVerifiedIdentity(auth.user), () => props.existing], () => {
  clearTimeout(timer)
  const owner = ++epoch
  quote.value = null
  jobId.value = null
  loading.value = false
  submitting.value = false
  if (props.existing) {
    message.value = ''
    failed.value = false
  }
  void loadQuote(owner)
}, { immediate: true })

onDeactivated(() => { needsQuoteRefresh = true })
onActivated(() => {
  if (needsQuoteRefresh && !submitting.value) void loadQuote(++epoch)
  needsQuoteRefresh = false
})
onUnmounted(() => {
  epoch++
  clearTimeout(timer)
})
</script>

<template>
  <p v-if="ready" class="paragraph-fee">已有分段概要 · 免费阅读</p>
  <section v-else-if="auth.isAdmin || available || message" class="paragraph-request" aria-label="分段概要申请">
    <p v-if="loading" role="status">正在读取 AI 处理费…</p>
    <p v-else-if="active" role="status">分段概要正在处理，完成后可免费阅读。</p>
    <template v-else-if="quote?.configured">
      <p><strong>AI 处理费（{{ quote.required_credits }} 积分）</strong> · 余额 {{ quote.available_credits }} 积分</p>
      <p v-if="tierLabel">{{ tierLabel }}</p>
      <p>成功生成后结算，失败退回预占。</p>
    </template>
    <p v-if="!active && quote?.reason" role="status">{{ quote.reason }}</p>
    <RouterLink v-if="voucherLink" :to="voucherLink">去兑换积分</RouterLink>
    <button v-if="auth.isAdmin || quote?.can_apply || submitting" type="button" :disabled="!canSubmit" @click="submit">
      {{ submitting ? '正在提交…' : auth.isAdmin ? '管理员补跑分段概要' : '确认 AI 处理费并生成分段概要' }}
    </button>
    <p v-if="message" :role="failed ? 'alert' : 'status'">{{ message }}</p>
  </section>
</template>

<style scoped>
.paragraph-fee,.paragraph-request { margin: 0 0 12px; color: var(--text-secondary, #566477); font-size: .84rem; }
.paragraph-request { padding: 12px; border: 1px solid var(--border-color, #c6cdd6); border-radius: 8px; min-width: 0; overflow-wrap: anywhere; }
.paragraph-request p { margin: 0 0 6px; }
.paragraph-request button { color: white; background: #334b64; padding: 8px 12px; border: 0; border-radius: 6px; max-width: 100%; white-space: normal; cursor: pointer; }
.paragraph-request button:disabled { opacity: .55; cursor: default; }
.paragraph-request a { color: var(--paper-link); }
.paragraph-request [role="alert"] { margin-top: 6px; }
</style>
