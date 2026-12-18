<script setup>
import VoucherRedeem from '@/components/VoucherRedeem.vue'
import AccountArticles from '@/components/account/AccountArticles.vue'
import AccountPricing from '@/components/account/AccountPricing.vue'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth.js'
import { signupBonusCopy } from '@/utils/articlePricing.js'
import { account, accountAction } from '@/api/auth.js'
import { accountDestination, hasVerifiedIdentity } from '@/auth/navigation.js'
import { useCoverPreference } from '@/composables/useMe.js'
import { pendingPasswordNotice } from '@/auth/securityOperation.js'
import { accountCenterTab, accountDisplayName, formatAccountDate, ledgerEntryText, maskedAccountIdentity } from '@/auth/accountPresentation.js'
import { usernameError } from '@/auth/username.js'
import { updateDisplayPref, updateNickname } from '@/api/me.js'
import PluginConnectionCard from '@/components/PluginConnectionCard.vue'
import { useTheme } from '@/composables/useTheme.js'
const { theme, setTheme } = useTheme()
const { coverDefault, setCoverDefault } = useCoverPreference()
const auth = useAuthStore(), route = useRoute(), router = useRouter()
const securityChanged = ref(false), sessionClosed = ref(false)
const pendingSecurity = ref(null), recoveryPassword = ref(''), securitySuccessMessage = ref('安全操作已成功，旧会话与插件授权已撤销。请重新登录，原账号资产保留。')
const data = ref(null), error = ref(''), message = ref(''), busy = ref(false), loading = ref(false)
const username = ref(''), currentPassword = ref(''), newPassword = ref(''), newEmail = ref('')
const nickname = ref(auth.user?.nickname || ''), profileBusy = ref(false), profileError = ref(''), profileNotice = ref('')
const receiptBalance = ref(null), pluginStatus = ref('loading')
const hasEmail = computed(() => Boolean(auth.user?.email))
const phoneMasked = computed(() => auth.user?.phone_masked)
const displayName = computed(() => accountDisplayName(auth.user))
const identity = computed(() => maskedAccountIdentity(auth.user))
const verified = computed(() => hasVerifiedIdentity(auth.user))
const availableBalance = computed(() => receiptBalance.value ?? data.value?.wallet?.available ?? auth.user?.credits ?? '—')
const wallet = computed(() => data.value?.wallet)
const now = ref(Date.now())
const resendSeconds = computed(() => Math.max(0, Math.ceil((auth.resendAt - now.value) / 1000)))
const pluginRequested = computed(() => route.query.plugin_connect === '1' || route.hash === '#plugin-connection')
const pluginKey = computed(() => route.query.plugin_connect === '1' ? JSON.stringify(route.query.state ?? '') : 'account')
const pluginLabel = computed(() => ({ loading: '正在读取插件状态', connected: '插件已授权', disconnected: '插件未连接', unknown: '插件状态待确认' })[pluginStatus.value])
const needsSetup = computed(() => Boolean(auth.user && (auth.user.username_required || !verified.value || auth.user.pending_security_operation)))
const tabs = [['articles', '我的分析'], ['credits', '积分与插件'], ['settings', '账号设置']]
const activeTab = computed(() => accountCenterTab(route, needsSetup.value))
const returnTo = computed(() => {
  if (pluginRequested.value) return null
  const destination = accountDestination(route.query.returnTo)
  return destination !== '/me' ? destination : null
})
const chargeLabel = { P: '分段概要', A: '全文梳理', B: '专题解读', MOTION: '重点逻辑动画' }
const number = new Intl.NumberFormat('zh-CN')
const points = value => Number.isSafeInteger(value) ? number.format(value) : '—'
let timer, pendingLoad, pendingOwner

function tabLocation(tab, hash = '') {
  return { path: '/me', query: { ...route.query, tab }, hash }
}

function scrollVoucher() {
  if (route.hash === '#voucher-redeem') document.getElementById('voucher-redeem')?.scrollIntoView({ block: 'start' })
}

