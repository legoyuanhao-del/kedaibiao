<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { scanBackfill, runBackfill, pauseBackfill, getBackfillStatus } from '@/api/admin.js'

const CATEGORIES = [
  { key: 'rejectedSummary', label: '拒答全文梳理' },
  { key: 'rejectedAnalysis', label: '拒答专题解读' },
  { key: 'missingCards', label: '有分析但 0 观点卡' },
]

const report = ref(null)
const state = ref(null)
const loading = ref(false)
const running = ref(false)
const error = ref('')
const selectedCategories = ref(new Set(CATEGORIES.map((c) => c.key)))
const selectedVideoIds = ref(new Set())
let pollTimer = null

function categoryVideos(categoryKey) {
  if (!report.value) return []
  if (categoryKey === 'rejectedSummary') {
    return (report.value.rejectedSummary?.videos || []).map((v) => ({ ...v, category: 'rejectedSummary', categoryLabel: '拒答全文梳理' }))
  }
  if (categoryKey === 'rejectedAnalysis') {
    return (report.value.rejectedAnalysis?.videos || []).map((v) => ({ ...v, category: 'rejectedAnalysis', categoryLabel: '拒答专题解读' }))
  }
  if (categoryKey === 'missingCards') {
    return (report.value.missingCards?.videos || []).map((v) => ({ ...v, category: 'missingCards', categoryLabel: '缺观点卡' }))
  }
  return []
}

const allEligibleVideos = computed(() => {
  const list = []
  const seen = new Set()
  for (const key of selectedCategories.value) {
    for (const v of categoryVideos(key)) {
      if (seen.has(v.videoId)) continue
      seen.add(v.videoId)
      list.push(v)
    }
  }
  return list.sort((a, b) => a.videoId - b.videoId)
})

const videosToRun = computed(() => {
  if (selectedVideoIds.value.size === 0) return allEligibleVideos.value
  return allEligibleVideos.value.filter((v) => selectedVideoIds.value.has(v.videoId))
})

async function loadScan() {
  loading.value = true
  error.value = ''
  try {
    const categories = Array.from(selectedCategories.value)
    report.value = await scanBackfill({ categories })
  } catch (e) {
    error.value = e.message || '扫描失败'
  } finally {
    loading.value = false
  }
}

async function loadStatus() {
  try {
    const data = await getBackfillStatus()
    state.value = data.state
    running.value = data.state?.status === 'running'
    if (!running.value) {
      stopPolling()
      if (data.state?.status === 'completed') {
        await loadScan()
      }
    }
  } catch (e) {
    console.error(e)
  }
}

