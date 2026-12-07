<script setup>
import { computed, inject, ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth.js'

const auth = useAuthStore()
const router = useRouter()
const isMobile = inject('mobileReadOnly', ref(false))
async function logout() { if (await auth.logout()) router.push('/library') }

function maskPhone(phone) {
  const p = String(phone || '')
  if (!p) return ''
  if (p.length <= 7) return p
  return p.slice(0, 3) + '****' + p.slice(-2)
}

const displayName = computed(() => {
  if (!auth.user) return '我'
  if (auth.user.username) return auth.user.username
  const pref = auth.user.display_pref
  if (pref === 'bili' && auth.user.bili_name) return auth.user.bili_name
  if (pref === 'nickname' && auth.user.nickname) return auth.user.nickname
  if (auth.user.bili_name) return auth.user.bili_name
  if (auth.user.phone) return maskPhone(auth.user.phone)
  return '我'
})
</script>

<template>
  <div class="user-menu">
    <span v-if="auth.accountsClosed" role="status" style="font-size:12px;color:var(--paper-secondary, #64748b)">账号暂未开放</span>
    <button v-else-if="!auth.isLoggedIn" class="nav-btn" @click="router.push('/login')">
      登录
    </button>
    <template v-else-if="isMobile">
      <RouterLink to="/me" class="mobile-identity">{{ displayName }}</RouterLink>
      <button class="nav-btn" :disabled="auth.loading" @click="logout">{{ auth.phase === '正在退出登录…' ? '退出中…' : '退出' }}</button>
    </template>
    <p v-if="auth.error && auth.error.includes('退出结果尚未确认')" role="alert" class="logout-error">{{ auth.error }}</p>
    <RouterLink v-if="auth.isLoggedIn && !isMobile" to="/me" class="nav-btn avatar">
      {{ displayName }}
    </RouterLink>
  </div>
</template>

<style scoped>
.logout-error{position:absolute;right:0;top:100%;width:min(270px,75vw);font-size:.75rem;line-height:1.5;background:var(--ui-card);border:1px solid var(--paper-error, #f85f4e);color:var(--ui-error);padding:8px;z-index:60}
.mobile-identity{max-width:105px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:.8125rem}
.user-menu {
  position: relative;
  display: flex;
  align-items: center;
  gap: 6px;
}
.nav-btn {
  padding: 7px 15px;
  border-radius: 8px;
  font-size: 0.875rem;
  font-weight: 500;
  color: var(--ui-accent);
  background: none;
  border: 1px solid var(--ui-accent);
  cursor: pointer;
  min-width: 64px;
  text-decoration: none;
}
.nav-btn:hover {
  background: var(--ui-accent-soft);
}
.avatar {
  color: var(--ui-text);
  border-color: transparent;
  background: var(--ui-soft);
  min-width: 96px;
  max-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
}
.avatar:hover {
  background: var(--ui-line);
}
@media (max-width:767px){
  .user-menu{min-width:0;max-width:100%;flex:0 1 auto}
  .mobile-identity{min-width:0;flex:1 1 auto;display:block}
  .user-menu>.nav-btn{flex:0 0 auto;min-width:54px;box-sizing:border-box;padding:7px 10px;white-space:nowrap}
}
</style>
