<script setup>
import VoucherRedeem from '@/components/VoucherRedeem.vue'
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth.js'
import { signupBonusCopy } from '@/utils/articlePricing.js'
import { account, accountAction } from '@/api/auth.js'
import { accountDestination } from '@/auth/navigation.js'
import { useMe } from '@/composables/useMe.js'
import { pendingPasswordNotice } from '@/auth/securityOperation.js'
import { ledgerEntryText, requestStatusText } from '@/auth/accountPresentation.js'
import { usernameError } from '@/auth/username.js'
import { videoPath, videoKey } from '@/utils/videoLinks.js'
import PluginConnectionCard from '@/components/PluginConnectionCard.vue'
import { useTheme } from '@/composables/useTheme.js'
const { theme, setTheme } = useTheme()
const me = useMe()
const auth = useAuthStore(), route = useRoute(), router = useRouter()
const securityChanged = ref(false), sessionClosed = ref(false)
const pendingSecurity = ref(null), recoveryPassword = ref(''), securitySuccessMessage = ref('安全操作已成功，旧会话与插件授权已撤销。请重新登录，原账号资产保留。')
const data = ref(null), error = ref(''), message = ref(''), busy = ref(false), loading = ref(false)
const username = ref(''), currentPassword = ref(''), newPassword = ref(''), newEmail = ref('')
const now = ref(Date.now())
const resendSeconds = computed(() => Math.max(0, Math.ceil((auth.resendAt - now.value) / 1000)))
const pluginRequested = computed(() => route.query.plugin_connect === '1' || route.hash === '#plugin-connection')
const returnTo = computed(() => {
  if (pluginRequested.value) return null
  const destination = accountDestination(route.query.returnTo)
  return destination !== '/me' ? destination : null
})
const records = computed(() => [
  ...(data.value?.requests?.analysis || []).map(row => ({ ...row, recordType: row.kind === 'paragraph_summary' ? '分段概要申请' : '分析申请' })),
  ...(data.value?.requests?.motion || []).map(row => ({ ...row, recordType: '动画申请' })),
])

