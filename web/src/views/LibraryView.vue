<script setup>
import HelpTooltip from '@/components/HelpTooltip.vue'
import { CONCEPT_HELP } from '@/utils/helpTooltip.js'
import { ref, computed, watch, onMounted, onBeforeUnmount, onActivated, nextTick } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { useLibrary } from '@/composables/useLibrary.js'
import { useAuthStore } from '@/stores/auth.js'
import VideoCard from '@/components/VideoCard.vue'
import ResolveVideoLink from '@/components/library/ResolveVideoLink.vue'
import MobileLibrary from '@/components/library/MobileLibrary.vue'
import SkeletonBox from '@/components/SkeletonBox.vue'
import DesktopLibraryFilters from '@/components/library/DesktopLibraryFilters.vue'
import { STATUS_LABELS } from '@/config/library.js'
import { getMapStats } from '@/api/knowledge.js'

const COVER_PREF_KEY = 'bili-v2-cover-default'
function readCoverDefault() {
  try {
    const v = localStorage.getItem(COVER_PREF_KEY)
    return v === 'true'
  } catch {
    return false
  }
}

const isMobile = ref(window.matchMedia('(max-width: 767px)').matches)
const mobileQuery = window.matchMedia('(max-width: 767px)')
function onMobileChange(event) {
  isMobile.value = event.matches
  // 手机仍只提供原来的两种逆序选项，缩窗时不遗留一个空的 select 值。
  if (event.matches && lib.sort.endsWith('_asc')) lib.sort = lib.sort.replace(/_asc$/, '')
}
const lib = useLibrary()
const auth = useAuthStore()
const sortField = computed(() => lib.sort.startsWith('imported') ? 'imported' : 'published')
const sortAscending = computed(() => lib.sort.endsWith('_asc'))
function selectSortField(field) { lib.sort = field + (sortAscending.value ? '_asc' : '') }
function toggleSortDirection() { lib.sort = sortField.value + (sortAscending.value ? '' : '_asc') }
let libraryScroll = 0
onBeforeRouteLeave(() => { libraryScroll = window.scrollY })
onActivated(async () => {
  await nextTick()
  requestAnimationFrame(() => window.scrollTo(0, libraryScroll))
})
const showCovers = ref(readCoverDefault())
watch(showCovers, (v) => {
  try {
    localStorage.setItem(COVER_PREF_KEY, String(v))
  } catch {}
})

// 四筛选共用useLibrary同一份已确认条件，面板草稿交给LibraryFilters。
const mapNodes = ref([])
const analysisTypes = ref([])
const selectedNode = computed(() => mapNodes.value.find(n => n.node_id === lib.nodeId) || null)

/* ---------- 类型 tabs：现行 10 种分析类型 + 全部（替代旧 VIDEO_TYPES） ---------- */
const TYPE_ORDER = [
  '科普讲解', '深度访谈', '事件分析', '观点论证', '数据解读',
  '思想梳理', '运作纪实', '实操演示', '战役叙事', '持仓复盘',
]
const typeTabs = computed(() =>
  [...analysisTypes.value].sort((a, b) => {
    const ia = TYPE_ORDER.indexOf(a.name_zh)
    const ib = TYPE_ORDER.indexOf(b.name_zh)
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib)
  }),
)

const activeFilterSummary = computed(() => {
  const filters = []
  if (lib.search.trim()) filters.push(`搜索词“${lib.search.trim()}”`)
  if (lib.deepSearch) filters.push('包含字幕全文')
  const creator = lib.creators.find((item) => item.id === lib.creatorId)
  if (creator) filters.push(`UP主“${creator.name}”`)
  if (selectedNode.value) filters.push(`内容领域“${selectedNode.value.name}”`)
  if (lib.analysisTypeIds.length) {
    const names = lib.analysisTypeIds
      .map((id) => typeTabs.value.find((item) => item.type_id === id)?.name_zh)
      .filter(Boolean)
    if (names.length) filters.push(`解读类型：${names.join('、')}`)
  }
  const statuses = STATUS_LABELS
    .filter((item) => lib.statusFilters.includes(item.key))
    .map((item) => item.label)
  if (statuses.length) filters.push(`分析状态：${statuses.join('、')}`)
  return filters
})

function clearSearchAndFilters() {
  lib.search = ''
  lib.deepSearch = false
  lib.statusFilters.splice(0)
  lib.analysisTypeIds = []
  lib.nodeId = null
  lib.creatorId = null
  lib.refresh()
}

const rm = ref(false)

