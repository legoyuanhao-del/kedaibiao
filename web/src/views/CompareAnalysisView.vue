<script setup>
import { videoPath, isVideoBvid } from '@/utils/videoLinks.js'
// 任意两版分析对比页（PRD v7 §3.4）：同一视频任选两个分析版本左右对照，左侧默认正式老版。
// 新旧链判定（仅作版本标签徽标）：prompt_template_id 以 typed-writing: 开头，或 content_json.pipeline_version = writing-pass-v1。
// 2026-07-31 产品方拍板：只保留一轮对比，不再单独展示「历史正文 + 回填组件」对照区块。
import { computed, watch, ref } from 'vue'
import { useRoute, RouterLink } from 'vue-router'
import { getAnalysisVersions, getVideoByBvid } from '@/api/videos.js'
import StructuredAnalysis from '@/components/StructuredAnalysis.vue'

const route = useRoute()

function queryAnalysisId(key) {
  const raw = Array.isArray(route.query[key]) ? route.query[key][0] : route.query[key]
  const id = Number(raw)
  return Number.isInteger(id) && id > 0 ? id : null
}

const loading = ref(true)
const error = ref('')
const video = ref(null)
const analyses = ref([])

function isNewPipeline(a) {
  if (String(a?.prompt_template_id || '').startsWith('typed-writing:')) return true
  const cj = a?.content_json
  if (!cj) return false
  if (typeof cj === 'string') return cj.includes('"writing-pass-v1"')
  return cj?.pipeline_version === 'writing-pass-v1'
}

function structureMeta(a) {
  const cj = a?.content_json
  if (!cj) return null
  try {
    const parsed = typeof cj === 'string' ? JSON.parse(cj) : cj
    return parsed?.structure && typeof parsed.structure === 'object' ? parsed.structure : null
  } catch {
    return null
  }
}

const leftId = ref(null)
const rightId = ref(null)

const leftAnalysis = computed(() => analyses.value.find((a) => a.id === leftId.value) || null)
const rightAnalysis = computed(() => analyses.value.find((a) => a.id === rightId.value) || null)

function versionLabel(a) {
  const parts = [`#${a.id}`, a.video_type, a.model_name, a.created_at].filter(Boolean)
  return parts.join(' · ')
}

// 版本头部计数：组件 / 金句 / 核心洞见（从 content_json.structure 现算）。
// structure 缺失或 status 非 completed 时返回 null（页面显示“无组件数据”）。
function componentStats(a) {
  const structure = structureMeta(a)
  if (!structure || structure.status !== 'completed' || !Array.isArray(structure.components)) return null
  const components = structure.components.filter((c) => c && typeof c === 'object')
  return {
    components: components.length,
    quotes: Array.isArray(structure.inline_quotes) ? structure.inline_quotes.length : 0,
    insights: components.filter((c) => c.type === 'insight_card').length,
  }
}

const leftStats = computed(() => componentStats(leftAnalysis.value))
const rightStats = computed(() => componentStats(rightAnalysis.value))

function statsText(stats) {
  if (!stats) return '无组件数据'
  return `组件 ${stats.components} 张 · 金句 ${stats.quotes} 条 · 核心洞见 ${stats.insights} 张`
}

// 版本 B 相对版本 A 的计数差，只标注有变化的项；写明是哪两个版本在比（如「#178 较 #134」）。
const statsDiff = computed(() => {
  if (!leftStats.value || !rightStats.value) return ''
  const parts = []
  for (const [key, label] of [['components', '组件'], ['quotes', '金句'], ['insights', '核心洞见']]) {
    const d = rightStats.value[key] - leftStats.value[key]
    if (d !== 0) parts.push(`${label} ${d > 0 ? '+' : ''}${d}`)
  }
  return parts.length ? `#${rightId.value} 较 #${leftId.value}：${parts.join(' · ')}` : ''
})

function pickDefault(list) {
  if (!list.length) return null
  // versions 接口按 id DESC 返回：官方版优先，否则最新一版
  const official = list.find((a) => a.is_official)
  return (official || list[0]).id
}

// 右侧默认最新版（接口按 id DESC）；与左侧（官方版优先）相同时取次新版。
function pickDefaultRight(list, left) {
  if (!list.length) return null
  if (list[0].id !== left) return list[0].id
  return (list[1] || list[0]).id
}

