<script setup>
import { isNonKnowledge } from '@/utils/videoClassification.js'
import { computed, ref, watch, inject } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useCreatorHome } from '@/composables/useCreatorHome.js'
import { useAuthStore } from '@/stores/auth.js'
import { get } from '@/api/client.js'
import { videoPath } from '@/utils/videoLinks.js'
import { STATUS_LABELS, statusStyle } from '@/config/library.js'
import CreatorMergeModal from '@/components/CreatorMergeModal.vue'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const isMobile = inject('mobileReadOnly', ref(false))
const readingStatusLabels = computed(() => isMobile.value ? STATUS_LABELS.filter(s => s.key !== 'kp') : STATUS_LABELS)
const creatorKey = computed(() => route.params.key)
const c = useCreatorHome(creatorKey)

// 10C：UP 主知识图谱（内容域树 ∥ 骨架分布，两个正交维度分开看）
// 为守住文件边界直接在这里拉取；开关 OFF / 拉取失败时静默回退（不显示图谱侧栏）
const profile = ref(null)
const profileError = ref(false)

async function loadProfile() {
  profile.value = null
  profileError.value = false
  const key = String(creatorKey.value || '')
  if (!key || !c.knowledgeV2Read) return
  try {
    profile.value = await get(`/creators/${encodeURIComponent(key)}/knowledge-profile`)
  } catch (_) {
    profileError.value = true
  }
}
watch(creatorKey, loadProfile, { immediate: true })
// 功能开关异步到达：变 ON 时补拉图谱
watch(() => c.knowledgeV2Read, (on) => {
  if (on && !profile.value) loadProfile()
})

// 内容分布默认收起。一级和二级有子类时可逐层展开。
const expandedDomains = ref(new Set())
function toggleDomain(key) {
  const s = new Set(expandedDomains.value)
  if (s.has(key)) s.delete(key)
  else s.add(key)
  expandedDomains.value = s
}
const domainRows = computed(() => {
  const rows = []
  const walk = (nodes, ancestors) => {
    for (const node of nodes || []) {
      if (node.depth > 3) continue
      const path = [...ancestors, node.name]
      const key = JSON.stringify(path)
      const children = node.depth < 3 ? (node.children || []) : []
      const open = expandedDomains.value.has(key)
      rows.push({ ...node, _key: key, _hasKids: children.length > 0, _open: open })
      if (open) walk(children, path)
    }
  }
  walk(profile.value?.domain_tree, [])
  return rows
})

function pctText(pct) {
  return Math.round((pct || 0) * 100) + '%'
}

function barWidth(pct) {
  return Math.min(100, Math.round((pct || 0) * 100)) + '%'
}

const creatorBiliUrl = computed(() => {
  const mid = c.creator?.mid
  return mid ? `https://space.bilibili.com/${mid}` : ''
})

const sortOptions = [
  { key: 'date_desc', label: '发布(新→旧)' },
  { key: 'date_asc', label: '发布(旧→新)' },
  { key: 'dur_desc', label: '时长(长→短)' },
  // 17A：按"是否有正式类型化分析"优先；同类内按发布时间新到旧（useCreatorHome 前端排序）
  { key: 'analysis_first', label: '有分析优先' },
  { key: 'no_analysis_first', label: '未分析优先' },
]

// 骨架分布色点（原饼图配色保留为列表色点；饼图本体已随需求-009 删除）
const PIE_COLORS = ['#fb7299', '#00aeec', '#f0cf8a', '#2f9e44', '#946f00', '#7ec8ec', '#e85d86', '#a3d8b4', '#c9a227', '#0077a8']
function pieColor(i) {
  return PIE_COLORS[i % PIE_COLORS.length]
}

function goLibrary() {
  router.push('/library')
}

function goVideo(video) {
  router.push(videoPath(video))
}

function labelClass(label, video) {
  return label.has(video) ? 'on' : 'off'
}

// 与库卡片(VideoCard.vue)一致：非知识类/不建议类型化的视频置灰弱化
// 5A：判据 = 新分类结论（权威）或旧字段（兼容期兜底），与 VideoCard 对齐
function isNotRecommended(video) {
  return isNonKnowledge(video)
}