onMounted(() => {
  timer = setInterval(() => { now.value = Date.now() }, 1000)
  scrollVoucher()
  load()
})
onUnmounted(() => clearInterval(timer))
watch(() => route.hash, async hash => {
  if (hash === '#voucher-redeem') {
    await nextTick()
    scrollVoucher()
  }
}, { flush: 'post' })
watch(() => auth.user?.id, id => {
  data.value = null
  pendingSecurity.value = null
  receiptBalance.value = null
  nickname.value = auth.user?.nickname || ''
  currentPassword.value = ''; newPassword.value = ''; recoveryPassword.value = ''; newEmail.value = ''; username.value = ''
  profileNotice.value = ''; profileError.value = ''; pluginStatus.value = 'loading'
  if (id) load()
}, { flush: 'sync' })

function load() {
  const owner = auth.user?.id
  if (!owner) return Promise.resolve(false)
  if (pendingLoad && pendingOwner === owner) return pendingLoad
  pendingOwner = owner
  loading.value = true
  error.value = ''
  const request = account().then(result => {
    if (pendingLoad !== request || auth.user?.id !== owner || (result.user?.id != null && result.user.id !== owner)) return false
    data.value = result
    pendingSecurity.value = result.pending_security_operation || null
    return true
  }).catch(e => {
    if (pendingLoad === request && auth.user?.id === owner) error.value = e.message
    return false
  }).finally(() => {
    if (pendingLoad === request) {
      pendingLoad = null
      loading.value = false
    }
  })
  pendingLoad = request
  return request
}
async function refreshVoucherAccount() {
  if (pendingLoad) await pendingLoad
  const refreshed = await load()
  if (refreshed) receiptBalance.value = null
  return refreshed
}

async function saveProfile(preference, changeNickname = false) {
  if (profileBusy.value || !auth.user?.id) return
  const owner = auth.user.id
  const text = nickname.value.trim()
  profileError.value = ''; profileNotice.value = ''
  if (changeNickname && (!text || Array.from(text).length > 32)) {
    profileError.value = '请输入 1 到 32 个字符的昵称。'
    return
  }
  if (!changeNickname && preference === auth.user.display_pref) return
  profileBusy.value = true
  let nicknameSaved = false
  try {
    if (changeNickname) {
      const result = await updateNickname(text)
      if (result?.ok !== true || typeof result.nickname !== 'string' || !result.nickname) throw new Error('昵称保存结果尚未确认。')
      if (auth.user?.id !== owner) return
      auth.user = { ...auth.user, nickname: result.nickname }
      nickname.value = result.nickname
      nicknameSaved = true
    }
    if (auth.user?.display_pref !== preference) {
      const result = await updateDisplayPref(preference)
      if (result?.ok !== true || result.display_pref !== preference) throw new Error('名称显示更新结果尚未确认。')
      if (auth.user?.id !== owner) return
      auth.user = { ...auth.user, display_pref: preference }
    }
    profileNotice.value = changeNickname ? '昵称已保存，并用于显示。' : '显示名称已更新。'
  } catch (failure) {
    if (auth.user?.id === owner) profileError.value = nicknameSaved ? '昵称已保存，名称显示未确认，请在下方重试。' : failure.status === 401 ? '登录已失效，请重新登录后修改。' : '暂时无法确认保存结果，请稍后重试。'
  } finally { profileBusy.value = false }
}

function changeDisplayPreference(event) {
  const selected = event.target.value
  event.target.value = auth.user?.display_pref || 'register'
  saveProfile(selected)
}

async function logout() { if (await auth.logout()) router.push('/auth') }
async function closeOldSession() {
  busy.value = true
  try {
    message.value = '正在结束旧浏览器会话，原账号资产保留…'
    sessionClosed.value = await auth.finishSecurityChange()
    message.value = sessionClosed.value ? securitySuccessMessage.value : '旧浏览器会话退出结果尚未确认。服务端已返回的操作结果不变，请重试结束旧会话后重新登录。'
  } finally { busy.value = false }
}

