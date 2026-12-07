<script setup>
// 管理员「内容核查」最小处理面板
// - 列出 escalated / open / resolved 核查项（类型、视频、票数）
// - 每项可选处理动作 + 理由，提交 resolve API
// - manual_edit / rerun_model 只记录 action，不实际执行
import { ref, onMounted, watch } from 'vue'
import { listAdminContentReview, resolveContentReviewItem } from '@/api/contentReview.js'

const STATUS_TABS = [
  { key: 'escalated', label: '已升级待办' },
  { key: 'open', label: '待处理' },
  { key: 'resolved', label: '已处理' },
]

const ISSUE_TYPE_LABELS = {
  numeric_claim_unmatched: '无来源数字',
  summary_conflict_suspected: '总结与材料冲突',
  unsupported_fact_suspected: '字幕外知识',
  external_citation_suspected: '疑似虚构引用',
  quote_not_verbatim: '引用不逐字',
  term_binding_mismatch: '术语绑定不一致',
}

const ACTIONS = [
  { key: 'keep_analysis', label: '保留原分析' },
  { key: 'material_flagged', label: '标记原始材料可能有误' },
  { key: 'closed', label: '关闭核查项' },
  { key: 'manual_edit', label: '手动修改分析（仅记录，不实际执行）' },
  { key: 'rerun_model', label: '换模型重跑（仅记录，不实际执行）' },
]

const status = ref('escalated')
const items = ref([])
const loading = ref(false)
const error = ref('')
const savingId = ref(null)
// 每项的处理草稿：{ [itemId]: { action, note } }
const drafts = ref({})

function issueLabel(key) {
  return ISSUE_TYPE_LABELS[key] || key || '其他'
}

function videoLabel(item) {
  return item.video_title || item.video_key || item.bvid || `#${item.video_id || item.id}`
}

function voteCount(item, choice) {
  return item.votes?.[choice] || 0
}

function draftOf(item) {
  if (!drafts.value[item.id]) {
    drafts.value[item.id] = { action: 'keep_analysis', note: '' }
  }
  return drafts.value[item.id]
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const res = await listAdminContentReview(status.value)
    items.value = Array.isArray(res) ? res : res?.items || []
  } catch (e) {
    error.value = e.message || '加载失败'
    items.value = []
  } finally {
    loading.value = false
  }
}

async function submit(item) {
  const d = draftOf(item)
  if (!d.action) return
  savingId.value = item.id
  error.value = ''
  try {
    await resolveContentReviewItem(item.id, { action: d.action, note: d.note || '' })
    await load()
  } catch (e) {
    alert('提交失败：' + (e.message || '未知错误'))
  } finally {
    savingId.value = null
  }
}

watch(status, load)
onMounted(load)
</script>

<template>
  <div class="cr-admin">
    <h3>内容核查</h3>
    <p class="hint">
      用户在视频详情页对「内容核查提示」投票产生的待办。已升级（较多用户选「都不对」）的项优先处理；
      「手动修改分析 / 换模型重跑」当前只记录处理意向，不实际执行。
    </p>

    <div class="cr-status-tabs">
      <button
        v-for="t in STATUS_TABS"
        :key="t.key"
        :class="['cr-status-tab', { on: status === t.key }]"
        @click="status = t.key"
      >
        {{ t.label }}
      </button>
      <button class="btn ghost sm cr-refresh" :disabled="loading" @click="load">刷新</button>
    </div>

    <div v-if="loading" class="empty-sm">加载中…</div>
    <div v-else-if="error" class="empty-sm">{{ error }}</div>
    <div v-else-if="!items.length" class="empty-sm">暂无核查项</div>

    <div v-else class="cr-list">
      <div v-for="item in items" :key="item.id" class="cr-row">
        <div class="cr-main">
          <div class="cr-line">
            <span class="cr-tag">{{ issueLabel(item.issue_type) }}</span>
            <strong class="cr-video">{{ videoLabel(item) }}</strong>
            <span class="cr-vote-meta">
              A {{ voteCount(item, 'A') }} · B {{ voteCount(item, 'B') }} · C {{ voteCount(item, 'C') }}
            </span>
          </div>
          <p v-if="item.analysis_excerpt" class="cr-excerpt">分析：{{ item.analysis_excerpt }}</p>
          <p v-if="item.material_excerpt" class="cr-excerpt">材料：{{ item.material_excerpt }}</p>
        </div>
        <div v-if="status !== 'resolved'" class="cr-actions">
          <select v-model="draftOf(item).action" class="cr-select">
            <option v-for="a in ACTIONS" :key="a.key" :value="a.key">{{ a.label }}</option>
          </select>
          <input
            v-model="draftOf(item).note"
            class="cr-note-input"
            type="text"
            placeholder="处理理由（可选）"
          />
          <button class="btn mini primary" :disabled="savingId === item.id" @click="submit(item)">
            {{ savingId === item.id ? '提交中…' : '提交处理' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.cr-admin h3 {
  margin: 0 0 6px;
}

.hint {
  margin: 0 0 12px;
  font-size: 0.75rem;
  color: #9499a0;
  line-height: 1.6;
}

.cr-status-tabs {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 12px;
}

.cr-status-tab {
  font-size: 0.8125rem;
  padding: 4px 12px;
  border: 1px solid #e3e5e7;
  border-radius: 6px;
  background: #fff;
  color: #61666d;
  cursor: pointer;
}

.cr-status-tab.on {
  border-color: #00aeec;
  color: #00aeec;
  background: #e3f6fd;
}

.cr-refresh {
  margin-left: auto;
}

.empty-sm {
  font-size: 0.8125rem;
  color: #9499a0;
  padding: 12px 0;
}

.cr-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cr-row {
  border: 1px solid #e3e5e7;
  border-radius: 8px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cr-line {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.cr-tag {
  font-size: 0.75rem;
  color: #f59f00;
  background: #fff3cd;
  border-radius: 4px;
  padding: 1px 8px;
}

.cr-video {
  font-size: 0.8125rem;
  color: #18191c;
}

.cr-vote-meta {
  font-size: 0.75rem;
  color: #9499a0;
}

.cr-excerpt {
  margin: 4px 0 0;
  font-size: 0.75rem;
  color: #61666d;
  line-height: 1.6;
  word-break: break-word;
}

.cr-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.cr-select {
  font-size: 0.75rem;
  padding: 4px 6px;
  border: 1px solid #e3e5e7;
  border-radius: 6px;
  background: #fff;
  color: #18191c;
}

.cr-note-input {
  flex: 1;
  min-width: 160px;
  font-size: 0.75rem;
  padding: 4px 8px;
  border: 1px solid #e3e5e7;
  border-radius: 6px;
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

.btn.sm {
  padding: 5px 10px;
  font-size: 0.75rem;
}

.btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
</style>