onMounted(async () => {
  mobileQuery.addEventListener('change', onMobileChange)
  const mq = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : null
  if (mq) {
    rm.value = mq.matches
    mq.addEventListener('change', (e) => {
      rm.value = e.matches
    })
  }
  try {
    const res = await getMapStats()
    mapNodes.value = Array.isArray(res?.nodes) ? res.nodes : []
    analysisTypes.value = Array.isArray(res?.analysis_types) ? res.analysis_types : []
  } catch (e) {
    console.error('知识地图数据加载失败', e)
  }
})
onBeforeUnmount(() => {
  mobileQuery.removeEventListener('change', onMobileChange)
})
</script>

<template>
  <div v-if="isMobile"><ResolveVideoLink /><MobileLibrary :lib="lib" :nodes="mapNodes" :types="typeTabs" /></div>
  <section v-else class="library" :class="{ rm }">
    <aside class="sidebar" aria-label="搜索和UP主筛选">
      <ResolveVideoLink compact />
      <section class="sidebar-tools" aria-label="搜索">
        <h2>搜索</h2>
        <form class="search" role="search" @submit.prevent="lib.refresh"><input v-model="lib.search" type="search" aria-label="搜索文章" placeholder="搜索标题 / BV / UP主" @input="lib.onSearch"/><button aria-label="搜索" type="submit">⌕</button></form>
        <div class="deep-help-row"><label class="deep-toggle"><input v-model="lib.deepSearch" type="checkbox" @change="lib.onSearch"/>深度搜索 <small>含字幕全文</small></label><HelpTooltip label="深度搜索说明" :text="CONCEPT_HELP.deep" /></div>
        <label v-if="auth.isAdmin" class="cover-toggle"><input v-model="showCovers" type="checkbox"/>显示封面</label>
      </section>
      <section class="sidebar-sort" aria-label="排序">
        <div class="sort-heading"><h2>排序</h2><button class="sort-direction" :aria-label="`排序方向：${sortAscending ? '正序' : '逆序'}，点击切换`" :aria-pressed="sortAscending" @click="toggleSortDirection">{{ sortAscending ? '正序 ↑' : '逆序 ↓' }}</button></div>
        <div class="sort-fields" role="group" aria-label="排序依据"><button v-for="[key,label] in [['published','按发布时间'],['imported','按收录时间']]" :key="key" :data-sort-field="key" :aria-pressed="sortField===key" :class="{on:sortField===key}" @click="selectSortField(key)">{{ label }}</button></div>
      </section>
      <h2>UP 主 <small>{{ lib.creators.length }} 位</small></h2>
      <div class="creator-list" tabindex="0" aria-label="UP主名单">
        <button class="creator" :class="{on: !lib.creatorId}" :aria-pressed="!lib.creatorId" @click="lib.selectCreator(null)"><span>全部 UP 主</span><small>{{ lib.creators.reduce((n,c)=>n+Number(c.video_count||0),0) }}</small></button>
        <button v-for="c in lib.visibleCreators" :key="c.id" class="creator" :class="{on: lib.creatorId === c.id}" :aria-pressed="lib.creatorId === c.id" @click="lib.selectCreator(c.id)"><span :title="c.name">{{ c.name }}</span><small>{{ c.video_count }}</small></button>
        <button v-if="lib.creatorOverflow" class="more-creators" @click="lib.toggleShowAllCreators">{{ lib.showAllCreators ? '收起名单' : `显示其余 ${lib.creatorOverflow} 位` }}</button>
      </div>
    </aside>
    <div class="main">
      <DesktopLibraryFilters :lib="lib" :nodes="mapNodes" :types="typeTabs" @clear="clearSearchAndFilters" />
        <div v-if="lib.loading && !lib.videos.length" class="grid skeleton-grid">
          <div v-for="n in 8" :key="n" class="skeleton-card">
            <SkeletonBox v-if="showCovers" width="100%" height="120px" radius="8px" />
            <SkeletonBox width="90%" height="16px" />
            <SkeletonBox width="60%" height="14px" />
            <SkeletonBox width="40%" height="14px" />
          </div>
        </div>
        <div v-else-if="lib.error" class="empty err">加载失败：{{ lib.error }}</div>
        <!-- B9：服务端筛选后的 0 条结果走同一空态（K4 坑：0 条必须正常显示空态） -->
        <div v-else-if="!lib.videos.length" class="empty search-empty">
          <strong>没找到匹配的视频，试试换个关键词，或清空筛选条件。</strong>
          <p v-if="activeFilterSummary.length" class="active-filters">
            当前条件：{{ activeFilterSummary.join(' · ') }}
          </p>
          <button class="btn-ghost" @click="clearSearchAndFilters">
            清空搜索和筛选
          </button>
        </div>

        <div v-else class="grid">
          <VideoCard
            v-for="video in lib.videos"
            :key="video.id"
            :video="video"
            :show-cover="showCovers"
          />
        </div>

        <div v-if="lib.hasMore" class="more">
          <button
            class="btn-ghost"
            :disabled="lib.loadingMore"
            @click="lib.loadMore"
          >
            {{ lib.loadingMore ? '加载中…' : '加载更多' }}
          </button>
        </div>
    </div>
  </section>