async function recoverPassword() {
  if (busy.value || !pendingSecurity.value?.op_id) return
  busy.value = true; error.value = ''
  try {
    const result = await accountAction('security/password/recover', { op_id: pendingSecurity.value.op_id, current_password: recoveryPassword.value })
    recoveryPassword.value = ''
    if (result.status !== 'OK' || result.cleanup_pending !== false) throw new Error('恢复结果尚未确认，请稍后重新读取账号。')
    pendingSecurity.value = null
    securityChanged.value = true
    securitySuccessMessage.value = result.password_changed === true ? '密码已修改，会话处理已完成。请使用新密码重新登录，原账号资产保留。' : result.password_changed === false ? '密码未修改，安全状态处理已完成。请使用当前有效密码重新登录。' : '当前密码已确认，会话处理已完成。上次改密结果仍未知，请用当前已确认的密码重新登录。'
    await closeOldSession()
  } catch (e) {
    if (e.details?.op_id) { pendingSecurity.value = { ...pendingSecurity.value, ...e.details }; message.value = pendingPasswordNotice(pendingSecurity.value) }
    error.value = e.status === 401 || e.status === 403 ? '当前网页身份已失效或不符合恢复要求。请结束旧会话，用当前密码重新登录同一账号后继续。' : e.message
  } finally { busy.value = false }
}
async function reloginForRecovery() {
  securityChanged.value = true
  securitySuccessMessage.value = '旧浏览器会话已结束。密码操作的待处理状态仍保留在账号中，请重新登录同一账号后继续恢复。'
  await closeOldSession()
}

