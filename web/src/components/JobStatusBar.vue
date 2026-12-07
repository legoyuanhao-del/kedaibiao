<script setup>
import { videoPath } from '@/utils/videoLinks.js'
import { ref, onMounted, onUnmounted } from 'vue'
import { RouterLink } from 'vue-router'
import { useJobStore } from '@/stores/jobs.js'

const jobStore = useJobStore()
const expanded = ref(false)
const now = ref(Date.now())
let ticker = null

onMounted(() => {
  ticker = setInterval(() => {
    now.value = Date.now()
  }, 1000)
})
onUnmounted(() => {
  if (ticker) clearInterval(ticker)
})

function statusClass(status) {
  if (status === 'completed' || status === 'succeeded') return 'done'
  if (status === 'failed' || status === 'cancelled') return 'err'
  if (status === 'running') return 'running'
  return ''
}

function statusText(job) {
  if (job.status === 'completed' || job.status === 'succeeded') return '已完成'
  if (job.status === 'partial') return job.stage_label || '部分完成'
  if (job.status === 'failed') return '失败'
  if (job.status === 'cancelled') return '已取消'
  if (job.status === 'running') return job.stage_label || '运行中'
  return '排队中'
}

function formatId(id) {
  const s = String(id)
  return s.length > 8 ? s.slice(0, 8) + '…' : s
}

function parseUtcTime(value) {
  if (!value) return NaN
  const s = String(value)
  const iso = s.includes('T') ? s : `${s.replace(' ', 'T')}Z`
  return new Date(iso).getTime()
}

function formatElapsed(startedAt) {
  if (!startedAt) return ''
  const start = parseUtcTime(startedAt)
  if (Number.isNaN(start)) return ''
  const totalSeconds = Math.max(0, Math.floor((now.value - start) / 1000))
  const hours = Math.floor(totalSeconds / 3600)
  const minutes = Math.floor((totalSeconds % 3600) / 60)
  const seconds = totalSeconds % 60
  if (hours > 0) {
    return `${hours}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`
  }
  return `${minutes}:${String(seconds).padStart(2, '0')}`
}
</script>

<template>
  <div v-if="jobStore.jobs.length" class="job-bar">
    <div class="summary" @click="expanded = !expanded">
      <span v-if="jobStore.hasRunning" class="dot running" />
      <span v-else class="dot idle" />
      <span class="text">
        <template v-if="jobStore.hasRunning">
          运行中 {{ jobStore.activeJobs.length }} 个任务
        </template>
        <template v-else>
          暂无运行中任务
        </template>
        <template v-if="jobStore.failedJobs.length">
          · {{ jobStore.failedJobs.length }} 个失败
        </template>
        <span v-if="jobStore.pollingError && jobStore.hasRunning" class="retry-note">· 连接暂时不可用，仍在自动重试</span>
      </span>
      <span class="chevron">{{ expanded ? '▾' : '▸' }}</span>
    </div>
    <div v-if="expanded" class="list">
      <div v-for="job in jobStore.jobs" :key="job.id" class="row">
        <span class="id">{{ formatId(job.id) }}</span>
        <span class="label">{{ job.label || job.kind || job.type || '任务' }}</span>
        <span :class="['status', statusClass(job.status)]">{{ statusText(job) }}</span>
        <span v-if="job.poll_error && (job.status === 'queued' || job.status === 'running')" class="retry-note" :title="job.poll_error">连接暂时不可用，仍在自动重试</span>
        <span v-if="job.stage_label && job.status === 'running'" class="stage">{{ job.stage_label }} · 已运行 {{ formatElapsed(job.started_at) }}</span>
        <span v-if="job.video_id || job.video_bvid" class="target">
          <RouterLink :to="videoPath(job)">查看视频</RouterLink>
        </span>
        <button
          v-if="job.status === 'failed' || job.status === 'cancelled' || job.status === 'completed' || job.status === 'succeeded'"
          class="dismiss"
          @click.stop="jobStore.dismissJob(job.id)"
        >
          ×
        </button>
      </div>
      <div v-if="jobStore.failedJobs.length" class="actions">
        <button class="clear" @click="jobStore.clearFinished()">清除已完成/失败任务</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.job-bar {
  position: fixed;
  bottom: 0;
  left: 0;
  right: 0;
  top: auto;
  z-index: 50;
  background: var(--ui-card);
  border-top: 1px solid var(--ui-line);
  font-size: 0.8125rem;
}
.summary {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 24px;
  cursor: pointer;
  color: var(--ui-secondary);
}
.summary:hover {
  background: var(--ui-soft);
}
.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--ui-muted);
}
.dot.running {
  background: var(--ui-second);
  animation: pulse 1.4s infinite;
}
@keyframes pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.4;
  }
}
.text {
  flex: 1;
}
.retry-note {
  color: var(--paper-link, #b27616);
}
.chevron {
  color: var(--ui-muted);
}
.list {
  padding: 0 24px 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 10px;
  border: 1px solid var(--ui-line);
  border-radius: 6px;
  background: var(--ui-soft);
}
.id {
  font-family: ui-monospace, monospace;
  color: var(--ui-muted);
  min-width: 70px;
}
.label {
  min-width: 80px;
  color: var(--ui-text);
}
.status {
  font-size: 0.75rem;
  padding: 2px 6px;
  border-radius: 4px;
  background: var(--ui-card);
  color: var(--ui-muted);
}
.status.running {
  background: var(--ui-secondary-soft);
  color: var(--ui-second);
}
.status.done {
  background: var(--paper-success-soft, #e6f4ea);
  color: var(--ui-success);
}
.status.err {
  background: var(--paper-accent-soft, #ffe6e6);
  color: var(--paper-error, #f85f4e);
}
.stage {
  color: var(--ui-secondary);
  flex: 1;
}
.target a {
  color: var(--ui-second);
  text-decoration: none;
}
.target a:hover {
  text-decoration: underline;
}
.dismiss {
  border: none;
  background: none;
  color: var(--ui-muted);
  cursor: pointer;
  font-size: 1.0rem;
  line-height: 1;
}
.dismiss:hover {
  color: var(--paper-error, #f85f4e);
}
.actions {
  display: flex;
  justify-content: flex-end;
}
.clear {
  border: none;
  background: none;
  color: var(--ui-muted);
  font-size: 0.75rem;
  cursor: pointer;
}
.clear:hover {
  color: var(--ui-secondary);
}
</style>