</template>

<style scoped>
.library{display:grid;grid-template-columns:208px minmax(0,1fr);gap:20px;padding:20px 0 60px;color:var(--paper-text, #303b4a)}
.sidebar{position:sticky;top:80px;height:calc(100dvh - 100px);max-height:850px;display:flex;flex-direction:column;min-height:0;box-sizing:border-box;background:var(--ui-card);border:1px solid var(--ui-line);border-radius:10px;padding:12px;align-self:start}
.sidebar-tools{display:grid;gap:9px;padding-bottom:12px;border-bottom:1px solid var(--paper-line, #edf0f4);flex:none}.search{display:flex;align-items:center;border:1px solid var(--ui-line);border-radius:7px;background:var(--paper-soft, #f7f8fa);height:34px}.search input{min-width:0;width:100%;border:0;outline:0;background:none;padding:6px 8px;font-size:12px;color:inherit}.search:focus-within{border-color:var(--ui-second-hover)}.search button{border:0;background:none;padding:4px 8px;font-size:20px;color:var(--paper-secondary, #64748b);cursor:pointer}.deep-toggle,.cover-toggle{display:flex;align-items:center;gap:5px;font-size:11px;color:var(--paper-secondary, #64748b)}.deep-toggle small{font-size:10px;color:var(--paper-muted, #94a3b8);margin-left:auto}.sidebar h2{font-size:13px;display:flex;justify-content:space-between;margin:14px 4px 8px}.sidebar-tools h2{margin:0 0 2px}.sidebar h2 small{font-size:11px;font-weight:400;color:var(--paper-muted, #94a3b8)}.creator-list{overflow:auto;overscroll-behavior:contain;min-height:0;scrollbar-width:thin;flex:1}.creator{width:100%;display:flex;align-items:center;justify-content:space-between;gap:6px;min-height:35px;border:0;border-radius:6px;background:transparent;color:var(--paper-secondary, #657084);padding:7px 8px;text-align:left;cursor:pointer;font-size:12px}.creator span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.creator small{flex:none;font-size:10px;font-variant-numeric:tabular-nums}.creator:hover{background:var(--paper-soft, #f6f7f9)}.creator.on{background:var(--paper-accent-soft, #eef8fc);color:var(--paper-accent-hover, #0088be);font-weight:600}.more-creators{width:100%;border:1px dashed var(--ui-line);background:var(--ui-card);color:var(--paper-muted, #7e899a);padding:8px;font-size:11px;border-radius:6px;cursor:pointer;margin-top:8px}
.sidebar-sort{flex:none;padding:10px 0 13px;border-bottom:1px solid var(--paper-line, #e1e7ec)}.sort-heading{display:flex;align-items:center;justify-content:space-between;margin:0 3px 9px}.sort-heading h2{margin:0}.sort-direction{border:1px solid var(--paper-line, #d8e3ea);border-radius:5px;background:var(--paper-soft, #f7f9fb);color:var(--paper-secondary, #526b7d);padding:3px 7px;font-size:11px;cursor:pointer;min-height:26px}.sort-fields{display:grid;grid-template-columns:1fr 1fr;gap:5px}.sort-fields button{border:1px solid var(--paper-line, #d8e3ea);background:var(--ui-card);color:var(--paper-secondary, #64748b);padding:7px 1px;border-radius:5px;font-size:11px;min-height:33px;cursor:pointer;white-space:nowrap}.sort-fields button.on{border-color:var(--paper-accent-line, #b8ddeb);color:var(--paper-accent-hover, #0088be);background:var(--paper-accent-soft, #eef8fc)}.sidebar-tools{border-bottom-color:var(--paper-line, #e1e7ec)}
.main{min-width:0}.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px}.skeleton-card{display:flex;flex-direction:column;gap:10px;border:1px solid var(--ui-line);background:var(--ui-card);border-radius:10px;padding:12px}.empty{padding:60px 12px;text-align:center;color:var(--paper-muted, #8893a1);font-size:14px;line-height:1.7}.empty strong{font-weight:500;color:var(--paper-secondary, #526174)}.active-filters{font-size:12px}.err{color:var(--paper-accent-hover, #c45167)}.more{text-align:center;margin-top:20px}.btn-ghost{border:1px solid var(--ui-line);border-radius:7px;background:var(--ui-card);color:var(--paper-secondary, #657084);padding:9px 14px;cursor:pointer}
@media (min-width:768px) and (max-width:1099px){.library{grid-template-columns:180px minmax(0,1fr);gap:14px}.grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (min-width:1100px) and (max-width:1199px){.grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(prefers-reduced-motion:reduce){.library *{animation:none!important;transition:none!important}}
.deep-help-row{display:flex;align-items:center}
</style>