async function securityAction(kind) {
  if (busy.value) return
  message.value = ''; error.value = ''
  if (kind === 'username' && usernameError(username.value)) { error.value = usernameError(username.value); return }
  busy.value = true
  try {
    const body = kind === 'username' ? { username: username.value.trim() } : kind === 'password' ? { current_password: currentPassword.value, new_password: newPassword.value } : { current_password: currentPassword.value, new_email: newEmail.value.trim() }
    const result = await accountAction(kind === 'username' ? 'username' : 'security/' + kind, body)
    currentPassword.value = ''; newPassword.value = ''
    if (result.reauthenticate) {
      securityChanged.value = true
      await closeOldSession()
    } else {
      message.value = kind === 'username' ? '用户名已补全，原账号积分和历史保留。' : '新邮箱等待验证，验证前原邮箱仍有效。邮件发送状态请见下方，未确认时可重新输入密码后重发。'
      await auth.restore(); await load()
    }
  } catch(e) {
    error.value = e.message
    if (kind === 'password' && e.details?.password_changed === false && e.details.cleanup_pending === false) {
      pendingSecurity.value = null; message.value = pendingPasswordNotice(e.details)
    } else if (kind === 'password' && (e.details?.op_id || !e.status || e.status >= 500)) {
      const uncertain = { action: 'password_change', password_changed: null, cleanup_pending: true, ...e.details }
      pendingSecurity.value = uncertain; currentPassword.value = ''; newPassword.value = ''
      if (!e.details?.op_id) { await load(); pendingSecurity.value ||= uncertain }
      message.value = pendingPasswordNotice(pendingSecurity.value)
    }
    if (kind === 'email-change') await load()
  }
  finally { busy.value = false }
}
</script>
<template>
  <section class="account" aria-label="个人中心">
    <div v-if="(securityChanged && !sessionClosed) || !auth.isLoggedIn" class="panel session-panel">
      <p v-if="error || auth.error" role="alert" class="err">{{ error || auth.error }}</p>
      <p v-if="message || auth.notice" role="status">{{ message || auth.notice }}</p>
      <button v-if="securityChanged && !sessionClosed" :disabled="busy" @click="closeOldSession">{{ busy ? '正在结束旧会话…' : '重试结束旧会话' }}</button>
      <p v-else>请<RouterLink to="/auth">重新登录</RouterLink>。</p>
    </div>
    <div v-else class="account-layout">
      <aside class="panel account-profile">
        <div class="account-identity">
          <div class="account-initial" aria-hidden="true">{{ Array.from(displayName)[0] }}</div>
          <h1>{{ displayName }}</h1>
          <p><span v-if="identity">{{ identity }} · </span>{{ verified ? '已验证' : '待验证' }}</p>
        </div>
        <div class="side-balance">
          <span>可用积分</span>
          <strong>{{ availableBalance === '—' ? '—' : points(availableBalance) }}</strong>
          <RouterLink class="primary-link" :to="tabLocation('credits', '#voucher-redeem')" @click="scrollVoucher">充值与兑换</RouterLink>
        </div>
        <div class="side-links">
          <RouterLink :to="tabLocation('credits', '#plugin-connection')">
            <span class="plugin-dot" :class="{ connected: pluginStatus === 'connected' }" aria-hidden="true" />
            {{ pluginLabel }} ›
          </RouterLink>
          <RouterLink :to="tabLocation('settings')">编辑资料 ›</RouterLink>
        </div>
      </aside>

      <div class="panel account-main">
        <nav class="account-tabs" aria-label="个人中心页签">
          <RouterLink v-for="[key, label] in tabs" :key="key" :to="tabLocation(key)" :aria-current="activeTab === key ? 'page' : null">{{ label }}</RouterLink>
        </nav>
        <div v-if="returnTo || error || auth.error || message || auth.notice || needsSetup" class="account-notices">
          <p v-if="returnTo && verified && !auth.user?.username_required"><RouterLink :to="returnTo">返回刚才的阅读页面</RouterLink>，再次确认后才会申请生成。</p>
          <p v-if="needsSetup && activeTab !== 'settings'"><RouterLink :to="tabLocation('settings')">前往账号设置完成验证或安全操作</RouterLink></p>
          <p v-if="error || auth.error" role="alert" class="err">{{ error || auth.error }}</p>
          <p v-if="message || auth.notice" role="status">{{ message || auth.notice }}</p>
        </div>

        <AccountArticles
          v-show="activeTab === 'articles'" :key="auth.user.id"
          :active="activeTab === 'articles'" :user-id="auth.user.id"
        />
        <div v-show="activeTab === 'credits'" :key="'credits:' + auth.user.id" class="account-body credits-body">
          <PluginConnectionCard
            :key="pluginKey" :class="{ 'plugin-priority': pluginRequested }"
            @connection-status="pluginStatus = $event"
          />
          <section class="account-section balance-section">
            <div class="section-heading">
              <h2>积分明细</h2>
              <button type="button" :disabled="loading" @click="refreshVoucherAccount">{{ loading ? '正在刷新…' : '刷新积分和流水' }}</button>
            </div>
            <p>优先使用最早到期的赠分。赠分到账后 3 个月有效，充值积分长期有效。任务退回的积分沿用原来的有效期。</p>
            <dl class="balance-grid">
              <div><dt>赠送积分</dt><dd>{{ receiptBalance === null ? points(wallet?.gift_available) : '—' }}</dd><dd class="balance-caption" v-if="wallet?.expirations?.length && receiptBalance === null">最近到期 {{ formatAccountDate(wallet.expirations[0].expires_at) }}</dd></div>
              <div><dt>充值积分</dt><dd>{{ receiptBalance === null ? points(wallet?.paid_available) : '—' }}</dd><dd class="balance-caption">长期有效</dd></div>
              <div v-if="wallet?.other_available"><dt>其他余额</dt><dd>{{ receiptBalance === null ? points(wallet.other_available) : '—' }}</dd></div>
              <div><dt>任务预占</dt><dd>{{ points(wallet?.held) }}</dd></div>
            </dl>
            <p v-if="wallet?.expired_credits > 0">已到期的赠分 {{ points(wallet.expired_credits) }} 积分。</p>
            <details v-if="wallet?.expirations?.length && receiptBalance === null" class="expiry">
              <summary>查看各笔赠分的到期时间</summary>
              <ul><li v-for="(item, index) in wallet.expirations" :key="index">{{ points(item.amount) }} 积分 · <time :datetime="item.expires_at">{{ formatAccountDate(item.expires_at) }}</time>到期</li></ul>
            </details>
            <details v-if="wallet?.entries?.length" class="ledger">
              <summary>查看积分流水</summary>
              <p>显示最近 100 笔。申请时先预占，结算从预占中扣除，不会重复扣分。</p>
              <ul>
                <li v-for="(entry, index) in wallet.entries" :key="entry.id || index">
                  <div><strong><template v-if="chargeLabel[entry.segment]">{{ chargeLabel[entry.segment] }} · </template>{{ ledgerEntryText(entry, data?.user?.id ?? auth.user?.id, Boolean(phoneMasked)) }}</strong> <span v-if="entry.note">· {{ entry.note }}</span></div>
                  <div class="ledger-number"><strong v-if="entry.entry_type === 'settle' && Number.isSafeInteger(entry.charged)">实收 {{ points(entry.charged) }} 点</strong><strong v-else>{{ entry.amount > 0 ? '+' : '' }}{{ points(entry.amount) }}</strong><span>当时账面 {{ points(entry.balance_after) }}</span></div>
                  <time>{{ formatAccountDate(entry.created_at) }}</time>
                </li>
              </ul>
            </details>
            <p v-else-if="wallet && !loading">暂无积分流水。</p>
          </section>
          <VoucherRedeem :refresh-account="refreshVoucherAccount" @balance-change="receiptBalance = $event" />
          <AccountPricing :pricing="data?.pricing" />
        </div>

        <div v-show="activeTab === 'settings'" class="account-body settings-body">
          <section class="account-section">
            <h2>显示名称</h2>
            <p>昵称可随时修改，登录标识保持原样。</p>
            <form class="nickname-form" @submit.prevent="saveProfile('nickname', true)">
              <label>昵称<input v-model="nickname" required maxlength="64" autocomplete="nickname" placeholder="最多 32 个字符"></label>
              <button class="primary-button" :disabled="profileBusy">{{ profileBusy ? '正在保存…' : '保存昵称' }}</button>
            </form>
            <label class="preference">名称显示
              <select :value="auth.user?.display_pref || 'register'" :disabled="profileBusy" @change="changeDisplayPreference">
                <option value="register">登录标识</option>
                <option value="nickname" :disabled="!auth.user?.nickname">自定义昵称</option>
                <option value="bili" :disabled="!auth.user?.bili_name">B 站昵称（需已绑定）</option>
              </select>
            </label>
            <p v-if="profileError" role="alert" class="err">{{ profileError }}</p>
            <p v-if="profileNotice" role="status">{{ profileNotice }}</p>
          </section>
          <section class="account-section"><h2>账号与安全</h2>
            <p>用户名：{{ auth.user?.username || '尚未补全' }}（注册后不可修改）</p>
            <p v-if="phoneMasked">手机号 {{ phoneMasked }}<template v-if="hasVerifiedIdentity(auth.user)"> · 已验证</template></p>
            <p v-if="hasEmail">{{ auth.user.email }} · {{ auth.user.email_verified ? '邮箱已验证' : '邮箱尚未验证' }}</p>
            <form v-if="auth.user?.username_required" @submit.prevent="securityAction('username')">
              <p>请为现有账号补选唯一用户名，原余额、流水和任务保留。</p>
              <label>用户名<input v-model="username" required minlength="3" maxlength="24" pattern="[A-Za-z0-9_]+" autocomplete="username" /></label>
              <button :disabled="busy">{{ busy ? '正在保存…' : '保存用户名' }}</button>
            </form>
            <div v-if="hasEmail && !auth.user.email_verified"><p>邮箱验证后赠送 {{ signupBonusCopy(auth.serviceStatus?.signup_bonus_amount) }}（仅一次），验证前不能申请生成。</p><RouterLink to="/auth/verify-email">进入官方邮箱验证</RouterLink><button :disabled="auth.mailLoading || resendSeconds > 0" @click="auth.resendVerification()">{{ auth.mailLoading ? '正在发送…' : resendSeconds ? `${resendSeconds}秒后可重发` : '重新发送验证邮件' }}</button></div>
            <section v-if="hasEmail && pendingSecurity" class="pending-security" role="status"><h4>密码操作待继续处理</h4><p>{{ pendingPasswordNotice(pendingSecurity) }}</p><button v-if="!pendingSecurity.op_id" :disabled="loading" @click="load">重新读取待处理状态</button><form v-if="pendingSecurity.op_id" @submit.prevent="recoverPassword"><label>{{ pendingSecurity.password_changed === true ? '新密码（已更新）' : '当前实际可登录的密码' }}<input v-model="recoveryPassword" type="password" required autocomplete="current-password" /></label><button :disabled="busy">{{ busy ? '正在继续处理…' : '确认当前密码并继续处理旧会话' }}</button></form><p>若旧会话已失效，请先结束旧会话并登录同一账号，待处理记录会保留。</p><button :disabled="busy" @click="reloginForRecovery">结束旧会话后重新登录</button></section>
            <details v-if="hasEmail && !pendingSecurity"><summary>修改密码 / 换绑定邮箱</summary>
              <p>改密或完成换邮箱后，需要重新登录并重新授权插件。新邮箱验证前原邮箱仍有效。</p>
              <label>当前密码<input v-model="currentPassword" type="password" autocomplete="current-password" /></label>
              <form @submit.prevent="securityAction('password')"><label>新密码<input v-model="newPassword" type="password" required minlength="8" autocomplete="new-password" /></label><button :disabled="busy || !currentPassword">{{ busy ? '处理中…' : '确认修改密码' }}</button></form>
              <form @submit.prevent="securityAction('email-change')"><label>新邮箱<input v-model="newEmail" type="email" required autocomplete="email" /></label><button :disabled="busy || !currentPassword">{{ busy ? '处理中…' : '确认换邮箱 / 重发验证' }}</button></form>
              <p v-if="data?.pending_email">待验证新邮箱：{{ typeof data.pending_email === 'string' ? data.pending_email : data.pending_email.email || data.pending_email.new_email }}。{{ data.pending_email.mail_status || '' }}</p>
            </details>
          </section>
          <section class="account-section">
            <h2>阅读偏好</h2>
            <label class="preference">默认界面配色
              <select :value="theme" @change="setTheme($event.target.value)"><option value="warm-paper">暖纸阅读</option><option value="classic">经典粉蓝</option></select>
            </label>
            <label class="check"><input :checked="coverDefault" type="checkbox" @change="setCoverDefault($event.target.checked)"> 默认显示视频封面</label>
          </section>
          <button type="button" :disabled="auth.loading" @click="logout">{{ auth.phase || '退出登录' }}</button>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.account { padding:26px 0 22px; line-height:1.6; color:var(--ui-text); overflow-wrap:anywhere; }
