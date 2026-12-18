<script setup>
import { computed, inject, ref } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth.js'
import { accountDisplayName } from '@/auth/accountPresentation.js'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()
const isMobile = inject('mobileReadOnly', ref(false))
async function logout() { if (await auth.logout()) router.push('/library') }
function login() {
  const redirect = route.path.startsWith('/video/') ? route.fullPath : undefined
  return router.push({ path: '/login', query: { redirect } })
}

const displayName = computed(() => accountDisplayName(auth.user))
</script>

<template>
  <div class="user-menu">
    <button v-if="!auth.accountActionsReady && auth.accountServicePhase !== 'closed'" class="nav-btn"
      :disabled="auth.loading || auth.accountServicePhase === 'loading'" @click="auth.restore()">
      {{ auth.loading || auth.accountServicePhase === 'loading' ? '正在检查账号…' : auth.accountServicePhase === 'unknown' ? '检查账号状态' : '账号状态读取失败，重试' }}
    </button>
    <span v-else-if="auth.accountsClosed" role="status" style="font-size:12px;color:var(--paper-secondary, #64748b)">账号暂未开放</span>
    <button v-else-if="!auth.isLoggedIn" class="nav-btn" @click="login">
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
