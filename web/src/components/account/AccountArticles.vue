<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import { accountArticles } from '@/api/auth.js'
import { requestStatusText } from '@/auth/accountPresentation.js'
import { STATUS_LABELS, statusStyle } from '@/config/library.js'
import { formatDuration } from '@/utils/format.js'
import { videoPath } from '@/utils/videoLinks.js'

const props = defineProps({ userId: Number, active: Boolean })
const filters = [
  ['all', '全部'],
  ['formal', '我补了全文梳理'],
  ['analysis', '我补了专题'],
  ['motion', '我补了动画'],
]
const kindLabels = { paragraph: '分段概要', formal: '全文梳理', analysis: '专题', motion: '动画' }
const scope = ref('all'), page = ref(1), input = ref(''), query = ref('')
const result = ref(null), loading = ref(false), error = ref('')
const pageCount = computed(() => result.value ? Math.max(1, Math.ceil(result.value.total / result.value.page_size)) : 1)
let request = 0, searchTimer

function search() {
  clearTimeout(searchTimer)
  const text = input.value.trim()
  if (text !== query.value) {
    page.value = 1
    query.value = text
  }
}

function chooseScope(key) {
  search()
  if (scope.value === key) return
  page.value = 1
  scope.value = key
}

async function load() {
  const owner = ++request
  const filters = { scope: scope.value, q: query.value, page: page.value, page_size: 20 }
  loading.value = true
  error.value = ''
  try {
    const response = await accountArticles(filters)
    if (owner === request) result.value = response
  } catch (failure) {
    if (owner === request) error.value = failure.message || '暂时无法读取我的分析。'
  } finally {
    if (owner === request) loading.value = false
  }
}

watch(input, () => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(search, 280)
})
watch([() => props.active, () => props.userId, scope, query, page], ([active, userId], previous) => {
  const [, oldUser, oldScope, oldQuery, oldPage] = previous || []
  if (oldUser !== userId || oldScope !== scope.value || oldQuery !== query.value || oldPage !== page.value) result.value = null
  if (active && userId) load()
  else {
    request += 1
    loading.value = false
  }
}, { immediate: true })
onUnmounted(() => {
  request += 1
  clearTimeout(searchTimer)
})

function openRow(event) {
  if (event.target.closest('a,button,details,summary') || window.getSelection()?.toString()) return
  event.currentTarget.querySelector('.article-title')?.click()
}

function chipLabel(row, label) {
  const available = label.has(row) ? '已有内容' : '暂无内容'
  const contribution = row.mine?.includes(label.key) ? '，我发起并已完成' : ''
  const previous = row.previous?.includes(label.key) ? '（我曾完成旧版）' : ''
  return label.label + '，' + available + contribution + previous
}
</script>

<template>
  <div class="articles">
    <div class="article-tools">
      <div class="filters" role="group" aria-label="筛选我的分析">
        <button v-for="[key, label] in filters" :key="key" type="button" :aria-pressed="scope === key" @click="chooseScope(key)">
          {{ label }} <span v-if="result?.counts?.[key] != null" class="filter-count">{{ result.counts[key] }}</span>
        </button>
      </div>
      <form role="search" @submit.prevent="search">
        <input v-model="input" type="search" maxlength="100" placeholder="搜索标题或 UP 主" aria-label="搜索标题或 UP 主">
      </form>
    </div>
    <div class="article-legend">
      <span><i aria-hidden="true" />我发起并已完成</span>
      <span>彩色　已有内容</span>
      <span>灰色　暂无内容</span>
      <span class="legend-tip">点击标题读全文梳理</span>
    </div>
    <p v-if="error" class="article-note" role="alert">{{ error }} <button type="button" @click="load">重试</button></p>
    <p v-else-if="loading && !result" class="article-note" role="status">正在读取我的分析…</p>
    <p v-else-if="result && !result.items.length" class="article-note">
      {{ query || scope !== 'all' ? '没有找到符合条件的分析。' : '还没有属于你的分析记录。' }}
      <RouterLink v-if="!query && scope === 'all'" to="/library">去视频库看看</RouterLink>
    </p>
    <ul v-if="result?.items.length" class="article-list" :aria-busy="loading">
      <li v-for="row in result.items" :key="row.video_key" class="article-row" @click="openRow">
        <div class="article-main">
          <RouterLink class="article-title" :to="videoPath(row, { tab: 'formal' })">{{ row.title || row.bvid }}</RouterLink>
          <div class="article-meta">
            <span>第 {{ row.page_number }} P</span>
            <span v-if="row.creator_name">{{ row.creator_name }}</span>
            <span v-if="row.duration > 0">{{ formatDuration(row.duration) }}</span>
          </div>
          <details v-if="row.pending?.length || row.failed?.length || row.previous?.length" class="article-progress">
            <summary>
              <span v-if="row.pending?.length">进行中 {{ row.pending.length }} 项</span>
              <span v-if="row.failed?.length">未完成 {{ row.failed.length }} 项</span>
              <span v-if="row.previous?.length">成果版本已更新</span>
            </summary>
            <ul>
              <li v-for="item in row.pending" :key="'pending:' + item.kind + ':' + item.id">
                {{ kindLabels[item.kind] }} · {{ requestStatusText(item) }}<template v-if="Number.isFinite(item.progress)"> {{ item.progress }}%</template>
              </li>
              <li v-for="item in row.failed" :key="'failed:' + item.kind + ':' + item.id">
                {{ kindLabels[item.kind] }} · {{ requestStatusText(item) }}<template v-if="item.refunded_credits > 0"> · 已退 {{ item.refunded_credits }} 积分</template>
              </li>
              <li v-for="key in row.previous" :key="key">
                我完成过{{ kindLabels[key] }}。{{ key === 'motion' && !row.has_motion ? '当前版本暂无动画。' : '阅读页现在显示更新版本。' }}
              </li>
            </ul>
          </details>
        </div>
        <div class="article-chips">
          <RouterLink
            v-for="label in STATUS_LABELS" :key="label.key" class="article-chip"
            :class="{ missing: !label.has(row), mine: row.mine?.includes(label.key) }"
            :style="statusStyle(label)" :to="videoPath(row, { tab: label.key })"
            :aria-label="chipLabel(row, label)" :title="chipLabel(row, label)"
          >{{ label.label }}</RouterLink>
        </div>
      </li>
    </ul>
    <footer v-if="result?.total" class="article-footer">
      <span>共 {{ result.total }} 条</span>
      <div v-if="pageCount > 1">
        <button type="button" :disabled="page <= 1 || loading" @click="page -= 1">上一页</button>
        <span aria-live="polite">第 {{ page }} / {{ pageCount }} 页</span>
        <button type="button" :disabled="page >= pageCount || loading" @click="page += 1">下一页</button>
      </div>
    </footer>
  </div>
