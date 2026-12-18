<script setup>
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { sendPhoneCode, verifyPhoneCode } from '@/api/auth.js'
import { useAuthStore } from '@/stores/auth.js'

const emit = defineEmits(['signed-in', 'uncertain', 'busy'])
const auth = useAuthStore()
const phone = ref(''), code = ref(''), codeInput = ref(null)
const challenge = ref(null), pending = ref(''), error = ref('')
const now = ref(Date.now())
const resendTimes = reactive(new Map()), verifyTimes = reactive(new Map())
const normalizedPhone = computed(() => phone.value.trim().replace(/[\s-]/g, '').replace(/^(?:\+86|0086)/, ''))
const validPhone = computed(() => /^1[3-9]\d{9}$/.test(normalizedPhone.value))
const validCode = computed(() => /^\d{6}$/.test(code.value))
const seconds = computed(() => remainingSeconds(resendTimes))
const verifySeconds = computed(() => remainingSeconds(verifyTimes))
const expired = computed(() => challenge.value !== null && challenge.value.expiresAt <= now.value)
let active = true
let latestAttempt
let timer

onMounted(() => { timer = setInterval(() => { now.value = Date.now() }, 1000) })
onUnmounted(() => { active = false; clearInterval(timer); emit('busy', false) })
watch(normalizedPhone, () => { challenge.value = null; code.value = ''; error.value = '' }, { flush: 'sync' })

function remainingSeconds(times) {
  return Math.max(0, Math.ceil(((times.get(normalizedPhone.value) || 0) - now.value) / 1000))
}

function setCooldown(times, number, duration) {
  const timestamp = Date.now()
  times.set(number, timestamp + duration * 1000)
  now.value = timestamp
}

function setPending(action) {
  pending.value = action
  if (active) emit('busy', Boolean(action))
}

const uncertainDelivery = '如果短信已到，请直接输入验证码登录。未收到可在倒计时结束后重发。'

async function send() {
  now.value = Date.now()
  if (pending.value || !validPhone.value || seconds.value) return
  const number = normalizedPhone.value
  const attempt = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('')
  const fallback = 'retry:' + attempt
  latestAttempt = attempt
  const current = () => active && pending.value === 'send' && latestAttempt === attempt
  // 短信可能比发码接口的响应先到。回执丢失也能用本次随机标识验证，不自动重发。
  challenge.value = { id: fallback, expiresAt: now.value + 300000 }
  code.value = ''
  error.value = ''
  setCooldown(resendTimes, number, 60)
  setPending('send')
  codeInput.value?.focus()
  try {
    const result = await sendPhoneCode(number, attempt)
    if (!current() || normalizedPhone.value !== number) return
    const expiresIn = Number(result.expires_in), resendAfter = Number(result.resend_after)
    if (result.challenge_id && Number.isFinite(expiresIn) && expiresIn > 0 &&
        Number.isFinite(resendAfter) && resendAfter >= 0) {
      challenge.value = { id: result.challenge_id, expiresAt: Date.now() + expiresIn * 1000 }
      setCooldown(resendTimes, number, resendAfter)
      if (result.delivery_pending) error.value = uncertainDelivery
    } else {
      error.value = uncertainDelivery
    }
  } catch (e) {
    if (!current() || normalizedPhone.value !== number) return
    if (!e.status || e.status < 400 || [502, 504].includes(e.status)) {
      error.value = uncertainDelivery
    } else {
      challenge.value = null
      setCooldown(resendTimes, number, e.retryAfter || (e.status === 429 || e.status >= 500 ? 60 : 0))
      error.value = e.message
    }
  } finally {
    if (current()) setPending('')
  }
}

async function verify() {
  now.value = Date.now()
  if (pending.value === 'verify' || !challenge.value || expired.value || !validPhone.value || !validCode.value || verifySeconds.value) return
  const number = normalizedPhone.value
  setPending('verify')
  error.value = ''
  try {
    await verifyPhoneCode(number, challenge.value.id, code.value)
    challenge.value = null
    code.value = ''
    const restored = await auth.restore()
    if (active) emit(restored ? 'signed-in' : 'uncertain')
  } catch (e) {
    if (!e.status || e.status < 400 || e.status >= 500) {
      challenge.value = null
      code.value = ''
      if (active) emit('uncertain')
    } else {
      if (e.details?.code === 'PHONE_CHALLENGE_INVALID') challenge.value = null
      if (e.status === 429) setCooldown(verifyTimes, number, e.retryAfter || 60)
      code.value = ''
      error.value = e.message
    }
  } finally {
    setPending('')
  }
}
</script>

<template>
  <form class="phone-login" :aria-busy="Boolean(pending)" @submit.prevent="verify">
    <h1>手机号登录</h1>
    <p v-if="auth.serviceStatus?.phone_trial">目前仅限指定手机号试用。首次验证后自动注册，再次登录请用同一号码。</p>
    <p v-else>首次验证会自动注册。已有邮箱账号请用邮箱登录，积分不互通。</p>
    <label for="login-phone">手机号</label>
    <input id="login-phone" v-model="phone" type="tel" autocomplete="tel-national" maxlength="18"
      placeholder="中国大陆手机号" :disabled="Boolean(pending)" required>
    <label for="login-phone-code">短信验证码</label>
    <div class="code-row">
      <input id="login-phone-code" ref="codeInput" v-model.trim="code" type="text" inputmode="numeric"
        autocomplete="one-time-code" maxlength="6" placeholder="6 位验证码" :disabled="pending === 'verify'" required>
      <button type="button" :disabled="Boolean(pending) || !validPhone || seconds > 0" @click="send">
        {{ pending === 'send' ? '正在发送…' : seconds ? `${seconds} 秒后重发` : challenge ? '重新发送' : '获取验证码' }}
      </button>
    </div>
    <p v-if="expired" role="status">验证码已过期，请重新发送。</p>
    <p v-else-if="error === uncertainDelivery" role="status">{{ error }}</p>
    <p v-else-if="error" class="error" role="alert">{{ error }}</p>
    <button type="submit" class="primary" :disabled="pending === 'verify' || !challenge || expired || !validCode || verifySeconds > 0">
      {{ pending === 'verify' ? '正在登录…' : verifySeconds ? `${verifySeconds} 秒后重试` : '登录' }}
    </button>
    <p class="privacy">短信由阿里云发送。<a href="/privacy.html#phone-login">查看手机号登录隐私说明</a></p>
  </form>
</template>

<style scoped>
.phone-login{max-width:420px;display:grid;gap:10px;box-sizing:border-box;margin:14px auto;padding:20px;border:1px solid var(--paper-line);border-radius:10px;background:var(--ui-card);color:var(--paper-text)}
h1{font-size:24px;line-height:30px;margin:0}
p{font-size:13px;line-height:1.6;margin:0 0 4px;color:var(--paper-secondary)}
label{font-size:13px;font-weight:500}
input,button{height:38px;border:1px solid var(--paper-line);border-radius:7px;font:inherit;box-sizing:border-box;min-width:0}
input{width:100%;padding:0 10px;background:var(--paper-soft);color:var(--paper-text)}
button{padding:0 12px;background:var(--ui-card);color:var(--paper-text);font-size:14px;white-space:nowrap;cursor:pointer}
.code-row{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px}
.primary{border-color:var(--ui-accent);background:var(--ui-accent);color:#fff;margin-top:4px}
.primary:hover:not(:disabled){border-color:var(--ui-accent-hover);background:var(--ui-accent-hover)}
button:disabled{opacity:.55;cursor:default}
.error{color:var(--ui-error)}
.privacy a{color:var(--paper-link)}
</style>