// 与库卡片一致：置灰时把 idx>=2 的标签(总结/分析/观点)弱化
function labelMuted(video, idx) {
  return isNotRecommended(video) && idx >= 2 ? 'muted' : ''
}

// 列表行分类段（prd-v7 §3.1）：视频类型 · 视频分类（全部层级）；无新分类时只显示视频类型
function classPathText(video) {
  const c = video?.classification
  if (!c || typeof c !== 'object') return ''
  if (c.knowledge_status === 'knowledge') {
    const segs = Array.isArray(c.path_segments) ? c.path_segments : []
    return segs.map((s) => s?.name).filter(Boolean).join(' > ')
  }
  if (c.knowledge_status === 'non_knowledge') return '非知识类'
  return ''
}

// 2026-08-17 第二批：列表改六列（发布日期/时长/文章结构/文章内容分类/标题/分析进度），
// 原「类型 · 路径」合并文案拆成两列
// 2026-08-17 第三批：「文章结构」列改读新体系 classification.analysis_type_name，
// 遵守 U9 三态规则（与 VideoCard 一致）：知识类=分析类型名；非知识类=「非知识类」；
// 未判定=「尚未分类」——不许兜旧体系 video_type（那会拿 UP 主默认大类冒充本视频结构，
// 与同行「文章内容分类」列的「未分类」状态矛盾）
function rowTypeText(video) {
  const cls = video?.classification
  if (cls && typeof cls === 'object') {
    if (cls.knowledge_status === 'knowledge') return cls.analysis_type_name || '尚未分类'
    if (cls.knowledge_status === 'non_knowledge') return '非知识类'
    return '尚未分类'
  }
  // classification 字段整体缺失时的兜底：与卡片对称，只认非知识表达，不取旧字段
  if (isNotRecommended(video)) return '非知识类'
  return '尚未分类'
}

function rowPathText(video) {
  return classPathText(video) || '未分类'
}
</script>

