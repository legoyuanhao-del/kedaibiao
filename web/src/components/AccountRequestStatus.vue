<script setup>
import { useAuthStore } from '@/stores/auth.js'

const auth = useAuthStore()
</script>

<template>
  <div class="account-request-status">
    <p v-if="auth.accountServicePhase === 'closed'" role="status">账号申请暂未开放，已有内容仍可查看。</p>
    <p v-else-if="auth.accountServicePhase === 'loading' || auth.loading" role="status">正在检查账号状态…</p>
    <template v-else-if="!auth.accountActionsReady">
      <p role="status">{{ auth.accountServicePhase === 'unknown' ? '账号状态尚未确认。' : '暂时无法确认账号状态。' }}</p>
      <button type="button" @click="auth.restore()">{{ auth.accountServicePhase === 'unknown' ? '检查账号状态' : '重新检查账号状态' }}</button>
    </template>
  </div>
</template>

<style scoped>
.account-request-status p { margin: 6px 0; }
.account-request-status button {
  min-height: 36px;
  padding: 5px 9px;
  border: 1px solid var(--ui-line);
  border-radius: 6px;
  background: var(--ui-card);
  color: var(--ui-text);
  font: inherit;
  cursor: pointer;
}
</style>
