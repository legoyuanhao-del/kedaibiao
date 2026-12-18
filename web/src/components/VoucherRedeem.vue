<script setup>
import { computed, onMounted, ref } from 'vue'
import { get, post } from '@/api/client.js'
import { useAuthStore } from '@/stores/auth.js'

const props = defineProps({ refreshAccount: Function })
const emit = defineEmits(['redeemed', 'balance-change'])
const auth = useAuthStore()

const code = ref('')
const error = ref('')
const receipt = ref(null)
const submitting = ref(false)
const refreshing = ref(false)
const refreshFailed = ref(false)
const purchase = ref('')
const purchaseState = ref('loading')
const number = new Intl.NumberFormat('zh-CN')

const restriction = computed(() => {
  if (auth.accountsClosed) return '兑换暂未开放，请保管好已有卡密。'
  if (!(auth.user?.identity_verified ?? auth.user?.email_verified)) return '请先完成账号验证，再购买或兑换。'
  if (auth.user?.username_required) return '请先在本页补全用户名，再购买或兑换。'
  return ''
})
const busy = computed(() => submitting.value || refreshing.value)

onMounted(async () => {
  try {
    purchase.value = (await get('/ops-status')).voucher_purchase_url || ''
    purchaseState.value = 'loaded'
  } catch {
    purchaseState.value = 'unavailable'
  }
})

async function refreshAccount() {
  if (!props.refreshAccount) {
    emit('redeemed')
    return
  }
  refreshing.value = true
  refreshFailed.value = false
  try {
    refreshFailed.value = await props.refreshAccount() !== true
  } catch {
    refreshFailed.value = true
  } finally {
    refreshing.value = false
  }
}

async function redeem() {
  if (busy.value || restriction.value || !code.value.trim()) return
  const userId = auth.user.id
  submitting.value = true
  error.value = ''
  receipt.value = null
  refreshFailed.value = false
  try {
    const result = await post('/me/redemption', { code: code.value.trim(), expected_user_id: userId })
    if (result?.ok !== true || !Number.isInteger(result.amount) || !Number.isInteger(result.available_credits)) throw new Error()
    code.value = ''
    if (auth.user?.id !== userId) return
    receipt.value = result
    auth.user = { ...auth.user, credits: result.available_credits }
    emit('balance-change', result.available_credits)
  } catch (failure) {
    if (failure.code === 'VOUCHER_RATE_LIMIT') error.value = '尝试次数过多，请 15 分钟后再试。'
    else if (failure.code === 'VOUCHER_INVALID' || failure.status === 422) error.value = '卡密无效、已使用或已过期，请核对订单中的兑换码。'
    else if (failure.code === 'VOUCHER_ACCOUNT_CHANGED') error.value = '登录账号已切换，卡密未兑换。请刷新页面核对账号。'
    else if (failure.code === 'VOUCHER_VERIFICATION_REQUIRED') error.value = '请先完成账号验证，再兑换卡密。'
    else if (failure.code === 'VOUCHER_CONFIG_UNAVAILABLE' || failure.code === 'VOUCHER_CONFIG_UNSAFE') error.value = '兑换服务暂不可用，请保管好卡密并稍后再试。'
    else if (failure.status === 401) error.value = '登录已失效，请重新登录后兑换。'
    else if (failure.status === 403 || failure.status === 409) error.value = '当前账号暂无法兑换，请检查登录和验证状态。'
    else error.value = '暂时无法确认兑换结果。请先刷新账户查看积分和流水，再决定是否重试。'
  } finally {
    submitting.value = false
  }
  if (receipt.value) await refreshAccount()
}
</script>

<template>
  <section id="voucher-redeem" class="voucher">
    <h3>兑换 AI 处理费积分</h3>
    <p>已有兑换码可在此兑换。每张卡密只能使用一次。</p>
    <p v-if="restriction" role="status">{{ restriction }}</p>
    <p v-else>积分将充入当前账号 <strong>{{ auth.user.phone_masked || auth.user.username || auth.user.email }}</strong></p>
    <form class="voucher__form" @submit.prevent="redeem">
      <label>
        兑换码
        <input
          v-model="code" placeholder="XXXX-XXXX-XXXX-XXXX"
          autocomplete="off" autocapitalize="characters" :spellcheck="false" maxlength="100"
          required :disabled="Boolean(restriction) || busy"
        >
      </label>
      <button type="submit" :disabled="busy || Boolean(restriction) || !code.trim()">{{ submitting ? '正在兑换…' : '兑换积分' }}</button>
    </form>
    <p v-if="receipt" class="voucher__success" role="status">
      兑换成功，已到账 {{ number.format(receipt.amount) }} 积分。兑换后可用 {{ number.format(receipt.available_credits) }} 积分。
    </p>
    <p v-if="refreshing" role="status">正在刷新账户流水…</p>
    <p v-if="refreshFailed" role="status">
      积分已到账，账户流水暂未刷新。
      <button type="button" @click="refreshAccount">重新读取账户</button>
    </p>
    <p v-if="error" role="alert">{{ error }}</p>
    <div v-if="!restriction" class="voucher__purchase">
      <template v-if="purchase">
        <a :href="purchase" target="_blank" rel="noopener noreferrer">购买 AI 处理费积分卡密（新窗口）</a>
        <p>付款后从订单中复制兑换码，再回到这个页面粘贴兑换。</p>
      </template>
      <p v-else-if="purchaseState === 'loaded'">当前暂无购买入口，已有卡密可直接兑换。</p>
      <p v-else-if="purchaseState === 'unavailable'">暂时无法读取购买入口，已有卡密可直接兑换。</p>
    </div>
  </section>
</template>

<style scoped>
.voucher { padding: 18px 0; border-bottom: 1px solid var(--paper-line, #e2e8f0); scroll-margin-top: 96px; }
.voucher__form { display: flex; flex-wrap: wrap; align-items: end; gap: 8px; }
.voucher__form label { display: grid; gap: 4px; max-width: 100%; }
.voucher input { padding: 8px; max-width: 100%; box-sizing: border-box; font-family: monospace; }
.voucher button { padding: 8px 12px; }
.voucher__purchase { margin-top: 16px; }
.voucher__purchase p { margin-bottom: 0; }
.voucher__success { font-weight: 600; }
</style>