<template>
  <section class="creator-home">
    <div v-if="c.loading" class="empty">加载中…</div>
    <div v-else-if="c.error" class="empty err">{{ c.error }}</div>
    <template v-else-if="c.creator">
      <!-- 顶栏：17A 改为左右两栏——左 UP 主信息，右 UP主知识维度；视频列表全宽在下方 -->
      <div class="ch-header">
        <div class="ch-top">
          <div class="ch-info">
            <div class="crumb">
              <button class="link" @click="goLibrary">← 视频区</button>
              <span>/</span>
              <b>{{ c.creator.name }} · UP主主页</b>
              <a
                v-if="creatorBiliUrl"
                :href="creatorBiliUrl"
                target="_blank"
                rel="noreferrer"
                class="bili-id"
              >
                {{ c.creator.mid }}
              </a>
            </div>
            <!-- A2：只保留三项统计；已标准分析 = 正式标准总结的产品展示名（统计口径不变） -->
            <div class="stats">
              已导入 <b>{{ c.stats.videos || 0 }}</b> 条 ·
              已全文梳理 <b>{{ c.stats.formal || 0 }}</b> ·
              已专题解读 <b>{{ c.stats.analysis || 0 }}</b>
              <!-- 2026-08-17：恢复「已锁定」标记（仅管理员可见，P7 可见性原则）。
                   主领域被管理员手工钉死、不再随新视频自动变；这是防「守着一具尸体」的指示灯
                   （锁定可能钉在已废弃分类节点上，界面不显示就从外面完全看不出来）。
                   数据层 useCreatorHome 的 domainLocked / domainLockReason 仍在，纯模板恢复。
                   放在统计行尾：管理员扫一眼顶栏即可见，普通用户完全无感。 -->
              <span
                v-if="auth.isAdmin && c.domainLocked"
                class="lockmark"
                :title="c.domainLockReason ? `主领域已锁定，原因：${c.domainLockReason}` : '主领域已被管理员锁定，不再随新视频自动变化'"
              >🔒 已锁定</span>
            </div>
            <!-- 需求-008：「主要内容域」标签已删除——右侧知识维度面板已有内容域分布，不重复展示 -->
            <div class="sortbar">
              排序：
              <button
                v-for="opt in sortOptions"
                :key="opt.key"
                :class="['sortbtn', c.sort === opt.key ? 'on' : '']"
                @click="c.sort = opt.key"
              >
                {{ opt.label }}
              </button>
            </div>
            <!-- 2026-08-17 第二批：筛选 chips 移入标题区，与排序行同处 -->
            <div v-if="c.filterChips.length" class="kfilter">
              筛选：
              <button
                v-for="chip in c.filterChips"
                :key="chip.key"
                :class="['sortbtn', c.activeFilter === chip.key ? 'on' : '']"
                @click="c.activeFilter = chip.key"
              >
                {{ chip.label }}
              </button>
            </div>
          </div>

          <!-- A4：UP主知识维度（内容域 ∥ 骨架饼图，两个正交维度分开看）；
               开关 OFF / 拉取失败时静默回退（整块不显示） -->
          <aside v-if="c.knowledgeV2Read" class="ch-dim">
            <div class="kg-panel">
              <!-- 需求-009：1 个标题 + 右侧小字统计口径说明；下挂 2 个横向小组件 -->
              <div class="kg-title">
                UP主知识维度
                <span class="kg-title-note">仅统计导入本站的视频</span>
              </div>
              <div v-if="profileError" class="kg-empty">知识维度加载失败</div>
              <div v-else-if="profile" class="kg-blocks">
                <section class="kg-block domain">
                  <!-- 2026-08-17 第二批：对外改名「内容分布」，小字与标题同一行 -->
                  <div class="kg-sub">内容分布</div>
                  <div v-if="!domainRows.length" class="kg-empty">
                    暂无内容域数据（{{ profile.totals.unclassified }} 条未分类 / {{ profile.totals.non_knowledge }} 条非知识类）
                  </div>
                  <div
                    v-for="n in domainRows"
                    :key="n._key"
                    class="kg-row"
                    :style="{ paddingLeft: ((n.depth - 1) * 14) + 'px' }"
                  >
                    <button
                      v-if="n._hasKids"
                      type="button"
                      class="kg-toggle"
                      :aria-expanded="n._open"
                      :aria-label="`${n._open ? '收起' : '展开'}${n.name}`"
                      @click="toggleDomain(n._key)"
                    >{{ n._open ? '−' : '+' }}</button>
                    <span v-else class="kg-toggle is-leaf"></span>
                    <span class="kg-name" :class="'d' + n.depth">
                      {{ n.name }}<span v-if="n.pending_refine" class="kg-tag">待细分</span>
                    </span>
                    <span class="kg-count">{{ n.count }}</span>
                    <span class="kg-pct">{{ pctText(n.pct) }}</span>
                    <span class="kg-bar"><i :style="{ width: barWidth(n.pct) }"></i></span>
                  </div>
                </section>
                <section class="kg-block">
                  <!-- 2026-08-17 第二批：对外改名「文章结构分布」，保留原饼图色点 -->
                  <div class="kg-sub">解读类型分布</div>
                  <div v-if="!profile.skeleton.items.length" class="kg-empty">还没有专题解读</div>
                  <div v-else class="skel-list">
                    <div v-for="(s, i) in profile.skeleton.items" :key="s.name" class="pie-row">
                      <span class="sw" :style="{ background: pieColor(i) }"></span>
                      <span class="nm">{{ s.name }}</span>
                      <span class="ct">{{ s.count }}</span>
                      <span class="pc">{{ pctText(s.pct) }}</span>
                    </div>
                  </div>
                </section>
              </div>
              <div v-else class="kg-empty">加载中…</div>
            </div>
          </aside>
        </div>
      </div>

      <div class="ch-main">

      <div v-if="!c.visibleGroups.length" class="empty">这个 UP主 还没有视频</div>

      <template v-else>
      <!-- 2026-08-17 第二批：列表列目录（与行内六列对齐） -->
      <div class="ch-listhead">
        <span class="col-date">发布日期</span>
        <span class="col-dur">时长</span>
        <span class="col-type">解读类型</span>
        <span class="col-path">内容领域</span>
        <span class="col-title">标题</span>
        <span class="col-labels">分析进度</span>
      </div>

      <!-- 分组列表 -->
      <div class="groups">
        <div v-for="g in c.visibleGroups" :key="g.bvid" class="ch-group">
          <!-- 单视频 -->
          <div v-if="!g.is_series" class="ch-single">
            <button
              v-if="g.parts[0]"
              :class="['ch-vrow', isNotRecommended(g.parts[0]) ? 'not-recommended' : '']"
              @click="goVideo(g.parts[0])"
            >
              <span class="ch-meta col-date">{{ g.parts[0].published_at ? c.formatDateShort(g.parts[0].published_at) : '' }}</span>
              <span class="ch-meta col-dur">{{ g.parts[0].duration ? c.formatDuration(g.parts[0].duration) : '' }}</span>
              <span class="ch-cat col-type" :title="rowTypeText(g.parts[0])">{{ rowTypeText(g.parts[0]) }}</span>
              <span class="ch-cat col-path" :title="rowPathText(g.parts[0])">{{ rowPathText(g.parts[0]) }}</span>
              <span class="ch-vtitle">{{ g.parts[0].title || g.title }}</span>
              <span class="labels">
                <span
                  v-for="(s, idx) in readingStatusLabels"
                  :key="s.key" :style="statusStyle(s)"
                  :class="['label', labelClass(s, g.parts[0]), labelMuted(g.parts[0], idx)]"
                >
                  <!-- 需求-010：计数改角标，不占列宽 -->
                  {{ s.label }}<sup v-if="s.has(g.parts[0]) && s.badge && s.badge(g.parts[0])">{{ s.badge(g.parts[0]) }}</sup>
                </span>
              </span>
            </button>
          </div>

          <!-- 系列 -->
          <template v-else>
            <div class="ch-group-head">
              <b>{{ g.title }}</b>
              <span v-if="g.part_count" class="count">{{ g.part_count }} 个分P</span>
              <span v-if="g.parts[0]?.published_at" class="date">{{ c.formatDateShort(g.parts[0].published_at) }}</span>
              <span v-if="g.needs_decision" class="badge pending">待决定：合并 / 不合并</span>
              <span v-else-if="g.decision === 'merged'" class="badge merged">已合并</span>
              <span v-else-if="g.decision === 'declined'" class="badge declined">已选不合并</span>
            </div>

            <!-- 已合并主题单元 -->
            <div v-if="(g.merged_units || []).length" class="merged-list">
              <div class="sub-title">🧩 主题单元</div>
              <button
                v-for="m in g.merged_units"
                :key="m.id"
                :class="['ch-vrow', 'merged', isNotRecommended(m) ? 'not-recommended' : '']"
                @click="goVideo(m)"
              >
                <span class="ch-meta col-date">{{ m.published_at ? c.formatDateShort(m.published_at) : '' }}</span>
                <span class="ch-meta col-dur">{{ m.duration ? c.formatDuration(m.duration) : '' }}</span>
                <span class="ch-cat col-type" :title="rowTypeText(m)">{{ rowTypeText(m) }}</span>
                <span class="ch-cat col-path" :title="rowPathText(m)">{{ rowPathText(m) }}</span>
                <span class="ch-vtitle">{{ m.title }}</span>
                <span class="labels">
                  <span
                    v-for="(s, idx) in readingStatusLabels"
                    :key="s.key" :style="statusStyle(s)"
                    :class="['label', labelClass(s, m), labelMuted(m, idx)]"
                  >
                    <!-- 需求-010：计数改角标，不占列宽 -->
                    {{ s.label }}<sup v-if="s.has(m) && s.badge && s.badge(m)">{{ s.badge(m) }}</sup>
                  </span>
                </span>
              </button>
            </div>

            <!-- 分P 面板 -->
            <details v-if="g.part_count" class="ch-parts" :open="g.needs_decision">
              <summary>展开 {{ g.part_count }} 个原始分P</summary>
              <div v-if="!isMobile && g.needs_decision" class="selbar">
                <button class="btn mini ghost" @click="c.selectAll(g.bvid)">全选</button>
                <button class="btn mini ghost" @click="c.selectNone(g.bvid)">全不选</button>
              </div>
              <label
                v-for="p in g.parts"
                :key="p.page_number"
                class="ch-part"
              >
                <input
                  v-if="!isMobile && g.needs_decision && p.needs_disposition" type="checkbox"
                  :checked="c.isSelected(g.bvid, p.page_number)"
                  @change="c.togglePart(g.bvid, p.page_number)"
                />
                <span class="pn">P{{ p.page_number }}</span>
                <button class="pt link" @click.stop.prevent="goVideo(p)">{{ p.part_title || p.title || '未命名' }} ›</button>
                <span class="dur">{{ c.formatDuration(p.duration) }}</span>
                <span class="raw">
                  <span :class="['slabel', p.has_quick_summary ? 'on' : 'off']">段落</span>
                  <span :class="['slabel', p.has_transcript ? 'on' : 'off']">字幕</span>
                </span>
              </label>
            </details>

            <!-- 操作 -->
            <div v-if="!isMobile && g.needs_decision" class="ch-actions">
              <button
                class="btn sm primary"
                :disabled="c.mergeWorking"
                @click="c.openMerge(g.bvid)"
              >
                合并所选为主题单元（{{ c.selectedCount(g.bvid) }}）
              </button>
              <button
                class="btn sm ghost"
                @click="c.decline(g.bvid)"
              >
                不合并（解锁单独分析）
              </button>
            </div>
          </template>
        </div>
      </div>
      </template>

      <!-- 2026-08-17 第二批：系列操作提示从标题区移到页面底部 -->
      <div v-if="!isMobile" class="ch-hint">
        系列（多分P）勾选连续分P → 「合并所选」让模型按主题归类；单视频直接点开。
      </div>
      </div>
    </template>

    <CreatorMergeModal
      v-if="!isMobile && c.mergeModal.open"
      :bvid="c.mergeModal.bvid"
      :topics="c.mergeModal.topics"
      :page-map="c.mergeModal.pageMap"
      :working="c.mergeWorking"
      @commit="(topics) => c.commitMergeTopics(c.mergeModal.bvid, topics)"
      @cancel="c.closeMergeModal"
    />
  </section>