const formatDate = iso => iso ? new Date(iso).toLocaleString('zh-CN') : ''
let timer
onMounted(() => { timer = setInterval(() => { now.value = Date.now() }, 1000); load() })
onUnmounted(() => clearInterval(timer))
async function load() {
  if (loading.value) return
  loading.value = true; error.value = ''
  try { data.value = await account(); pendingSecurity.value = data.value.pending_security_operation || null } catch(e) { error.value = e.message }
  finally { loading.value = false }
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
<section class="account">
  <h2>我的账号</h2>
  <p v-if="returnTo && auth.user?.email_verified && !auth.user?.username_required"><RouterLink :to="returnTo">返回刚才的阅读页面</RouterLink>（不会自动购买或申请生成）</p>
  <p v-if="auth.loading || loading" role="status">正在读取账号…</p>
  <p v-if="error || auth.error" role="alert" class="err">{{ error || auth.error }}</p>
  <p v-if="message || auth.notice" role="status">{{ message || auth.notice }}</p>
  <p v-if="securityChanged && !sessionClosed"><button :disabled="busy" @click="closeOldSession">{{ busy ? '正在结束旧会话…' : '重试结束旧会话' }}</button></p><p v-else-if="!auth.isLoggedIn">请<RouterLink to="/auth">重新登录</RouterLink>。</p>
  <template v-else>
  <PluginConnectionCard v-if="pluginRequested" :key="route.fullPath" />
  <VoucherRedeem @redeemed="load" />
  <button :disabled="auth.loading" @click="logout">{{ auth.phase || '退出登录' }}</button>
  <section class="panel"><h3>账号与安全</h3>
    <p>用户名：{{ auth.user?.username || '尚未补全' }}（注册后不可修改）</p>
    <p>{{ auth.user?.email || '邮箱未读取' }} · {{ auth.user?.email_verified ? '邮箱已验证' : '邮箱尚未验证' }}</p>
    <form v-if="auth.user?.username_required" @submit.prevent="securityAction('username')">
      <p>请为现有账号补选唯一用户名，原余额、流水和任务保留。</p>
      <label>用户名<input v-model="username" required minlength="3" maxlength="24" pattern="[A-Za-z0-9_]+" autocomplete="username" /></label>
      <button :disabled="busy">{{ busy ? '正在保存…' : '保存用户名' }}</button>
    </form>
    <div v-if="!auth.user?.email_verified"><p>邮箱验证后赠送 {{ signupBonusCopy(auth.serviceStatus?.signup_bonus_amount) }}（仅一次），验证前不能申请生成。</p><RouterLink to="/auth/verify-email">进入官方邮箱验证</RouterLink><button :disabled="auth.mailLoading || resendSeconds > 0" @click="auth.resendVerification()">{{ auth.mailLoading ? '正在发送…' : resendSeconds ? `${resendSeconds}秒后可重发` : '重新发送验证邮件' }}</button></div>
    <section v-if="pendingSecurity" class="pending-security" role="status"><h4>密码操作待继续处理</h4><p>{{ pendingPasswordNotice(pendingSecurity) }}</p><button v-if="!pendingSecurity.op_id" :disabled="loading" @click="load">重新读取待处理状态</button><form v-if="pendingSecurity.op_id" @submit.prevent="recoverPassword"><label>{{ pendingSecurity.password_changed === true ? '新密码（已更新）' : '当前实际可登录的密码' }}<input v-model="recoveryPassword" type="password" required autocomplete="current-password" /></label><button :disabled="busy">{{ busy ? '正在继续处理…' : '确认当前密码并继续处理旧会话' }}</button></form><p>若旧会话已失效，请先结束旧会话并登录同一账号，待处理记录会保留。</p><button :disabled="busy" @click="reloginForRecovery">结束旧会话后重新登录</button></section>
    <details v-if="!pendingSecurity"><summary>修改密码 / 换绑定邮箱</summary>
      <p>改密或完成换邮箱后，需要重新登录并重新授权插件。新邮箱验证前原邮箱仍有效。</p>
      <label>当前密码<input v-model="currentPassword" type="password" autocomplete="current-password" /></label>
      <form @submit.prevent="securityAction('password')"><label>新密码<input v-model="newPassword" type="password" required minlength="8" autocomplete="new-password" /></label><button :disabled="busy || !currentPassword">{{ busy ? '处理中…' : '确认修改密码' }}</button></form>
      <form @submit.prevent="securityAction('email-change')"><label>新邮箱<input v-model="newEmail" type="email" required autocomplete="email" /></label><button :disabled="busy || !currentPassword">{{ busy ? '处理中…' : '确认换邮箱 / 重发验证' }}</button></form>
      <p v-if="data?.pending_email">待验证新邮箱：{{ typeof data.pending_email === 'string' ? data.pending_email : data.pending_email.email || data.pending_email.new_email }}。{{ data.pending_email.mail_status || '' }}</p>
    </details>
  </section>
  <section class="panel"><h3>积分与流水</h3>
    <p class="balance">{{ data?.wallet?.available ?? '—' }} 点可用 · {{ data?.wallet?.held ?? '—' }} 点预占</p>
    <p>每次申请前显示本次 AI 处理费；成功项结算，失败或终止项退回预占。补充积分请联系管理员。</p>
    <button :disabled="loading" @click="load">刷新积分和申请</button>
    <p v-if="!data?.wallet?.entries?.length">暂无积分流水。</p>
    <div v-for="(entry,index) in data?.wallet?.entries || []" :key="entry.id || index" class="row"><span>{{ ledgerEntryText(entry, data?.user?.id ?? auth.user?.id) }}</span><span>{{ entry.amount > 0 ? '+' : '' }}{{ entry.amount }}</span><span>余额 {{ entry.balance_after }}</span><span>{{ entry.note }}</span><time>{{ formatDate(entry.created_at) }}</time></div>
  </section>
  <section class="panel"><h3>我的分析与动画申请</h3>
    <p v-if="!records.length">暂无分析或动画申请。</p>
    <div v-for="(record,index) in records" :key="record.recordType + (record.id || index)" class="row"><span>{{ record.recordType }}</span><span>{{ requestStatusText(record) }}</span><RouterLink v-if="videoKey(record)" :to="videoPath(record)">{{ record.video_title || record.bvid || record.target_bvid || '查看原文' }}</RouterLink><span v-else>{{ record.video_title || record.title || '申请记录' }}</span><time>{{ formatDate(record.created_at) }}</time></div>
  </section>
  <section class="panel"><h3>显示偏好</h3>
    <label>默认界面配色<select :value="theme" @change="setTheme($event.target.value)"><option value="warm-paper">暖纸阅读</option><option value="classic">经典粉蓝</option></select></label><label>名称显示<select :value="me.displayPref.value" @change="me.saveDisplayPref($event.target.value)"><option value="register">注册昵称</option><option value="bili">B站昵称（需已绑定）</option></select></label><label><span><input :checked="me.coverDefault.value" type="checkbox" @change="me.setCoverDefault($event.target.checked)" /> 默认显示视频封面</span></label></section>
  <PluginConnectionCard v-if="!pluginRequested" />
  </template>
</section>
</template>
<style scoped>
.account{padding:20px 0 60px;line-height:1.7;overflow-wrap:anywhere}.panel{background:var(--ui-card);border:1px solid var(--ui-line);border-radius:10px;padding:20px;margin:16px 0}.panel h3{margin-top:0}.balance{font-size:1.2rem;font-weight:700}form{display:grid;gap:10px;margin:16px 0;max-width:480px}label{display:grid;gap:6px}input,button{font:inherit;padding:10px 12px;border:1px solid var(--paper-line, #ddd);border-radius:8px;max-width:100%;box-sizing:border-box}button{background:var(--ui-card);color:var(--paper-accent-hover, #b3345b);cursor:pointer;margin:4px}button:disabled{opacity:.6;cursor:wait}.row{display:flex;flex-wrap:wrap;gap:12px;padding:10px;border-bottom:1px solid var(--paper-line, #eee);font-size:.875rem}.err{color:var(--ui-error)}a{color:var(--paper-link, #1677ff)}summary{cursor:pointer}details{margin-top:20px}p{font-size:.875rem}

.account{color:var(--paper-text, #25384f)}.panel{border-color:var(--paper-line, #e3e7ed);background:var(--ui-card)}.account h2{font-size:24px;line-height:30px;margin:0 0 16px}.panel h3{font-size:18px;line-height:26px;margin-bottom:12px}.account p{color:var(--paper-secondary, #64748b)}.account .err{color:var(--ui-error)}.account a{color:var(--paper-link, #009bd3)}.account input,.account select{height:38px;padding:7px 11px;border:1px solid var(--paper-line, #e3e7ed);border-radius:7px;background:var(--paper-soft, #fafbfc);color:var(--paper-text, #25384f);font:inherit;box-sizing:border-box;max-width:100%}.account input[type="checkbox"]{height:auto}.account button{min-height:38px;padding:7px 13px;border-color:var(--ui-accent);border-radius:7px;background:var(--ui-accent);color:white;font-size:14px}.account button:hover:not(:disabled){background:var(--ui-accent-hover);border-color:var(--ui-accent-hover)}.account label{font-size:13px;gap:5px}.account form{gap:14px}.row{border-color:var(--paper-line, #e3e7ed)}
</style>