watch(() => route.fullPath, async (_path, _old, onCleanup) => {
  let cancelled = false
  onCleanup(() => { cancelled = true })
  loading.value = true
  error.value = ''
  try {
    const key = isVideoBvid(route.params.key) && route.query.p !== undefined ? (await getVideoByBvid(route.params.key, route.query.p)).video.id : route.params.key
    const data = await getAnalysisVersions(key)
    if (cancelled) return
    video.value = data?.video || null
    analyses.value = Array.isArray(data?.versions) ? data.versions : []
    // 链接可固定版本（如 /video/BV1MKbY6JECF/compare?p=1&old=144&new=210），
    // 便于把一次已验收的非官方测试版直接交给产品方查看，不被后来失败的实验版覆盖。
    const requestedOld = queryAnalysisId('old')
    const requestedNew = queryAnalysisId('new')
    // 任意两版对比：id 存在于该视频版本列表即接受，不再区分新旧链。
    const hasId = (id) => analyses.value.some((a) => a.id === id)
    leftId.value = requestedOld && hasId(requestedOld) ? requestedOld : pickDefault(analyses.value)
    rightId.value = requestedNew && hasId(requestedNew) ? requestedNew : pickDefaultRight(analyses.value, leftId.value)
  } catch (e) {
    if (cancelled) return
    // 18B/E5-3：版本链/历史正文仅管理员可读，普通用户 401/403 时给明确提示
    error.value =
      e?.status === 403 || e?.status === 401
        ? '版本对比与历史版本仅管理员可查看（18B/E5-3 历史隔离）。'
        : e?.message || '加载失败'
  } finally {
    if (!cancelled) loading.value = false
  }
}, { immediate: true })
</script>

<template>
  <div class="compare-page">
    <header class="compare-header">
      <RouterLink class="back" :to="videoPath(route.params.key, { query: { p: route.query.p } })">← 返回视频页</RouterLink>
      <h1 class="title">{{ video?.title || '版本对比' }}</h1>
      <p class="subtitle">
        共 {{ analyses.length }} 个分析版本，任选两版左右对照（左侧默认正式老版）
      </p>
    </header>

    <p v-if="loading" class="hint">加载中…</p>
    <p v-else-if="error" class="hint">{{ error }}</p>
    <template v-else>
      <p v-if="!analyses.length" class="hint">该视频暂无分析版本，无法对比。</p>

      <div class="compare-grid">
        <section class="compare-side">
          <div class="side-head">
            <span class="side-badge old">版本 A</span>
            <select v-if="analyses.length" v-model="leftId" class="version-select">
              <option v-for="a in analyses" :key="a.id" :value="a.id">{{ versionLabel(a) }}</option>
            </select>
            <span v-if="leftAnalysis && isNewPipeline(leftAnalysis)" class="pipeline-tag">新两 pass</span>
          </div>
          <p class="side-stats">{{ leftAnalysis ? `#${leftAnalysis.id} · ` : '' }}{{ statsText(leftStats) }}</p>
          <StructuredAnalysis v-if="leftAnalysis" :source="leftAnalysis" />
          <p v-else class="hint">无版本可显示。</p>
        </section>

        <section class="compare-side">
          <div class="side-head">
            <span class="side-badge new">版本 B</span>
            <select v-if="analyses.length" v-model="rightId" class="version-select">
              <option v-for="a in analyses" :key="a.id" :value="a.id">{{ versionLabel(a) }}</option>
            </select>
            <span v-if="rightAnalysis && isNewPipeline(rightAnalysis)" class="pipeline-tag">新两 pass</span>
          </div>
          <p class="side-stats">
            {{ rightAnalysis ? `#${rightAnalysis.id} · ` : '' }}{{ statsText(rightStats) }}
            <span v-if="statsDiff" class="stats-diff">（{{ statsDiff }}）</span>
          </p>
          <StructuredAnalysis v-if="rightAnalysis" :source="rightAnalysis" />
          <p v-else class="hint">无版本可显示。</p>
        </section>
      </div>
    </template>
  </div>
</template>

<style scoped>
.compare-page {
  max-width: 1500px;
  margin: 0 auto;
  padding: 16px 20px 60px;
}
.compare-header { margin-bottom: 14px; }
.back {
  font-size: 0.8125rem;
  color: #00aeec;
  text-decoration: none;
}
.title {
  margin: 6px 0 4px;
  font-size: 1.125rem;
  color: #18191c;
}
.subtitle {
  margin: 0;
  font-size: 0.8125rem;
  color: #9499a0;
}
.hint {
  font-size: 0.8125rem;
  color: #9499a0;
}
.compare-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}
.compare-side {
  min-width: 0;
  border: 1px solid #e3e5e7;
  border-radius: 12px;
  background: #fff;
  padding: 12px 14px;
}
.side-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
  padding-bottom: 8px;
  border-bottom: 1px solid #f1f2f3;
}
.side-badge {
  flex: none;
  font-size: 0.75rem;
  font-weight: 800;
  padding: 3px 10px;
  border-radius: 999px;
}
.side-badge.old {
  color: #61666d;
  background: #f1f2f3;
}
.side-badge.new {
  color: #e85d86;
  background: #ffeef3;
}
.pipeline-tag {
  flex: none;
  font-size: 0.6875rem;
  color: #e85d86;
  background: #ffeef3;
  border-radius: 999px;
  padding: 2px 8px;
}
.side-stats {
  margin: 0 0 10px;
  font-size: 0.75rem;
  color: #61666d;
}
.stats-diff {
  color: #9499a0;
}
.version-select {
  min-width: 0;
  flex: 1;
  font-size: 0.75rem;
  color: #61666d;
  border: 1px solid #e3e5e7;
  border-radius: 8px;
  padding: 4px 6px;
  background: #fff;
}

@media (max-width: 860px) {
  .compare-grid { grid-template-columns: minmax(0, 1fr); }
}
</style>
