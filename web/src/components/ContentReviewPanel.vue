<script setup>
import '@/styles/mobile-reading.css'
// 内容核查提示区（功能开关 prompt_v2_shadow 门控，由父组件决定是否挂载）
// - 仅在存在核查项时渲染；无核查项 / 接口失败 / feature_enabled=false 时整块不出现
// - 只中性描述分析与原始材料的差异，不裁决对错
// - 未登录用户可看票数，投票按钮置灰并注明
import { ref, onMounted, watch } from 'vue'
import { useAuthStore } from '@/stores/auth.js'
import { getVideoReviewItems, voteReviewItem } from '@/api/contentReview.js'

const props = defineProps({
  videoKey: { type: String, required: true },
  // 管理员影子预览可在总开关关闭时强制展示核查项；普通用户仍严格遵守总开关。
  forceDisplay: { type: Boolean, default: false },
})
defineEmits(['focus-analysis'])

const auth = useAuthStore()

// 六类核查问题：中文标签 + 中性说明（只描述差异，不裁决对错）
// 键名与后端扫描器 issue_type 对齐（analysis_protocol / content_review）
const ISSUE_TYPES = {
  numeric_claim_unmatched: {
    label: '无来源数字',
    note: '分析中的这一数字未在原始材料中找到直接对应的出处，请结合上下文判断。',
  },
  summary_conflict_suspected: {
    label: '总结与材料冲突',
    note: '正式总结中的这一内容与字幕或发布时间推算结果不一致（正式总结仅作防漏索引，不是一手事实来源），请结合上下文判断。',
  },
  unsupported_fact_suspected: {
    label: '字幕外知识',
    note: '这一表述包含原始材料中未出现的信息，可能来自模型自身知识，请结合上下文判断。',
  },
  external_citation_suspected: {
    label: '疑似虚构引用',
    note: '这一引用在原始材料中未找到对应出处，请结合上下文判断。',
  },
  quote_not_verbatim: {
    label: '引用不逐字',
    note: '这一引用与原始材料的文字不完全一致，可能存在转述或改写，请结合上下文判断。',
  },
  term_binding_mismatch: {
    label: '术语绑定不一致',
    note: '相同数值绑定了不同专业术语，可能不是同一含义，请结合上下文判断。',
  },
}

const MATERIAL_SOURCES = {
  subtitle: '字幕',
  description: '视频简介',
  published_at: '发布时间',
  formal_summary: '正式总结',
}

const VOTE_CHOICES = [
  { key: 'A', label: '分析正确' },
  { key: 'B', label: '原始材料正确' },
  { key: 'C', label: '都不对，需管理员核查' },
]

const items = ref([])
const votingId = ref(null)
const voteError = ref('')
const escalatedIds = ref(new Set())

function issueType(key) {
  return (
    ISSUE_TYPES[key] || {
      label: key || '其他',
      note: '分析表述与原始材料可能存在差异，请结合上下文判断。',
    }
  )
}

function materialSource(key) {
  return MATERIAL_SOURCES[key] || key || '原始材料'
}

function voteCount(item, choice) {
  return item.votes?.[choice] || 0
}

