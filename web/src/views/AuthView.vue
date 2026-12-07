<script setup>
import { onMounted, onUnmounted, ref, watch, nextTick } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import React from 'react'
import { createRoot } from 'react-dom/client'
import { SuperTokensWrapper } from 'supertokens-auth-react'
import { getRoutingComponent } from 'supertokens-auth-react/ui'
import { EmailPasswordPreBuiltUI } from 'supertokens-auth-react/recipe/emailpassword/prebuiltui'
import { EmailVerificationPreBuiltUI, EmailVerification as OfficialEmailVerification } from 'supertokens-auth-react/recipe/emailverification/prebuiltui'
import { setAuthBridge, initialiseAccountSdk } from '@/auth/supertokens.js'
import { observeAuthRequests } from '@/auth/officialRequest.js'
import { accountPageDestination, accountDestination } from '@/auth/navigation.js'
import { useAuthStore } from '@/stores/auth.js'
import { signupBonusCopy } from '@/utils/articlePricing.js'
const target = ref(null)
const feedback = ref({ busy: false, message: '' })
const service = ref(null)
const error = ref('')
const recovering = ref(false)
const route = useRoute(), router = useRouter(), auth = useAuthStore()
let root, stop
async function checkService() {
  error.value = ''
  try { service.value = await auth.checkService() } catch (e) { error.value = e.message }
}
async function mount() {
  if (auth.accountsClosed) return
  initialiseAccountSdk()
  await nextTick()
  if (route.query.result === 'accepted') return
  setAuthBridge({ navigate: path => router.replace(path), afterAuth: async context => { await auth.restore(); if (context.createdNewUser && !auth.user?.email_verified) { auth.notice = '账号已创建，邮箱尚未验证。'; if (auth.user && !auth.user.email_verified && !await auth.resendVerification()) auth.notice = '账号已创建成功，邮箱尚未验证。验证邮件发送未确认，请稍后在账号页重试发信；无需重新注册。' }; return auth.isLoggedIn }, signedOut: () => { auth.user = null }, returnTo: route.query.returnTo ?? route.query.redirect })
  if (!root) root = createRoot(target.value)
  // 官方路由匹配要求rid=emailverification；站内无rid入口显式挂同一预制验证组件。
  const component = route.path === '/auth/verify-email' ? React.createElement(OfficialEmailVerification) : getRoutingComponent([EmailPasswordPreBuiltUI, EmailVerificationPreBuiltUI])
  root.render(React.createElement(SuperTokensWrapper, null, component))
}
async function recoverAccepted(relogin = false) {
  if (recovering.value) return
  recovering.value = true; error.value = ''
  try {
    if (relogin) {
      if (!await auth.finishSecurityChange()) throw new Error(auth.error || '旧会话退出结果尚未确认，请重试。')
      await router.replace({ path: '/auth', query: { redirect: accountDestination(route.query.returnTo ?? route.query.redirect) } })
    } else if (await auth.restore()) {
      await router.replace(accountPageDestination(route.query.returnTo ?? route.query.redirect))
    } else {
      error.value = auth.error || '登录状态仍未确认，请稍后重读，或结束旧会话后重新登录。'
    }
  } catch (e) { error.value = e.message }
  finally { recovering.value = false }
}

onMounted(() => { stop = observeAuthRequests(value => { feedback.value = value }); checkService().then(() => mount()) })
// show=signup由官方组件自己切换，不能重建React根清空读者刚填的字段。
watch([() => route.path, () => route.query.token, () => route.query.result], () => { root?.unmount(); root = undefined; mount() })
onUnmounted(() => { root?.unmount(); stop?.() })
</script>
<template>
  <section class="auth-page" :aria-busy="feedback.busy">
    <p v-if="auth.accountsClosed" role="status">测试期间暂未开放注册和登录；已有文章和动画仍可阅读。</p>
    <template v-if="!auth.accountsClosed">
    <p v-if="service && (!service.login_available || !service.email_available)" class="notice" role="status">{{ service.message || '账号或邮件服务暂不可用，请稍后重试。已有内容仍可阅读。' }}</p>
    <p v-if="error" class="notice" role="alert">{{ error }} <button @click="checkService">重新检查</button></p>
    <div v-if="route.query.result === 'accepted'" role="status"><p>账号请求已成功，但登录状态暂未读取完成。请重读账号，或结束旧会话后重新登录；不要重复注册。</p><button :disabled="recovering" @click="recoverAccepted()">{{ recovering ? '正在处理…' : '重新读取账号' }}</button><button :disabled="recovering" @click="recoverAccepted(true)">结束旧会话并重新登录</button></div>
    <p class="request-state" role="status" aria-live="polite">{{ feedback.message || '登录支持用户名或邮箱；注册邮箱须验证。提交不会自动购买或发起生成。' }}</p>
    <p v-if="route.path === '/auth/verify-email' || route.query.show === 'signup'" class="help">
      首次验证邮箱后赠送 {{ signupBonusCopy(service?.signup_bonus_amount) }}。
    </p>
    <div ref="target"></div>
    <p class="help">如果注册已提交但结果未知，请先尝试登录；不要重复注册。邮件未收到时请查看垃圾邮件，或稍后重发。</p>
    </template>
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