function startPolling() {
  stopPolling()
  pollTimer = window.setInterval(() => loadStatus(), 2000)
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

function toggleCategory(key) {
  const next = new Set(selectedCategories.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  selectedCategories.value = next
  // 类别变化后刷新扫描，同时保留仍在范围内的勾选
  loadScan()
}

function isVideoSelected(videoId) {
  return selectedVideoIds.value.has(videoId)
}

function toggleVideo(videoId) {
  const next = new Set(selectedVideoIds.value)
  if (next.has(videoId)) next.delete(videoId)
  else next.add(videoId)
  selectedVideoIds.value = next
}

function selectAllVisible() {
  selectedVideoIds.value = new Set(allEligibleVideos.value.map((v) => v.videoId))
}

function clearSelection() {
  selectedVideoIds.value = new Set()
}

async function start() {
  // 暂停后继续：沿用已有队列，不重建，保留进度
  if (state.value?.status === 'paused') {
    error.value = ''
    try {
      const data = await runBackfill({})
      state.value = data.state
      running.value = true
      startPolling()
    } catch (e) {
      error.value = e.message || '继续失败'
    }
    return
  }

  if (videosToRun.value.length === 0) {
    error.value = '请先选择要补救的视频'
    return
  }
  error.value = ''
  try {
    const payload = {
      categories: Array.from(selectedCategories.value),
      video_ids: selectedVideoIds.value.size ? Array.from(selectedVideoIds.value) : undefined,
    }
    const data = await runBackfill(payload)
    state.value = data.state
    running.value = true
    startPolling()
  } catch (e) {
    error.value = e.message || '启动失败'
  }
}

async function pause() {
  try {
    await pauseBackfill()
    await loadStatus()
  } catch (e) {
    error.value = e.message || '暂停失败'
  }
}

async function restart() {
  if (!window.confirm('确定重新扫描并新建队列？当前未完成的进度将被覆盖。')) return
  error.value = ''
  try {
    const payload = {
      restart: true,
      categories: Array.from(selectedCategories.value),
      video_ids: selectedVideoIds.value.size ? Array.from(selectedVideoIds.value) : undefined,
    }
    const data = await runBackfill(payload)
    state.value = data.state
    running.value = true
    startPolling()
  } catch (e) {
    error.value = e.message || '重启失败'
  }
}

const statusText = computed(() => {
  const s = state.value?.status
  if (s === 'running') return '运行中'
  if (s === 'paused') return '已暂停'
  if (s === 'completed') return '已完成'
  return '空闲'
})

const progress = computed(() => {
  if (!state.value?.queue?.length) return 0
  return Math.min(100, Math.round((state.value.currentIndex / state.value.queue.length) * 100))
})

const stats = computed(() => {
  const results = state.value?.results || []
  let ok = 0
  let fail = 0
  let skipped = 0
  results.forEach((r) => {
    ok += (r.ok || []).length
    fail += (r.fail || []).length
    skipped += (r.skipped || []).length
  })
  return { ok, fail, skipped, total: state.value?.queue?.length || 0 }
})

const currentItem = computed(() => {
  if (!state.value?.queue?.length || state.value.currentIndex >= state.value.queue.length) return null
  return state.value.queue[state.value.currentIndex]
})

const batchInfo = computed(() => {
  if (!state.value?.queue?.length || !currentItem.value) return ''
  const batchSize = state.value.batchSize || 5
  const batchNo = Math.floor(state.value.currentIndex / batchSize) + 1
  const totalBatches = Math.ceil(state.value.queue.length / batchSize)
  return `第 ${batchNo}/${totalBatches} 批`
})

onMounted(async () => {
  await loadScan()
  await loadStatus()
  if (running.value) startPolling()
})

onUnmounted(() => {
  stopPolling()
})
</script>

<template>
  <div class="remediation-panel">
    <h3>存量补救</h3>
    <p class="hint">
      扫描全库，分批修复「拒答污染 / 缺观点卡」。每 5 个视频串行跑，失败自动重试，支持暂停后继续。
    </p>

    <div class="toolbar">
      <button class="btn" :disabled="loading" @click="loadScan">
        {{ loading ? '扫描中…' : '扫描' }}
      </button>
      <button
        v-if="!running && state?.status !== 'paused'"
        class="btn primary"
        :disabled="loading || videosToRun.length === 0"
        @click="start"
      >
        开始补救 ({{ videosToRun.length }})
      </button>
      <button v-if="running" class="btn" @click="pause">暂停</button>
      <button
        v-if="state?.status === 'paused'"
        class="btn primary"
        @click="start"
      >
        继续 ({{ videosToRun.length }})
      </button>
      <button class="btn ghost" @click="restart">重新扫描</button>
    </div>

    <div v-if="error" class="err-msg">{{ error }}</div>

    <!-- 类别过滤 -->
    <div v-if="report" class="category-filter">
      <label
        v-for="c in CATEGORIES"
        :key="c.key"
        class="category-checkbox"
        :class="{ off: !selectedCategories.has(c.key) }"
      >
        <input
          type="checkbox"
          :checked="selectedCategories.has(c.key)"
          @change="toggleCategory(c.key)"
        />
        <span>{{ c.label }}</span>
        <span class="count">({{ report[c.key]?.count || 0 }})</span>
      </label>
    </div>

    <!-- 体检报告 / 勾选列表 -->
    <div v-if="report" class="report">
      <div class="selection-toolbar">
        <span class="meta">已选 {{ videosToRun.length }} 个 / 可见 {{ allEligibleVideos.length }} 个</span>
        <button class="btn mini" @click="selectAllVisible">全选可见</button>
        <button class="btn mini" @click="clearSelection">清空勾选</button>
      </div>

      <div class="version">观点卡最新版本：{{ report.latestVersion }}</div>

      <div class="video-lists">
        <div
          v-for="c in CATEGORIES.filter((x) => selectedCategories.has(x.key))"
          :key="c.key"
          class="details-block"
        >
          <div class="details-head">
            <span>{{ c.label }}（{{ report[c.key]?.count || 0 }}）</span>
            <button class="btn mini ghost" @click="categoryVideos(c.key).forEach((v) => toggleVideo(v.videoId))">
              反选
            </button>
          </div>
          <ul class="simple-list">
            <li v-for="v in categoryVideos(c.key)" :key="`${c.key}-${v.videoId}`">
              <input
                type="checkbox"
                :checked="selectedVideoIds.has(v.videoId)"
                @change="toggleVideo(v.videoId)"
              />
              <span class="bvid">{{ v.bvid }}</span>
              <span class="title">{{ v.title || '无标题' }}</span>
              <span v-if="v.summaryTypes?.length" class="meta">全文梳理 {{ v.summaryTypes.join('/') }}</span>

            </li>
          </ul>
        </div>
      </div>
    </div>

    <!-- 运行状态 -->
    <div v-if="state" class="status-board">
      <div class="status-head">
        <span class="status-pill" :class="state.status">{{ statusText }}</span>
        <span class="progress-text">{{ progress }}% · {{ state.currentIndex }}/{{ state.queue.length }}</span>
      </div>
      <div class="progress-bar">
        <div class="progress-fill" :style="{ width: progress + '%' }" />
      </div>
      <div v-if="currentItem" class="current">
        <span class="batch">{{ batchInfo }}</span>
        <span class="target">当前：{{ currentItem.bvid }} · {{ currentItem.title || '无标题' }}</span>
      </div>
      <div class="stats">
        <span class="ok">成功 {{ stats.ok }}</span>
        <span class="fail">失败 {{ stats.fail }}</span>
        <span class="skip">跳过 {{ stats.skipped }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.remediation-panel {
  font-size: 0.875rem;
}
.remediation-panel h3 {
  margin: 0 0 12px;
}
.hint {
  margin: 0 0 16px;
  font-size: 0.75rem;
  color: #9499a0;
}
.toolbar {
  display: flex;
  gap: 8px;
  margin-bottom: 16px;
  flex-wrap: wrap;
  align-items: center;
}
.btn {
  padding: 7px 14px;
  border-radius: 8px;
  border: 1px solid #e3e5e7;
  background: #fff;
  font-size: 0.8125rem;
  color: #61666d;
  cursor: pointer;
}
.btn.primary {
  background: #fb7299;
  border-color: #fb7299;
  color: #fff;
}
.btn.ghost {
  border: none;
  background: transparent;
}
.btn.mini {
  padding: 3px 8px;
  font-size: 0.75rem;
}
.btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.err-msg {
  color: #f85f4e;
  margin-bottom: 12px;
}
.category-filter {
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 16px;
}
.category-checkbox {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  border: 1px solid #e3e5e7;
  border-radius: 8px;
  background: #fff;
  cursor: pointer;
  font-size: 0.8125rem;
  color: #18191c;
}
.category-checkbox.off {
  opacity: 0.6;
  background: #f6f7f8;
}
.category-checkbox input {
  cursor: pointer;
}
.category-checkbox .count {
  color: #9499a0;
}
.selection-toolbar {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 12px;
}
.selection-toolbar .meta {
  font-size: 0.75rem;
  color: #9499a0;
  margin-right: auto;
}
.report {
  margin-bottom: 16px;
}
.version {
  font-size: 0.75rem;
  color: #9499a0;
  margin-bottom: 12px;
}
.video-lists {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.details-block {
  border: 1px solid #e3e5e7;
  border-radius: 8px;
  padding: 10px 12px;
}
.details-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 0.8125rem;
  color: #61666d;
  margin-bottom: 8px;
}
.simple-list {
  margin: 0;
  padding: 0;
  list-style: none;
  font-size: 0.75rem;
  color: #61666d;
  max-height: 240px;
  overflow: auto;
}
.simple-list li {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 0;
  border-bottom: 1px solid #f1f2f3;
}
.simple-list li:last-child {
  border-bottom: none;
}
.simple-list input {
  cursor: pointer;
  flex-shrink: 0;
}
.simple-list .bvid {
  color: #9499a0;
  flex-shrink: 0;
  width: 130px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.simple-list .title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.simple-list .meta {
  color: #fb7299;
  flex-shrink: 0;
}
.status-board {
  margin-top: 20px;
  border: 1px solid #e3e5e7;
  border-radius: 8px;
  padding: 14px;
}
.status-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}
.status-pill {
  font-size: 0.75rem;
  padding: 3px 8px;
  border-radius: 4px;
  background: #e3e5e7;
}
.status-pill.running {
  background: #fff3cd;
  color: #f59f00;
}
.status-pill.paused {
  background: #e7f3ff;
  color: #2f8ce8;
}
.status-pill.completed {
  background: #d4edda;
  color: #2f9e44;
}
.progress-text {
  font-size: 0.75rem;
  color: #9499a0;
}
.progress-bar {
  height: 8px;
  background: #e3e5e7;
  border-radius: 4px;
  overflow: hidden;
  margin-bottom: 10px;
}
.progress-fill {
  height: 100%;
  background: #fb7299;
  transition: width 0.3s ease;
}
.current {
  display: flex;
  gap: 12px;
  font-size: 0.8125rem;
  color: #61666d;
  margin-bottom: 10px;
  flex-wrap: wrap;
}
.current .batch {
  color: #fb7299;
  font-weight: 500;
}
.stats {
  display: flex;
  gap: 16px;
  font-size: 0.75rem;
}
.stats .ok {
  color: #2f9e44;
}
.stats .fail {
  color: #f85f4e;
}
.stats .skip {
  color: #9499a0;
}
</style>