</template>

<style scoped>
.article-tools { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:12px; padding:18px 25px; }
.filters { display:flex; flex-wrap:wrap; gap:4px; }
.filters button, .article-footer button, .article-note button { border:1px solid transparent; border-radius:7px; font:inherit; font-size:.8125rem; padding:6px 9px; background:transparent; color:var(--ui-text); cursor:pointer; }
.filters button:is([aria-pressed="true"], :hover) { background:var(--ui-accent-soft); color:var(--ui-selected-ink, var(--ui-accent-hover)); }
.filters button[aria-pressed="true"] { font-weight:650; }
.filter-count { margin-inline-start:4px; font-variant-numeric:tabular-nums; }
.article-tools form { flex:0 1 210px; min-width:0; margin:0; }
.article-tools input { width:100%; padding:8px 11px; border:1px solid var(--ui-line); background:var(--ui-soft); color:var(--ui-text); border-radius:7px; box-sizing:border-box; font:inherit; font-size:.875rem; }
.article-legend { display:flex; align-items:center; flex-wrap:wrap; gap:6px 16px; padding:8px 25px; background:var(--ui-soft); color:var(--ui-secondary); font-size:.8125rem; }
.article-legend i { display:inline-block; vertical-align:middle; width:15px; height:9px; margin-right:6px; border:1.4px solid var(--ui-selected-ink, var(--ui-accent)); border-radius:50%; }
.legend-tip { margin-left:auto; }
.article-list { list-style:none; padding:0; margin:0; }
.article-row { display:flex; align-items:center; gap:18px; padding:17px 25px; border-bottom:1px solid var(--ui-line); cursor:pointer; }
.article-row:hover { background:var(--ui-card-veil); }
.article-main { flex:1; min-width:0; }
.article-title { color:var(--ui-text); font-weight:650; text-decoration:none; line-height:1.5; overflow-wrap:anywhere; }
.article-title:hover { text-decoration:underline; text-underline-offset:3px; color:var(--ui-selected-ink, var(--ui-accent-hover)); }
.article-meta { display:flex; flex-wrap:wrap; gap:2px 14px; margin-top:4px; color:var(--ui-secondary); font-size:.8125rem; }
.article-progress { margin-top:6px; cursor:default; font-size:.8125rem; color:var(--ui-secondary); }
.article-progress summary { cursor:pointer; }
.article-progress summary span + span { margin-left:9px; }
.article-progress ul { margin:3px 0 0; padding-left:18px; }
.article-chips { display:flex; flex:0 0 auto; flex-wrap:wrap; gap:9px; }
.article-chip { display:inline-block; position:relative; border-radius:5px; font-size:.8125rem; line-height:22px; padding:3px 8px; font-weight:600; text-decoration:none; text-align:center; background:var(--status-background); color:var(--status-color); }
.article-chip.missing { background:var(--ui-inactive-bg, var(--ui-soft)); color:var(--ui-secondary); font-weight:400; }
.article-chip.mine::after { content:""; position:absolute; inset:-3px -2px; border:1.6px solid var(--ui-selected-ink, var(--ui-accent)); border-radius:53% 47% 50% 49%; transform:rotate(-5deg); pointer-events:none; }
.article-chip:hover { box-shadow:0 0 0 1px currentColor; }
.article-note, .article-footer { margin:0; padding:22px 25px; color:var(--ui-secondary); font-size:.875rem; }
.article-note a { color:var(--ui-link); }
.article-note button, .article-footer button { border-color:var(--ui-line); }
.article-footer { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:10px; }
.article-footer div { display:flex; align-items:center; gap:7px; }
.article-footer button:disabled { opacity:.55; cursor:default; }
@media (max-width:980px) {
  .article-row { flex-direction:column; align-items:start; gap:10px; }
}
@media (max-width:767px) {
  .article-tools, .article-legend, .article-row, .article-note, .article-footer { padding-inline:14px; }
  .filters { flex:1 1 100%; display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); }
  .filters button { text-align:center; }
  .article-tools form { flex-basis:100%; }
  .article-legend { font-size:.75rem; gap:6px 8px; }
  .legend-tip { display:none; }
  .article-chip { padding:5px 7px; }
}
</style>
