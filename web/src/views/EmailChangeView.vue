<script setup>
import { ref } from 'vue'
import { useAuthStore } from '@/stores/auth.js'
import { rememberEmailChangeToken, emailChangeToken, clearEmailChangeToken } from '@/auth/emailChange.js'
import { accountAction } from '@/api/auth.js'
const auth = useAuthStore()
const message = ref('请确认当前登录的是需要换邮箱的账号。'), busy = ref(false), completed = ref(false), sessionClosed = ref(false)
// 令牌只在页面内存与原邮件链接中，不写入浏览器持久存储或登录redirect。
rememberEmailChangeToken(new URLSearchParams(window.location.search).get('token') || '')
const token = ref(emailChangeToken())
if (token.value) window.history.replaceState(null, '', '/auth/change-email')
async function closeOldSession() {
  busy.value = true
  try {
    message.value = '邮箱已更新，原账号资产保留。正在结束旧浏览器会话…'
    sessionClosed.value = await auth.finishSecurityChange()
    message.value = sessionClosed.value ? '邮箱已更新，原账号积分和历史保留。旧会话与插件授权已撤销，请重新登录。' : '邮箱已更新成功，但旧浏览器会话退出结果尚未确认。请重试结束旧会话，再重新登录。'
  } finally { busy.value = false }
}

async function confirm() {
  if (busy.value) return
  busy.value = true
  try {
    const result = await accountAction('security/email-change/confirm', { token: token.value })
    if (result.status !== 'OK') throw new Error('验证尚未完成，请检查邮件链接。')
    token.value = ''; clearEmailChangeToken(); completed.value = true
    window.history.replaceState(null, '', '/auth/change-email')
    await closeOldSession()
  } catch (e) { message.value = e.message }
  finally { busy.value = false }
}
</script>
<template><section class="email-change"><p v-if="auth.accountsClosed" role="status">测试期间暂未开放注册和登录，账号验证与修改暂未开放。</p><template v-else><h2>确认新邮箱</h2><p role="status">{{ message }}</p><template v-if="completed"><button v-if="!sessionClosed" :disabled="busy" @click="closeOldSession">{{ busy ? '正在结束旧会话…' : '重试结束旧会话' }}</button><RouterLink v-else :to="{path:'/auth', query:{redirect:'/me'}}">重新登录</RouterLink></template><template v-else-if="token"><p v-if="!auth.isLoggedIn">请先登录原账号，再继续验证。刷新页面后需重新打开邮件链接。</p><button v-if="auth.isLoggedIn" :disabled="busy" @click="confirm">{{ busy ? '正在确认…' : '验证新邮箱并重新登录' }}</button></template><template v-else><p>验证信息已丢失或链接已失效，请在账号页重新申请验证邮件。</p></template><template v-if="!completed"><RouterLink v-if="token && !auth.isLoggedIn" :to="{path:'/auth', query:{redirect:'/auth/change-email'}}">前往登录并继续</RouterLink> · <RouterLink to="/me">返回我的账号</RouterLink></template></template></section></template>
<style scoped>.email-change{max-width:480px;margin:40px auto;padding:24px;background:white;border:1px solid #ddd;border-radius:12px;line-height:1.8}.email-change button{margin:8px;padding:10px;border:1px solid #ddd;border-radius:8px}a{color:#1677ff}
.email-change{color:#25384f;border-color:#e3e7ed;background:#fff;margin-top:24px;padding:22px;box-sizing:border-box}.email-change h2{font-size:24px;line-height:30px;margin:0 0 12px}.email-change p{font-size:14px;line-height:1.7;color:#64748b;margin:12px 0}.email-change a{color:#009bd3;font-size:14px}.email-change button{min-height:38px;padding:7px 13px;background:#fb7299;color:#fff;border-color:#fb7299;font:inherit;font-size:14px;border-radius:7px;max-width:100%;box-sizing:border-box}.email-change button:disabled{opacity:.6}.email-change button:hover:not(:disabled){background:#e85d86;border-color:#e85d86}
</style>
