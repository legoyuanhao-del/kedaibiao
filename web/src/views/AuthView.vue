<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import React from 'react'
import { createRoot } from 'react-dom/client'
import { SuperTokensWrapper } from 'supertokens-auth-react'
import { getRoutingComponent } from 'supertokens-auth-react/ui'
import { EmailPasswordPreBuiltUI } from 'supertokens-auth-react/recipe/emailpassword/prebuiltui'
import { EmailVerificationPreBuiltUI, EmailVerification as OfficialEmailVerification } from 'supertokens-auth-react/recipe/emailverification/prebuiltui'
import { setAuthBridge, initialiseAccountSdk } from '@/auth/supertokens.js'
import { observeAuthRequests } from '@/auth/officialRequest.js'
import { accountPageDestination, accountDestination, phoneLoginDestination } from '@/auth/navigation.js'
import { useAuthStore } from '@/stores/auth.js'
import { signupBonusCopy } from '@/utils/articlePricing.js'
import PhoneLogin from '@/components/PhoneLogin.vue'
const target = ref(null)
const feedback = ref({ busy: false, message: '' })
const service = ref(null)
const error = ref('')
const recovering = ref(false)
const phoneBusy = ref(false)
const route = useRoute(), router = useRouter(), auth = useAuthStore()
const returnTo = computed(() => route.query.returnTo ?? route.query.redirect)
const phoneRecovery = computed(() => route.query.result === 'phone-accepted')
const recovery = computed(() => phoneRecovery.value || route.query.result === 'accepted')
const mainLogin = computed(() => route.path === '/auth')
const phoneAvailable = computed(() => !auth.accountsClosed && service.value?.phone_available === true)
const emailAvailable = computed(() => !auth.accountsClosed && service.value?.login_available === true)
const emailSignupClosed = computed(() => mainLogin.value && service.value?.registration_available === false)
const emailRequested = computed(() => route.query.show === 'signup' ? !emailSignupClosed.value : route.query.method === 'email')
const showPhone = computed(() => mainLogin.value && !recovery.value && phoneAvailable.value && (!emailRequested.value || !emailAvailable.value))
const showEmail = computed(() => !recovery.value && emailAvailable.value && !showPhone.value)
const switchQuery = computed(() => ({ ...route.query, method: showPhone.value ? 'email' : undefined, show: undefined }))
let root, stop
async function checkService() {
  error.value = ''
  try { service.value = await auth.checkService() } catch (e) { error.value = e.message }
}
function mountEmail() {
  if (!showEmail.value || !target.value) return
  initialiseAccountSdk()
  setAuthBridge({ navigate: path => router.replace(path), afterAuth: async context => { await auth.restore(); if (context.createdNewUser && !auth.user?.email_verified) { auth.notice = '账号已创建，邮箱尚未验证。'; if (auth.user && !auth.user.email_verified && !await auth.resendVerification()) auth.notice = '账号已创建成功，邮箱尚未验证。验证邮件发送未确认，请稍后在账号页重试发信；无需重新注册。' }; return auth.isLoggedIn }, signedOut: () => { auth.user = null }, returnTo: returnTo.value })
  if (!root) root = createRoot(target.value)
  // 官方路由匹配要求rid=emailverification；站内无rid入口显式挂同一预制验证组件。
  const component = route.path === '/auth/verify-email' ? React.createElement(OfficialEmailVerification) : getRoutingComponent([EmailPasswordPreBuiltUI, EmailVerificationPreBuiltUI])
  root.render(React.createElement(SuperTokensWrapper, null, component))
}
function finishPhoneLogin() {
  auth.error = ''
  auth.notice = ''
  return router.replace(phoneLoginDestination(returnTo.value, auth.user))
}
function recoverPhoneLogin() {
  return router.replace({ path: '/auth', query: { ...route.query, result: 'phone-accepted' } })
}
async function recoverAccepted(relogin = false) {
  if (recovering.value) return
  recovering.value = true; error.value = ''
  try {
    if (relogin) {
      if (!await auth.finishSecurityChange()) throw new Error(auth.error || '旧会话退出结果尚未确认，请重试。')
      await router.replace({ path: '/auth', query: { redirect: accountDestination(returnTo.value), method: phoneRecovery.value ? undefined : 'email' } })
    } else if (await auth.restore()) {
      if (phoneRecovery.value) await finishPhoneLogin()
      else await router.replace(accountPageDestination(returnTo.value))
    } else {
      error.value = auth.error || '登录状态仍未确认，请稍后重读，或结束旧会话后重新登录。'
    }
  } catch (e) { error.value = e.message }
  finally { recovering.value = false }
}