function escapeHtml(value) {
  return String(value || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function highlight(text, needle) {
  const source = escapeHtml(text)
  const target = escapeHtml(needle).trim()
  if (!target) return source
  const index = source.toLocaleLowerCase().indexOf(target.toLocaleLowerCase())
  if (index < 0) return source
  return `${source.slice(0, index)}<mark>${source.slice(index, index + target.length)}</mark>${source.slice(index + target.length)}`
}

function analysisText(item) {
  return item.analysis_context || item.analysis_excerpt || '未能定位到分析正文中的完整句子。'
}

function materialText(item) {
  return item.material_display_context || item.material_context || item.material_excerpt || '未在可定位的原始材料中找到对应表述，需结合视频自行核查。'
}

async function load() {
  try {
    const res = await getVideoReviewItems(props.videoKey)
    items.value = res && (props.forceDisplay || res.feature_enabled) && Array.isArray(res.items) ? res.items : []
  } catch (e) {
    // 拉取失败时整块不渲染，不影响页面其他部分
    items.value = []
  }
}

async function vote(item, choice) {
  if (!auth.isLoggedIn || votingId.value) return
  votingId.value = item.id
  voteError.value = ''
  try {
    const res = await voteReviewItem(props.videoKey, item.id, choice)
    item.votes = res?.votes || item.votes
    item.my_choice = res?.my_choice ?? choice
    if (res?.escalated) {
      escalatedIds.value = new Set([...escalatedIds.value, item.id])
    }
  } catch (e) {
    voteError.value =
      e.status === 401 ? '登录已过期，请重新登录后再投票。' : e.message || '投票失败，请稍后重试。'
  } finally {
    votingId.value = null
  }
}

watch(
  () => props.videoKey,
  () => {
    items.value = []
    escalatedIds.value = new Set()
    voteError.value = ''
    load()
  }
)

watch(
  () => props.forceDisplay,
  () => load(),
)

onMounted(load)
</script>

<template>
  <section v-if="items.length" class="content-review-panel">
    <h3 class="cr-title">内容核查提示</h3>
    <p class="cr-desc">
      系统发现以下分析表述与视频原始材料可能存在差异。它们不代表分析一定有误，欢迎你结合上下文进行判断。
    </p>

    <div v-for="item in items" :key="item.id" class="cr-card">
      <div class="cr-head">
        <span class="cr-tag">{{ issueType(item.issue_type).label }}</span>
        <span class="cr-src">材料来源：{{ materialSource(item.material_source) }}</span>
      </div>

      <div class="cr-compare">
        <article class="cr-block">
          <div class="cr-block-head">
            <div>
              <div class="cr-block-label">分析中的相关表述</div>
              <a
                v-if="item.analysis_section_title"
                class="cr-section"
                :href="item.analysis_section_id ? `#shadow-analysis-section-${item.analysis_section_id}` : undefined"
                @click="$emit('focus-analysis', item)"
              >章节：{{ item.analysis_section_title }}</a>
            </div>
          </div>
          <p class="cr-text" v-html="highlight(analysisText(item), item.analysis_excerpt)" />
        </article>

        <article class="cr-block">
          <div class="cr-block-head">
            <div class="cr-block-label">
              {{ item.display_material_source === 'subtitle' ? '字幕原文' : '对应原始材料' }}
              <span v-if="item.material_match_note" class="cr-match-note">· {{ item.material_match_note }}</span>
            </div>
          </div>
          <p class="cr-text" :class="{ 'cr-subtitle-line': item.material_timestamp_seconds != null }">
            <button
              v-if="item.material_timestamp_seconds != null"
              class="cr-time"
              type="button"
              data-action="jump-transcript"
              :data-seek="item.material_timestamp_seconds"
              :title="`跳转到字幕 ${item.material_timestamp_label || ''}`"
            >[{{ item.material_timestamp_label || '跳转字幕' }}]</button>
            <span v-html="highlight(materialText(item), item.material_highlight_text || item.material_excerpt)" />
          </p>
        </article>
      </div>

      <p class="cr-note">{{ issueType(item.issue_type).note }}</p>

      <div class="cr-votes">
        <button
          v-for="c in VOTE_CHOICES"
          :key="c.key"
          :class="['cr-vote', { on: item.my_choice === c.key }]"
          :disabled="!auth.isLoggedIn || votingId === item.id"
          :title="auth.isLoggedIn ? '点击投票，可改选' : '登录后可投票'"
          @click="vote(item, c.key)"
        >
          {{ c.key }}. {{ c.label }}
          <span v-if="item.my_choice" class="cr-vote-count">{{ voteCount(item, c.key) }}</span>
        </button>
      </div>

      <p v-if="!auth.isLoggedIn" class="cr-hint">未登录：可查看当前票数，登录后可投票。</p>
      <p v-else-if="voteError" class="cr-hint err">{{ voteError }}</p>
      <p v-if="escalatedIds.has(item.id)" class="cr-hint">该项已提交管理员核查。</p>
    </div>
  </section>
</template>

<style scoped>
.content-review-panel {
  --line: #e3e5e7;
  --line-2: #f1f2f3;
  --t1: #18191c;
  --t2: #61666d;
  --t3: #9499a0;
  --amber: #f59f00;
  --amber-soft: #fff3cd;
  --blue: #00aeec;
  --blue-soft: #e3f6fd;
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px solid var(--line);
}

.cr-title {
  margin: 0 0 6px;
  font-size: 1.0rem;
  color: var(--t1);
}

.cr-desc {
  margin: 0 0 12px;
  font-size: 0.8125rem;
  color: var(--t2);
  line-height: 1.6;
}

.cr-card {
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 12px 14px;
  margin-bottom: 12px;
  background: #fff;
}

.cr-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
  flex-wrap: wrap;
}

.cr-tag {
  font-size: 0.75rem;
  color: var(--amber);
  background: var(--amber-soft);
  border-radius: 4px;
  padding: 2px 8px;
}

.cr-src {
  font-size: 0.75rem;
  color: var(--t3);
}

.cr-compare { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.cr-block { min-width: 0; margin: 0; padding: 10px; border: 1px solid var(--line-2); border-radius: 8px; background: #fcfcfd; }
.cr-block-head { display: flex; gap: 8px; align-items: flex-start; justify-content: space-between; min-height: 24px; }

.cr-block-label {
  font-size: 0.75rem;
  color: var(--t3);
  margin-bottom: 2px;
}
.cr-section { display: block; margin-top: 2px; color: #007ca8; font-size: 0.75rem; text-decoration: none; }
.cr-section:hover { text-decoration: underline; }
.cr-match-note { color: var(--t3); font-weight: 400; }
.cr-time { flex: 0 0 auto; padding: 2px 6px; border: 0; border-radius: 4px; background: var(--blue-soft); color: #007ca8; font-size: 0.75rem; cursor: pointer; }

.cr-text {
  margin: 0;
  font-size: 0.8125rem;
  color: var(--t1);
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}
.cr-text :deep(mark) { padding: 0 2px; border-radius: 2px; background: #fff0b8; color: inherit; }

.cr-context {
  margin: 4px 0 0;
  font-size: 0.75rem;
  color: var(--t2);
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}

.cr-note {
  margin: 8px 0 10px;
  font-size: 0.75rem;
  color: var(--t2);
  background: var(--line-2);
  border-radius: 6px;
  padding: 6px 10px;
  line-height: 1.6;
}

.cr-votes {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.cr-vote {
  font-size: 0.75rem;
  padding: 5px 10px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: #fff;
  color: var(--t2);
  cursor: pointer;
}

.cr-vote:hover:not(:disabled) {
  border-color: var(--blue);
  color: var(--blue);
}

.cr-vote.on {
  border-color: var(--blue);
  background: var(--blue-soft);
  color: var(--blue);
}
.cr-vote-count { display: inline-flex; min-width: 16px; height: 16px; margin-left: 4px; align-items: center; justify-content: center; border-radius: 999px; background: #eef0f2; color: var(--t2); font-size: 0.6875rem; }

.cr-vote:disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

.cr-hint {
  margin: 8px 0 0;
  font-size: 0.75rem;
  color: var(--t3);
}

.cr-hint.err {
  color: #f85f4e;
}
@media (max-width: 680px) {
  .cr-compare { grid-template-columns: 1fr; }
}
</style>