.account-layout { display:grid; grid-template-columns:232px minmax(0, 1fr); align-items:start; gap:16px; }
.panel { background:var(--ui-card); border:1px solid var(--ui-line); border-radius:12px; }
.session-panel { padding:16px 24px; }
.account-profile { position:sticky; top:80px; padding:24px; }
.account-initial { display:grid; place-items:center; width:62px; height:62px; margin-bottom:14px; border-radius:50%; color:white; background:var(--ui-selected-ink, var(--ui-accent-hover)); font-family:Georgia, serif; font-weight:700; font-size:30px; }
.account h1 { margin:0; font-size:20px; line-height:1.4; }
.account h2 { margin:0 0 6px; font-size:18px; }
.account p { margin:6px 0 10px; color:var(--ui-secondary); font-size:.875rem; }
.account a { color:var(--ui-selected-ink, var(--ui-link)); }
.account .err { color:var(--ui-error); }
.side-balance { margin:22px 0 16px; padding:18px 0 20px; border-block:1px solid var(--ui-line); color:var(--ui-secondary); font-size:.8125rem; }
.side-balance strong { display:block; margin:1px 0 12px; color:var(--ui-text); font-size:40px; font-weight:650; line-height:1.25; font-variant-numeric:tabular-nums; letter-spacing:-1px; }
.side-balance .primary-link, .primary-button { display:inline-block; box-sizing:border-box; padding:8px 12px; border:1px solid transparent; border-radius:7px; background:var(--ui-action, var(--ui-accent-hover)); color:white; font-weight:650; text-align:center; text-decoration:none; }
.side-balance .primary-link { width:100%; }
.side-balance .primary-link:hover, .primary-button:hover:not(:disabled) { background:var(--ui-action-hover, var(--ui-accent)); }
.side-links { display:grid; gap:6px; font-size:.875rem; }
.side-links a { text-decoration:none; }
.side-links a:hover { text-decoration:underline; }
.plugin-dot { display:inline-block; width:.65em; height:.65em; margin-right:3px; border-radius:50%; background:var(--ui-muted); }
.plugin-dot.connected { background:var(--ui-success); }
.account-main { min-width:0; }
.account-tabs { display:flex; flex-wrap:wrap; gap:8px 30px; padding:0 25px; border-bottom:1px solid var(--ui-line); }
.account-tabs a { color:var(--ui-text); border-bottom:3px solid transparent; padding:16px 1px 13px; text-decoration:none; font-size:1rem; font-weight:650; }
.account-tabs a[aria-current="page"] { border-color:currentColor; color:var(--ui-selected-ink, var(--ui-accent-hover)); }
.account-notices:has(p) { padding:7px 25px; border-bottom:1px solid var(--ui-line); }
.account-body { padding:22px 25px; }
.credits-body { display:flex; flex-direction:column; gap:22px; }
.credits-body :deep(.plugin-connection) { order:2; margin:0; }
.credits-body :deep(.plugin-priority) { order:-1; }
.credits-body :deep(.voucher) { padding-top:0; }
.account-section + .account-section, .account-section + button { margin-top:22px; }
.settings-body .account-section + .account-section { padding-top:18px; border-top:1px solid var(--ui-line); }
.section-heading, .nickname-form { display:flex; flex-wrap:wrap; align-items:center; gap:8px 12px; justify-content:space-between; }
.section-heading h2 { margin:0; }
.account form { margin:10px 0 13px; }
.account label { display:grid; gap:5px; font-size:.875rem; }
.account input:not([type="checkbox"]), .account select { min-height:37px; box-sizing:border-box; max-width:100%; padding:7px 10px; border:1px solid var(--ui-line); border-radius:7px; background:var(--ui-soft); color:var(--ui-text); font:inherit; }
.account button { min-height:36px; padding:7px 11px; border:1px solid var(--ui-line); border-radius:7px; background:var(--ui-card); color:var(--ui-text); font:inherit; font-size:.875rem; cursor:pointer; }
.account button.primary-button { color:white; background:var(--ui-action, var(--ui-accent-hover)); }
.account button:hover:not(:disabled) { border-color:var(--ui-accent); }
.account button:disabled { opacity:.55; cursor:default; }
.nickname-form { justify-content:flex-start; align-items:end; }
.account .preference, .account .check { display:flex; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:8px; }
.account .preference select { margin-left:4px; }
.account .account-section form:not(.nickname-form) { display:grid; align-items:start; gap:8px; max-width:420px; }
.account .account-section form:not(.nickname-form) button { justify-self:start; }
.pending-security { margin-top:14px; padding:12px; border:1px solid var(--ui-line); border-radius:7px; }
.pending-security h4 { margin:0; }
.balance-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(137px, 1fr)); gap:9px; margin:12px 0; }
.balance-grid > div { padding:11px 13px; border-radius:8px; background:var(--ui-soft); }
.balance-grid dt { color:var(--ui-secondary); font-size:.875rem; }
.balance-grid dd { margin:0; font-size:1.4rem; font-weight:650; font-variant-numeric:tabular-nums; }
.balance-grid dd.balance-caption { font-size:.75rem; font-weight:400; color:var(--ui-secondary); }
.account summary { color:var(--ui-link); cursor:pointer; }
.account details { margin-top:8px; font-size:.875rem; }
.expiry li { margin:3px 0; color:var(--ui-secondary); }
.ledger ul { list-style:none; padding:0; margin:4px 0 0; }
.ledger li { display:grid; grid-template-columns:minmax(0,1fr) 6em auto; gap:6px 12px; align-items:center; border-bottom:1px solid var(--ui-line); padding:8px 0; color:var(--ui-secondary); font-size:.8125rem; }
.ledger-number { display:grid; font-variant-numeric:tabular-nums; }
.ledger strong { color:var(--ui-text); }
@media (max-width:767px) {
  .account { padding-top:12px; }
  .account-layout { grid-template-columns:minmax(0, 1fr); gap:12px; }
  .account-profile { position:static; display:flex; align-items:center; justify-content:space-between; gap:8px; padding:12px 14px; }
  .account-initial, .side-links { display:none; }
  .account h1 { font-size:17px; }
  .account-identity p { font-size:.75rem; }
  .side-balance { flex:0 0 auto; border:0; padding:0; margin:0; text-align:right; }
  .side-balance strong { display:inline; margin:0 0 0 6px; font-size:24px; letter-spacing:0; }
  .side-balance .primary-link { display:block; margin-top:4px; padding:4px 9px; }
  .account-tabs { gap:5px 10px; justify-content:space-around; padding-inline:10px; }
  .account-tabs a { font-size:.875rem; padding:12px 1px 9px; }
  .account-body, .account-notices:has(p) { padding-inline:14px; }
  .ledger li { grid-template-columns:minmax(0,1fr) auto; gap:2px 8px; }
  .ledger li time { grid-column:1 / -1; }
}
@media (max-width:480px) { .balance-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } }
</style>