onMounted(() => { stop = observeAuthRequests(value => { feedback.value = value }); checkService() })
// show=signup由官方组件自己切换，不能重建React根清空读者刚填的字段。
watch([showEmail, () => route.path, () => route.query.token], () => {
  root?.unmount()
  root = undefined
  mountEmail()
}, { flush: 'post' })
onUnmounted(() => { root?.unmount(); stop?.() })
</script>
<template>
  <section class="auth-page" :class="{ 'email-login-only': emailSignupClosed }" :aria-busy="feedback.busy || phoneBusy || recovering">
    <p v-if="error" class="notice" role="alert">{{ error }} <button @click="checkService">重新检查</button></p>
    <p v-if="!service && !error" role="status">正在检查登录服务…</p>
    <p v-else-if="service && auth.accountsClosed" role="status">测试期间暂未开放注册和登录；已有文章和动画仍可阅读。</p>
    <div v-else-if="recovery" role="status">
      <p>{{ phoneRecovery ? '短信登录结果尚未确认。请重新读取账号，或结束旧会话后重新登录。' : '账号请求已成功，但登录状态暂未读取完成。请重读账号，或结束旧会话后重新登录；不要重复注册。' }}</p>
      <button :disabled="recovering" @click="recoverAccepted()">{{ recovering ? '正在处理…' : '重新读取账号' }}</button>
      <button :disabled="recovering" @click="recoverAccepted(true)">结束旧会话并重新登录</button>
    </div>
    <PhoneLogin v-else-if="showPhone" @signed-in="finishPhoneLogin" @uncertain="recoverPhoneLogin" @busy="phoneBusy = $event" />
    <template v-else-if="showEmail">
      <p v-if="service && !service.email_available" class="notice" role="status">{{ service.message || '邮件服务暂不可用，请稍后重试。' }}</p>
      <p class="request-state" role="status" aria-live="polite">{{ feedback.message || (emailSignupClosed ? '已有账号可用用户名或邮箱登录。' : '登录支持用户名或邮箱；注册邮箱须验证。') }}</p>
      <p v-if="route.path === '/auth/verify-email' || route.query.show === 'signup'" class="help">
        首次验证邮箱后赠送 {{ signupBonusCopy(service?.signup_bonus_amount) }}。
      </p>
      <div ref="target"></div>
      <p class="help">邮件未收到时请查看垃圾邮件，或稍后重发。</p>
    </template>
    <p v-else-if="service" role="status">{{ service.message || '登录服务暂不可用，请稍后重试。已有内容仍可阅读。' }}</p>
    <p v-if="mainLogin && phoneAvailable && emailAvailable && !recovery" class="method-switch">
      <button type="button" :disabled="phoneBusy || feedback.busy" @click="router.replace({ path: '/auth', query: switchQuery })">
        {{ showPhone ? '使用邮箱或用户名登录' : '使用手机号登录' }}
      </button>
    </p>
  </section>