</template>

<style scoped>
/* 2026-08-17 第三批：标题区 + 列表目录锁死不动，仅视频列表区域滚动 */
.creator-home {
  padding: 20px 0 0;
  display: flex;
  flex-direction: column;
  height: calc(100vh - 60px);
  overflow: hidden;
}
.creator-home > .ch-header {
  flex: none;
}
.creator-home > .ch-main {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding-bottom: 60px;
}
.empty {
  padding: 40px 0;
  text-align: center;
  color: var(--ui-muted);
}
.err {
  color: var(--paper-error, #f85f4e);
}
/* 17A：顶栏不再吸附——右侧知识维度面板让顶栏变高，sticky 会截断 */
.ch-header {
  background: var(--ui-card);
  padding: 14px 0 0;
  border-bottom: 1px solid var(--ui-line);
  margin-bottom: 12px;
}
/* A1：桌面端左右两栏（左 UP 主信息 / 右知识维度），窄屏堆叠 */
.ch-top {
  display: flex;
  gap: 20px;
  align-items: flex-start;
  padding: 0 0 10px;
}
.ch-info {
  flex: 1;
  min-width: 0;
}
.ch-dim {
  /* 2026-08-17 第二批：面板加宽，内容分布列名称完整显示 */
  width: 480px;
  flex-shrink: 0;
}
@media (max-width: 1024px) {
  .ch-top {
    flex-direction: column;
  }
  .ch-dim {
    width: 100%;
  }
}
.crumb {
  display: flex;
  align-items: center;
  gap: 8px;
  /* 2026-08-17 第二批：标题区左侧字体整体放大一号 */
  font-size: 0.9375rem;
  margin-bottom: 10px;
}
.crumb .link {
  border: none;
  background: none;
  color: var(--ui-second);
  cursor: pointer;
  padding: 0;
  font-size: 0.9375rem;
}
.crumb b {
  color: var(--ui-text);
}
.bili-id {
  font-size: 0.8125rem;
  color: var(--ui-second);
  text-decoration: none;
}
.bili-id:hover {
  text-decoration: underline;
}
.stats {
  font-size: 0.875rem;
  color: var(--ui-secondary);
  margin-bottom: 10px;
}
.stats b {
  color: var(--ui-text);
}
/* 需求-008：.ch-domain（主要内容域标签）已随模板删除 */
/* 2026-08-17：「已锁定」标记恢复（仅管理员可见），挂在统计行尾 */
.lockmark {
  margin-left: 8px;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 0.75rem;
  color: var(--paper-link, #946f00);
  background: var(--paper-soft, #fff7e0);
  border: 1px solid var(--paper-secondary-line, #f0cf8a);
  cursor: help;
  white-space: nowrap;
}
.kfilter {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-bottom: 12px;
}
.sortbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 0.875rem;
  color: var(--ui-secondary);
  margin-bottom: 8px;
}
.sortbtn {
  padding: 4px 10px;
  border: 1px solid var(--ui-line);
  background: var(--ui-card);
  border-radius: 6px;
  font-size: 0.8125rem;
  color: var(--ui-secondary);
  cursor: pointer;
}
.sortbtn.on {
  background: var(--ui-accent-soft);
  border-color: var(--ui-accent);
  color: var(--ui-accent-hover);
}
.ch-hint {
  font-size: 0.75rem;
  color: var(--ui-muted);
  background: var(--ui-soft);
  padding: 10px 12px;
  border-radius: 8px;
  /* 2026-08-17 第二批：移到页面底部 */
  margin: 12px 0 0;
}
/* 2026-08-17 第三批：列表去卡片化，与标题区融合——行透明底 + 细分隔线 */
.groups {
  display: flex;
  flex-direction: column;
  gap: 0;
}
.ch-group {
  border: none;
  border-radius: 0;
  padding: 0;
}
/* 单视频行与系列行同用 .ch-vrow 的扁平分隔样式（原覆盖已随去卡片化移除） */
.ch-group-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
  font-size: 0.875rem;
}
.ch-group-head b {
  color: var(--ui-text);
  font-size: 0.9375rem;
}
.ch-group-head .count,
.ch-group-head .date {
  color: var(--ui-muted);
  font-size: 0.75rem;
}
.badge {
  font-size: 0.6875rem;
  padding: 2px 7px;
  border-radius: 4px;
}
.badge.pending {
  background: var(--ui-note);
  color: var(--paper-link, #a05a00);
}
.badge.merged {
  background: var(--paper-success-soft, #e6f4ea);
  color: var(--ui-success);
}
.badge.declined {
  background: var(--ui-soft);
  color: var(--ui-muted);
}
/* 2026-08-17 第二批：列表六列网格（发布日期/时长/文章结构/文章内容分类/标题/分析进度） */
.ch-listhead,
.ch-vrow {
  display: grid;
  /* 2026-08-17 收尾批：前四列间距收紧 */
  grid-template-columns: 74px 54px 66px minmax(110px, 170px) minmax(0, 1fr) auto;
  align-items: center;
  gap: 8px;
  width: 100%;
  /* 2026-08-17 第三批：显式 border-box，padding 不再把列顶出可视区 */
  box-sizing: border-box;
}
.ch-listhead {
  font-size: 0.75rem;
  color: var(--ui-muted);
  padding: 6px 4px;
  /* 列目录随标题区一起锁死：列表滚动时吸附在列表区顶部；底部分隔线与行分隔线同族 */
  position: sticky;
  top: 0;
  background: var(--ui-card);
  z-index: 5;
  border-bottom: 1px solid var(--ui-line);
}
.ch-listhead .col-title {
  text-align: left;
}
.ch-vrow {
  text-align: left;
  /* 2026-08-17 第三批：去卡片化——无白底无边框，行间隔一条细分隔线，与标题区融合 */
  border: none;
  border-bottom: 1px solid var(--paper-soft, #f1f2f3);
  border-radius: 0;
  padding: 8px 4px;
  background: transparent;
  cursor: pointer;
  margin-bottom: 0;
}
.ch-vrow:hover {
  background: var(--paper-soft, #f8f9fa);
}
.ch-vtitle {
  color: var(--ui-text);
  font-weight: 500;
  /* 需求-010：标题一行显示，超出省略号截断 */
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ch-meta {
  color: var(--ui-muted);
  font-size: 0.75rem;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ch-cat {
  color: var(--ui-muted);
  font-size: 0.75rem;
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.labels {
  display: flex;
  gap: 4px;
  /* 需求-010：5 个标志不换行、不压缩，列宽统一 */
  flex-wrap: nowrap;
  flex-shrink: 0;
}
.label {
  font-size: 0.6875rem;
  padding: 2px 6px;
  border-radius: 4px;
  background: var(--paper-soft, #f1f2f3);
  color: var(--ui-muted);
  /* 需求-010：列宽统一，计数角标绝对定位不占宽 */
  position: relative;
  min-width: 32px;
  text-align: center;
}
.label sup {
  position: absolute;
  top: -6px;
  right: -5px;
  font-size: 0.5625rem;
  font-weight: 700;
  line-height: 1.5;
  padding: 0 4px;
  border-radius: 999px;
  background: var(--ui-card);
  color: var(--ui-accent-hover);
  border: 1px solid var(--paper-accent-line, #ffd4e2);
}
.label.on{color:var(--status-color);background:var(--status-background)}
.label.off {
  background: var(--paper-soft, #f1f2f3);
  color: var(--ui-muted);
}
/* 非知识类/不建议类型化：标题弱化 + 总结/分析/观点标签置灰(与 VideoCard 一致) */
.ch-vrow.not-recommended .ch-vtitle {
  color: var(--ui-muted);
}
.ch-vrow.not-recommended .label.muted {
  background: var(--ui-soft) !important;
  color: var(--ui-muted) !important;
}
.merged-list {
  margin-bottom: 10px;
}
.sub-title {
  font-size: 0.75rem;
  color: var(--ui-muted);
  margin-bottom: 6px;
}
.ch-parts {
  background: var(--ui-soft);
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 10px;
}
.ch-parts summary {
  font-size: 0.8125rem;
  color: var(--ui-secondary);
  cursor: pointer;
  margin-bottom: 6px;
}
.selbar {
  display: flex;
  gap: 6px;
  margin-bottom: 8px;
}
.btn {
  padding: 6px 12px;
  border-radius: 6px;
  border: 1px solid var(--ui-line);
  background: var(--ui-card);
  font-size: 0.8125rem;
  cursor: pointer;
}
.btn.mini {
  padding: 3px 8px;
  font-size: 0.75rem;
}
.btn.sm {
  font-size: 0.75rem;
}
.btn.primary {
  background: var(--ui-accent);
  border-color: var(--ui-accent);
  color: #fff;
}
.btn.ghost {
  background: transparent;
}
.btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.btn.danger {
  color: var(--paper-error, #f85f4e);
  border-color: var(--paper-error, #f85f4e);
}
.ch-part {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 0;
  font-size: 0.8125rem;
  cursor: pointer;
}
.ch-part:hover {
  background: rgba(0, 0, 0, 0.02);
}
.pn {
  color: var(--ui-muted);
  font-size: 0.75rem;
  min-width: 28px;
}
.pt {
  flex: 1;
  color: var(--ui-text);
}
.dur {
  color: var(--ui-muted);
  font-size: 0.75rem;
}
.slabel {
  font-size: 0.6875rem;
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--ui-line);
  color: var(--ui-muted);
}
.slabel.on {
  background: var(--ui-secondary-soft);
  color: var(--ui-link);
}
.ch-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
/* 17A：视频列表全宽，不再有右侧粘性栏 */
.ch-main {
  min-width: 0;
}
.kg-panel {
  padding: 0;
  background: var(--ui-card);
}
.kg-title {
  font-size: 0.9375rem;
  font-weight: 600;
  color: var(--ui-text);
  margin-bottom: 6px;
  display: flex;
  align-items: baseline;
  gap: 8px;
  /* 2026-08-17 收尾批：标题与小字在整个面板里居中 */
  justify-content: center;
}
/* 需求-009：标题右侧小字统计口径说明 */
.kg-title-note {
  font-size: 0.6875rem;
  font-weight: 400;
  color: var(--ui-muted);
}
/* A4：内容域 / 骨架两块桌面并列、窄屏堆叠 */
.kg-blocks {
  display: flex;
  gap: 16px;
  align-items: flex-start;
}
/* 需求-009：两个小组件各自成卡，边界清晰 */
.kg-blocks .kg-block {
  flex: 1;
  min-width: 0;
  background: var(--paper-soft, #f8f9fa);
  border: 1px solid var(--paper-line, #eef0f1);
  border-radius: 8px;
  padding: 10px 12px;
}
/* 2026-08-17 第二批：内容分布块加宽，分类名完整显示 */
.kg-blocks .kg-block.domain {
  flex: 1.6;
}
@media (max-width: 560px) {
  .kg-blocks {
    flex-direction: column;
  }
  .kg-blocks .kg-block {
    width: 100%;
  }
}
/* 需求-009：饼图删除，骨架只留文字分类列表 */
.skel-list {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.pie-row {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 0.75rem;
}
/* 2026-08-17 第二批：饼图删除但保留多色小点 */
.pie-row .sw {
  width: 10px;
  height: 10px;
  border-radius: 3px;
  flex-shrink: 0;
}
.pie-row .nm {
  flex: 1;
  min-width: 0;
  color: var(--ui-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pie-row .ct {
  color: var(--ui-muted);
  flex-shrink: 0;
}
.pie-row .pc {
  color: var(--ui-text);
  flex-shrink: 0;
  min-width: 34px;
  text-align: right;
}
.kg-block {
  margin-bottom: 14px;
}
.kg-block:last-child {
  margin-bottom: 0;
}
.kg-sub {
  font-size: 0.8125rem;
  font-weight: 500;
  color: var(--ui-text);
  margin-bottom: 8px;
  display: flex;
  align-items: baseline;
  gap: 6px;
  /* 2026-08-17 第二批：小字说明与标题同一行，不换行 */
  flex-wrap: nowrap;
  white-space: nowrap;
}
.kg-note {
  font-size: 0.6875rem;
  font-weight: 400;
  color: var(--ui-muted);
}
.kg-empty {
  font-size: 0.75rem;
  color: var(--ui-muted);
  padding: 8px 0;
}
.kg-row {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 3px 0;
  font-size: 0.75rem;
}
.kg-name {
  flex: 1;
  min-width: 0;
  color: var(--ui-secondary);
  /* 2026-08-17 第二批：分类名完整显示，不省略 */
  overflow: visible;
  white-space: normal;
}
/* 内容分布的展开按钮 */
.kg-toggle {
  padding: 0;
  width: 16px;
  height: 16px;
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 0.6875rem;
  font-weight: 600;
  color: var(--ui-link);
  border: 1px solid var(--paper-secondary-line, #a5d8f3);
  border-radius: 4px;
  background: var(--ui-card);
  cursor: pointer;
  user-select: none;
}
.kg-toggle:hover {
  background: var(--ui-secondary-soft);
}
.kg-toggle.is-leaf {
  visibility: hidden;
}
.kg-name.d1 {
  color: var(--ui-text);
  font-weight: 500;
}
.kg-tag {
  font-size: 0.6875rem;
  color: var(--ui-muted);
  background: var(--paper-soft, #f1f2f3);
  border-radius: 4px;
  padding: 1px 5px;
  margin-left: 4px;
}
.kg-count {
  color: var(--ui-muted);
  flex-shrink: 0;
}
.kg-pct {
  color: var(--ui-text);
  flex-shrink: 0;
  min-width: 34px;
  text-align: right;
}
.kg-bar {
  width: 48px;
  height: 6px;
  border-radius: 3px;
  background: var(--paper-soft, #f1f2f3);
  flex-shrink: 0;
  overflow: hidden;
}
.kg-bar i {
  display: block;
  height: 100%;
  background: var(--ui-second);
  border-radius: 3px;
}
@media(min-width:768px){.creator-home{height:calc(100dvh - 60px);box-sizing:border-box;min-height:0}.creator-home>.ch-header{flex-shrink:0}.creator-home>.ch-main{overscroll-behavior:contain}}
</style>
