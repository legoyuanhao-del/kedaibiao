<script setup>
defineProps({ ops: Object, kind: String, error: String })
</script>
<template>
 <div class="ops-queue" aria-live="polite">
  <p v-if="ops?.queues?.[kind]">当前排队 {{ ops.queues[kind].queued }} 人 · 处理中 {{ ops.queues[kind].processing }} 人</p>
  <p v-if="ops?.daily_limits_enabled && ops.limits[kind]">今日名额：{{ ops.limits[kind].limit ? `剩余 ${ops.limits[kind].remaining} / ${ops.limits[kind].limit}` : '不限' }} · 北京时间次日 0 点刷新</p>
  <p v-if="kind === 'motion' && ops?.motion_requests_enabled === false">{{ ops.motion_pause_notice || '动画申请暂时暂停，已有动画仍可正常播放。' }}</p>
  <p v-if="error">运营状态暂不可用，请稍后刷新。</p>
 </div>
</template>
<style scoped>.ops-queue{font-size:12px;color:#64748b;line-height:1.6}</style>