</template>
<style scoped>
.auth-page{width:100%;max-width:500px;min-width:0;box-sizing:border-box;margin:36px auto;padding:0 12px;min-height:430px}.notice,.request-state,.help{line-height:1.7;font-size:.875rem;overflow-wrap:anywhere}.notice{color:var(--ui-error)}.request-state{color:var(--paper-text, #444)}.help{color:var(--ui-secondary)}button{padding:6px 12px;border:1px solid var(--paper-line, #ddd);border-radius:6px;background:var(--ui-card)}
/* 官方窄屏默认95vw以整个视窗计宽；本页还在主布局内，须按父容器收缩。 */
.auth-page :deep([data-supertokens~="container"]){width:100%;max-width:420px;min-width:0;box-sizing:border-box;margin-left:auto;margin-right:auto}
.auth-page :deep([data-supertokens~="row"]){min-width:0;box-sizing:border-box}
.auth-page :deep([data-supertokens~="inputWrapper"]),.auth-page :deep(input){min-width:0;max-width:100%;box-sizing:border-box}
@media(max-width:440px){.auth-page :deep([data-supertokens~="row"]){width:calc(100% - 32px)}}
/* 与阅读页共用品牌粉、全文青蓝和浅色卡片体系；仅覆盖账号组件。 */
.auth-page{color:var(--paper-text, #25384f);margin-top:24px;margin-bottom:24px}
.method-switch{text-align:center}.method-switch button{color:var(--paper-link);border:0;background:none;font:inherit;font-size:14px;cursor:pointer}.method-switch button:disabled{opacity:.6;cursor:default}
.auth-page .request-state,.auth-page .help{color:var(--paper-secondary, #64748b);font-size:13px;line-height:1.6;margin:10px 0}
.auth-page :deep([data-supertokens~="container"]){
  --palette-primary:var(--auth-accent-rgb);--palette-primaryBorder:var(--auth-accent-rgb);
  --palette-background:var(--auth-card-rgb);--palette-inputBackground:var(--auth-input-rgb);--palette-inputBorder:var(--auth-line-rgb);
  --palette-textTitle:var(--auth-text-rgb);--palette-textLabel:var(--auth-text-rgb);--palette-textInput:var(--auth-text-rgb);
  --palette-textPrimary:var(--auth-secondary-rgb);--palette-textGray:var(--auth-secondary-rgb);--palette-textLink:var(--auth-link-rgb);
  --palette-superTokensBrandingBackground:var(--auth-input-rgb);--palette-superTokensBrandingText:var(--auth-secondary-rgb);
  --font-size-0:13px;--font-size-1:14px;--font-size-2:15px;--font-size-3:20px;--font-size-4:24px;--font-size-5:24px;
  font-family:inherit;border:1px solid var(--paper-line, #e3e7ed);border-radius:10px;box-shadow:0 1px 3px var(--paper-shadow, rgba(37,56,79,.04));margin-top:14px;margin-bottom:14px;
}
.auth-page :deep([data-supertokens~="row"]){width:calc(100% - 40px);padding-top:20px;padding-bottom:16px}
.auth-page :deep([data-supertokens~="headerTitle"]){font-size:24px;line-height:30px;letter-spacing:0;margin-bottom:8px}
.auth-page :deep([data-supertokens~="headerSubtitle"]){font-size:14px;line-height:22px;margin-bottom:14px}
.email-login-only :deep([data-supertokens~="headerSubtitle"]:has([data-supertokens~="link"])){display:none}
.auth-page :deep([data-supertokens~="formRow"]){padding-bottom:14px}
.auth-page :deep([data-supertokens~="label"]){font-size:13px;font-weight:500;line-height:20px}
.auth-page :deep([data-supertokens~="inputContainer"]){margin-top:5px}
.auth-page :deep([data-supertokens~="inputWrapper"]){height:38px;border-radius:7px}
.auth-page :deep([data-supertokens~="input"]){height:36px;font-family:inherit;letter-spacing:0;padding-left:11px}
.auth-page :deep([data-supertokens~="button"]){height:38px;font-family:inherit;border-radius:7px;font-size:14px;margin-top:4px}
.auth-page :deep([data-supertokens~="button"]:hover:not(:disabled)){background-color:var(--ui-accent-hover);border-color:var(--ui-accent-hover)}
.auth-page :deep([data-supertokens~="superTokensBranding"]){font-size:12px;letter-spacing:0;margin-top:8px}
@media(max-width:440px){.auth-page{margin-top:16px}.auth-page :deep([data-supertokens~="row"]){width:calc(100% - 32px);padding-top:18px}}
</style>
