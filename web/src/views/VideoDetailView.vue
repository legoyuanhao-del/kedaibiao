<script setup>
import { ref, computed, onMounted, onUnmounted, nextTick, watch, provide, onActivated, onDeactivated } from 'vue'
import { useRoute, useRouter, RouterLink } from 'vue-router'
import MobileDetailHeader from '@/components/reading/MobileDetailHeader.vue'
import HelpTooltip from '@/components/HelpTooltip.vue'
import { readingCue } from '@/utils/readingCues.js'
import { vReadingTab } from '@/directives/readingTab.js'
import { createDetailScrollMemory } from '@/utils/detailScroll.js'
import { desktopParagraphOverview, extractParagraphOverview, stripParagraphLead, paragraphOrigin, legacyParagraphDisplay } from '@/utils/paragraphDisplay.js'
import ReadingDirectory from '@/components/reading/ReadingDirectory.vue'
import { useReadingDirectory } from '@/composables/useReadingDirectory.js'
import { useMobileDetailNavigation } from '@/composables/useMobileDetailNavigation.js'
import { useVideoDetail } from '@/composables/useVideoDetail.js'
import { useAuthStore } from '@/stores/auth.js'
import { sourceVideoUrl, videoPath, videoKey as businessVideoKey } from '@/utils/videoLinks.js'
import { useJobStore } from '@/stores/jobs.js'
import MarkdownRenderer from '@/components/MarkdownRenderer.vue'
import { readingGuide } from '@/utils/readingGuide.js'
import { legacyArticleSections, legacyClaimTargets } from '@/utils/legacyReading.js'
import ReadingGuide from '@/components/reading/ReadingGuide.vue'
import TimelineOutline from '@/components/reading/TimelineOutline.vue'
import StructuredSummary from '@/components/StructuredSummary.vue'
import StructuredAnalysis from '@/components/StructuredAnalysis.vue'
import OfficialAnalysisRequest from '@/components/OfficialAnalysisRequest.vue'
import ParagraphSummaryRequest from '@/components/ParagraphSummaryRequest.vue'
import VideoFeedbackDialog from '@/components/VideoFeedbackDialog.vue'
import SafetyRefusalNotice from '@/components/reading/SafetyRefusalNotice.vue'
import { SAFETY_STAGE_TABS, SAFETY_REFUSAL_TITLE, safetyStages, blockedAnalysisScopes } from '@/utils/safetyRefusals.js'
import { NON_KNOWLEDGE_HINT } from '@/utils/videoClassification.js'
import MotionRequest from '@/components/MotionRequest.vue'
import MotionEmbed from '@/components/analysis/MotionEmbed.vue'
import MotionPageMenus from '@/components/analysis/MotionPageMenus.vue'
import { listVideoMotions } from '@/api/motions.js'
import { canonicalStringify, loadStaticMotionEntries, motionCandidatesFor, matchAnalysisMotions, dynamicMotionCandidates, matchDynamicMotions, invalidDeclaredContentForm } from '@/utils/componentMotionRegistry.js'
import { sha256Hex } from '@/utils/sha256.js'
import { currentOfficialAnalysis, officialTopicLabel, preserveReadingIndex } from '@/utils/topicReadingTabs.js'
import ContentReviewPanel from '@/components/ContentReviewPanel.vue'
import {
  getAnalysisChainStatus,
  captureVideo,
  rejudgeVideo,
  overrideNonKnowledge,
} from '@/api/videos.js'
import { getVideoClassification } from '@/api/knowledge.js'
import {
  copyShareUrl,
  openHtmlDocument,
  downloadText,
  currentExportHtml,
  safeBaseName,
  buildStandaloneHtml,
  analysisExportKey,
  buildAnalysisTabsHtml,
  buildOverviewExportTabsHtml,
  isOverviewExportAvailable,
  OVERVIEW_EXPORT_TABS,
  DETAIL_TAB_LABELS,
} from '@/utils/export.js'

import {
  overviewSummaryData,
  parseSummaryJson,
} from '@/utils/overview.js'
import SkeletonBox from '@/components/SkeletonBox.vue'
import { formatDateShort, formatDuration, formatTimestamp } from '@/utils/format.js'
import { addSystemSummaryTimestamps, normalizeMergedQuickSummary, normalizeParagraphSummaryTitle } from '@/utils/paragraph.js'
import { useFeatureFlags } from '@/composables/useFeatureFlags.js'

const route = useRoute()
const router = useRouter()
const videoKey = computed(() => route.name === 'VideoDetail' ? route.params.key : null)
const videoPart = computed(() => route.query.p)
const detailRouteKey = computed(() => JSON.stringify([String(videoKey.value || ''), videoPart.value ?? null]))
const detailVisit = ref(0)
watch(detailRouteKey, () => { detailVisit.value += 1 }, { flush: 'sync' })

// 详情页里的局部异步动作也必须归属到发起时的路由视频。详情 composable
// 保护了读接口；这里再保护弹窗、提示条和 job 回调，避免旧视频完成后改写新页。
function routeVideoKey() {
  return `${detailRouteKey.value}:${detailVisit.value}`
}
function isCurrentRouteVideo(key) {
  return String(key || '') === routeVideoKey()
}

const d = useVideoDetail(videoKey, videoPart)
const auth = useAuthStore()
const jobStore = useJobStore()
// 普通用户受 prompt_v2_shadow 开关控制；管理员始终可进入只读验收预览。
const { promptV2Shadow } = useFeatureFlags()

// 新知识分类尚在校准期：只与旧标签并列展示，绝不影响现有视频页的分类、筛选或入口。
const trialClassification = ref(null)
const hasTrialClassification = computed(() => Boolean(trialClassification.value))

const newClassificationStatus = computed(() => (
  trialClassification.value?.knowledge_status || 'unclassified'
))

const newClassificationPathText = computed(() => {
  const tc = trialClassification.value
  if (!tc) return ''
  const segments = tc.path_segments
  if (Array.isArray(segments) && segments.length) {
    return segments.map((s) => s.name).join(' > ')
  }
  return tc.path_text || ''
})

// R2：只判到一级（depth==1）→ 二级位置显示"待细分"（depth 取自 taxonomy_nodes，无冗余字段）
const newClassificationPending = computed(() => {
  const tc = trialClassification.value
  if (!tc || tc.knowledge_status !== 'knowledge') return false
  const segments = Array.isArray(tc.path_segments) ? tc.path_segments : []
  if (!segments.length) return false
  return Number(segments[segments.length - 1]?.depth) <= 1
})

const newClassificationDisplayPath = computed(() => {
  const base = newClassificationPathText.value
  if (!base) return ''
  return newClassificationPending.value ? `${base} > 待细分` : base
})

async function loadTrialClassification(key, requestRouteKey = routeVideoKey()) {
  if (!key) {
    if (isCurrentRouteVideo(requestRouteKey)) trialClassification.value = null
    return
  }
  try {
    const data = await getVideoClassification(key)
    if (isCurrentRouteVideo(requestRouteKey)) trialClassification.value = data
  } catch {
    // 这是不影响阅读的辅助信息；接口暂不可用时不打断视频详情页。
    if (isCurrentRouteVideo(requestRouteKey)) trialClassification.value = null
  }
}

watch(() => d.internalId, (id) => {
  trialClassification.value = null
  loadTrialClassification(id, routeVideoKey())
}, { immediate: true })

// 深链和用户已有选择优先，只在首次装载缺省入口时选默认内容。
let defaultTabPending = false
watch([detailRouteKey, () => route.query.tab], ([, requested]) => {
  defaultTabPending = !requested || requested === 'overview'
  if (requested === 'overview') d.activeTab = d.formalSummary ? 'formal' : 'points'
  else if (requested === 'materials') d.activeTab = 'points'
  else if (requested && d.TABS.some(tab => tab.key === requested)) d.activeTab = requested
}, { immediate: true })

watch(() => d.loading, loading => {
  if (!loading && d.video && defaultTabPending) {
    d.activeTab = d.formalSummary ? 'formal' : 'points'
    defaultTabPending = false
  }
})

const MATERIAL_TABS = ['points', 'quick', 'transcript']
const isDetailActive = ref(true)
const motionEmbed = ref(null)
const motionDisplay = ref({ canTheme: false, canAccent: false })
const detailScroll = createDetailScrollMemory()
const mobileBodyScroll = new Map()
detailScroll.settled(detailScroll.begin(detailRouteKey.value, d.activeTab, { y: 0, transcript: 0 }))
const isMaterials = computed(() => MATERIAL_TABS.includes(d.activeTab))
const visibleDetailTabs = computed(() => d.TABS.filter(tab => !['points', 'transcript'].includes(tab.key)).map(tab => tab.key === 'quick' ? { ...tab, key: 'materials', label: '资料' } : tab))
function selectPrimaryTab(tab) {
  d.activeTab = tab === 'materials' ? 'points' : tab
}
function isPrimaryTab(tab) { return tab.key === 'materials' ? isMaterials.value : d.activeTab === tab.key }
const stickyHead = ref(null)
const contentRef = ref(null)
const toolsRef = ref(null)
let toolsLayoutObserver
let toolsMeasureFrame = 0
function measureTools() {
  const tools = toolsRef.value
  if (!tools || !tools.isConnected) return
  if (window.matchMedia('(max-width: 767px)').matches) { tools.style.removeProperty('max-height'); return }
  const stickyTop = Number.parseFloat(getComputedStyle(tools).top) || 76
  // 高度只取视口余量；不能用包含侧栏自身的 grid 底边反推高度，短页会越测越矮。
  // 页尾边界交给原生 sticky，栏内内容超过视口时正常滚动。
  const top = Math.max(stickyTop, tools.getBoundingClientRect().top)
  const value = `${Math.max(80, Math.floor(window.innerHeight - 12 - top))}px`
  if (tools.style.maxHeight !== value) tools.style.maxHeight = value
}
function scheduleToolsMeasure() {
  cancelAnimationFrame(toolsMeasureFrame)
  toolsMeasureFrame = requestAnimationFrame(measureTools)
}
watch(toolsRef, tools => {
  toolsLayoutObserver?.disconnect()
  const workspace = tools?.closest('.workspace')
  if (workspace) { toolsLayoutObserver = new ResizeObserver(scheduleToolsMeasure); toolsLayoutObserver.observe(workspace) }
  scheduleToolsMeasure()
}, { flush: 'post' })
onMounted(() => { window.addEventListener('scroll', scheduleToolsMeasure, { passive: true }); window.addEventListener('resize', scheduleToolsMeasure) })
onUnmounted(() => { toolsLayoutObserver?.disconnect(); cancelAnimationFrame(toolsMeasureFrame); window.removeEventListener('scroll', scheduleToolsMeasure); window.removeEventListener('resize', scheduleToolsMeasure) })

const transcriptRef = ref(null)

// 7A：合并单元（merge_map 非空）判断 + 字幕分P 边界分割线
const isMergedUnit = computed(() => Boolean(d.mergeMap && d.mergeMap.length))
const mergeMapSorted = computed(() => {
  if (!isMergedUnit.value) return []
  return [...d.mergeMap].sort((a, b) => (Number(a.order_index) || 0) - (Number(b.order_index) || 0))
})
// 每段字幕所在源分P（按 merge_map.time_offset_sec 定位），并在 part 交界处标记分割线
const transcriptRows = computed(() => {
  const segs = d.transcriptSegments
  if (!isMergedUnit.value) {
    return segs.map((seg, idx) => ({ seg, idx, href: videoAt(seg.from ?? seg.start), partStart: false, partLabel: '', partNo: '' }))
  }
  const map = mergeMapSorted.value
  const offsets = map.map((m) => Number(m.time_offset_sec) || 0)
  const partIndexOf = (sec) => {
    let pi = 0
    for (let i = 0; i < offsets.length; i += 1) {
      if (offsets[i] <= sec) pi = i
      else break
    }
    return pi
  }
  return segs.map((seg, idx) => {
    const from = Number(seg.from ?? seg.start ?? 0)
    const pi = partIndexOf(from)
    const prevFrom = idx > 0 ? Number(segs[idx - 1].from ?? segs[idx - 1].start ?? 0) : -1
    const prevPi = idx > 0 ? partIndexOf(prevFrom) : -1
    const partStart = idx > 0 && pi !== prevPi
    const entry = map[pi] || {}
    return {
      seg,
      idx,
      href: videoAt(seg.from ?? seg.start),
      partStart,
      partLabel: partStart ? `以下来自原 P${entry.page_number ?? '?'}` : '',
      partNo: entry.page_number != null ? String(entry.page_number) : '',
    }
  })
})
const overviewExportTabs = ref(['formal', 'analysis'])
function updateHeadHeight() {
  const el = stickyHead.value
  if (!el) return
  const h = el.getBoundingClientRect().height
  document.documentElement.style.setProperty('--vd-head-height', `${h}px`)
  scheduleToolsMeasure()
}

let detailHeadObserver
watch(stickyHead, element => {
  detailHeadObserver?.disconnect()
  if (element) { detailHeadObserver = new ResizeObserver(updateHeadHeight); detailHeadObserver.observe(element); updateHeadHeight() }
}, { flush: 'post' })
onMounted(() => {
  updateHeadHeight()
  window.addEventListener('resize', updateHeadHeight)
})
onUnmounted(() => {
  detailHeadObserver?.disconnect()
  window.removeEventListener('resize', updateHeadHeight)
})

const canRunLLM = computed(() => !auth.accountsClosed && auth.isLoggedIn)

function visibleTabLabel(tab) {
  return ({
    quick: '分段概要',
    formal: '全文梳理',
    analysis: '专题解读',
  })[tab.key] || tab.label
}

// U12/J13：详情页只消费 C1 的单 job 前向链状态，前端不再串旧生成接口。
const ANALYSIS_CHAIN_STEPS = [
  { key: 'formal_summary', label: '全文梳理' },
  { key: 'classification', label: '内容分类' },
  { key: 'typed_analysis', label: '专题解读' },
  { key: 'components', label: '内容结构整理' },
]
const ANALYSIS_CHAIN_STATUS_LABELS = {
  unknown: '信息不足',
  not_started: '未开始',
  queued: '排队中',
  running: '进行中',
  partial: '部分完成',
  pending: '待细分',
  invalid: '分类已失效',
  failed: '失败',
  completed: '已完成',
  not_applicable: '不适用',
}
const analysisChain = ref(null)
const analysisChainSubmitting = ref(false)
const analysisChainError = ref('')
let analysisChainPollTimer = null
let analysisChainWasActive = false
// 每次换视频或卸载都使旧请求失效，防止慢响应回写到新视频。
let analysisChainPollGeneration = 0
// POST 另有自己的归属代号：旧提交 finally 不能解锁新视频的提交。
let analysisChainSubmitGeneration = 0

function analysisChainVideoKey() {
  return d.internalId || ''
}

const analysisChainRunning = computed(() => {
  const state = analysisChain.value || {}
  const jobStatus = state.job?.status
  return jobStatus === 'queued' || jobStatus === 'running'
    || state.overall_status === 'queued' || state.overall_status === 'running'
})

function chainStepsForPage(scope) {
  return scope === 'standardize' ? ANALYSIS_CHAIN_STEPS.slice(0, 2) : ANALYSIS_CHAIN_STEPS
}

function analysisChainStep(scope, key) {
  const step = analysisChain.value?.steps?.[key]
  // 接口未返回前只表示“尚未读取”，不把它冒充为后端完成。
  return step || { status: 'unknown' }
}

function analysisChainStepLabel(scope, key) {
  return ANALYSIS_CHAIN_STATUS_LABELS[analysisChainStep(scope, key).status] || '信息不足'
}

function stopAnalysisChainPolling() {
  if (analysisChainPollTimer) window.clearTimeout(analysisChainPollTimer)
  analysisChainPollTimer = null
  analysisChainPollGeneration += 1
}

function scheduleAnalysisChainPoll(key, generation) {
  if (!key || generation !== analysisChainPollGeneration) return
  if (analysisChainPollTimer) window.clearTimeout(analysisChainPollTimer)
  analysisChainPollTimer = window.setTimeout(() => {
    analysisChainPollTimer = null
    refreshAnalysisChain(key, generation)
  }, 1800)
}

async function refreshAnalysisChain(key = analysisChainVideoKey(), generation = analysisChainPollGeneration) {
  if (auth.accountsClosed) {
    stopAnalysisChainPolling()
    analysisChain.value = null
    analysisChainError.value = ''
    return false
  }
  if (!key || generation !== analysisChainPollGeneration) return false
  try {
    const state = await getAnalysisChainStatus(key)
    if (generation !== analysisChainPollGeneration || key !== analysisChainVideoKey()) return false
    analysisChainError.value = ''
    analysisChain.value = state
  } catch (e) {
    if (generation !== analysisChainPollGeneration || key !== analysisChainVideoKey()) return false
    analysisChainError.value = '任务状态暂时无法读取，请稍后刷新。'
    // 已知任务仍在跑时，网络短断不能终止轮询；下一次成功读取会自然清掉此提示。
    if (analysisChainRunning.value || analysisChainWasActive) scheduleAnalysisChainPoll(key, generation)
    return false
  }
  if (analysisChainRunning.value) {
    analysisChainWasActive = true
    scheduleAnalysisChainPoll(key, generation)
  } else {
    if (analysisChainPollTimer) window.clearTimeout(analysisChainPollTimer)
    analysisChainPollTimer = null
    if (analysisChainWasActive) {
      analysisChainWasActive = false
      d.refresh()
    }
  }
  return true
}


watch(
  () => d.internalId,
  () => {
    stopAnalysisChainPolling()
    analysisChainSubmitGeneration += 1
    analysisChainSubmitting.value = false
    analysisChain.value = null
    analysisChainError.value = ''
    analysisChainWasActive = false
    const key = analysisChainVideoKey()
    refreshAnalysisChain(key, analysisChainPollGeneration)
  },
  { immediate: true },
)

onUnmounted(() => {
  stopAnalysisChainPolling()
  analysisChainSubmitGeneration += 1
})

function isRunning(key) {
  const id = d.internalId
  // 优先内部视频ID；只有无精确ID的旧BV任务才兼容P1，不能冒认同BV的P2。
  return jobStore.activeJobs.some(j => {
    if (j.label !== key || !id) return false
    const exactId = j.video_id || j.videoId
    if (exactId && /^\d+$/.test(String(exactId))) return String(exactId) === String(id)
    return Number(d.video?.page_number || 1) === 1 && (j.target_bvid || j.video_bvid || exactId) === d.video?.bvid
  })
}

const exportBaseName = computed(() => safeBaseName(d.video?.title) + '_' + businessVideoKey(d.video) + '_' + (DETAIL_TAB_LABELS[d.activeTab] || d.activeTab))
const shareMessage = ref('')

function shareUrl() {
  return window.location.origin + videoPath(d.video || videoKey.value, { query: route.query, tab: d.activeTab, hash: route.hash })
}

async function shareDetail() {
  const copied = await copyShareUrl(shareUrl())
  shareMessage.value = copied ? '站内页面链接已复制。' : '请从弹出的输入框手动复制站内页面链接。'
}

async function buildSelectedExportDocument() {
  if (d.activeTab === 'motion') return ''
  let innerHtml = ''
  if (d.activeTab === 'analysis') innerHtml = await buildAnalysisTabsHtml(selectedAnalysisExportTabs.value)
  else if (d.activeTab === 'overview') innerHtml = await buildOverviewExportTabsHtml(overviewExportTabs.value, overviewExportContext.value)
  else innerHtml = currentExportHtml(contentRef.value, d.activeTab, d)
  const classification = newClassificationDisplayPath.value
    || trialClassification.value?.analysis_type_name
    || d.video?.sub_category
    || d.video?.video_type
    || ''
  return innerHtml ? buildStandaloneHtml(d.video?.title || '导出', innerHtml, {
    title: d.video?.title || '',
    creator: d.video?.creator_name || '',
    publishedAt: publishedDate(d.video),
    category: classification,
  }) : ''
}

async function openExportHtml() {
  const requestRouteKey = routeVideoKey()
  const documentHtml = await buildSelectedExportDocument()
  if (!isCurrentRouteVideo(requestRouteKey)) return
  if (!documentHtml) return alert('当前选择没有可打开的内容')
  openHtmlDocument(documentHtml)
}

async function downloadHtml() {
  const requestRouteKey = routeVideoKey()
  const documentHtml = await buildSelectedExportDocument()
  if (!isCurrentRouteVideo(requestRouteKey)) return
  if (!documentHtml) return alert('当前选择没有可导出的内容')
  downloadText(exportBaseName.value + '.html', documentHtml, 'text/html;charset=utf-8')
}

const analysisTabIdx = ref(0)
const officialAnalysisSource = computed(() => currentOfficialAnalysis(d.analyses || []))
const analysisTabs = computed(() => {
  const source = officialAnalysisSource.value
  const official = [{ kind: 'official', label: officialTopicLabel(source), content: source?.content_markdown || '', source, locked: true }]
  return official
})

// 17A：B5「旧坐标」/ B8「旧版无骨架」的前端聚合与标记已撤下（历史分析数据不动）

const currentAnalysisTab = computed(() => analysisTabs.value[analysisTabIdx.value] || null)
const officialAnalysisTab = computed(() => analysisTabs.value[0])
function selectReadingTab(index) {
  analysisTabIdx.value = index
  d.activeTab = 'analysis'
}
// 动画只绑定当前可见的站内正式专题；同号用户/社区记录不能命中静态登记。
const motionEntries = ref([])
const motionVisited = ref(false)
watch([() => d.activeTab, detailRouteKey], ([tab], old) => {
  if (old && old[1] !== detailRouteKey.value) motionVisited.value = false
  if (tab === 'motion') motionVisited.value = true
}, { immediate: true, flush: 'sync' })
const motionState = ref('none')
const motionSourceKey = ref('')
let motionEpoch = 0
const readingSourceKey = computed(() => `${routeVideoKey()}:${currentAnalysisTab.value?.kind || ''}:${currentAnalysisTab.value?.source?.id || ''}`)
const directoryEnabled = computed(() => ['formal', 'analysis'].includes(d.activeTab))
const componentDirectoryEnabled = computed(() => d.activeTab === 'analysis')
const directorySource = computed(() => `${readingSourceKey.value}:${d.activeTab}:${d.formalSummary?.id || ''}`)
const { entries: directoryEntries, currentId: directoryCurrent, navigate: directoryNavigate, refresh: refreshDirectory } = useReadingDirectory({ contentRef, enabled: directoryEnabled, sourceKey: directorySource, componentTargets: componentDirectoryEnabled })
function navigateDirectory(id) { detailScroll.cancel(); return directoryNavigate(id) }
async function jumpMotionSection(section) {
  if (typeof section !== 'string' || !section || section.length > 60 || d.activeTab !== 'motion') return
  const source = motionSourceKey.value
  selectReadingTab(0)
  detailScroll.cancel()
  await nextTick()
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
  if (motionSourceKey.value !== source || d.activeTab !== 'analysis') return
  refreshDirectory()
  const target = directoryEntries.value.find(entry => entry.title === section)
  if (target) await navigateDirectory(target.id)
}
// 桌面六视图各记自己的位置；手机保留原有导航/书签行为。
let detailTabEpoch = 0
watch([detailRouteKey, () => d.activeTab], async ([owner, tab], previous) => {
  const visit = ++detailTabEpoch
  if (previous?.[0] === owner && !d.loading && !defaultTabPending && route.query.tab !== tab) router.replace({ query: { ...route.query, tab }, hash: route.hash })
  const desktop = !window.matchMedia('(max-width: 767px)').matches
  const ticket = detailScroll.begin(owner, tab, { y: d.loading ? 0 : window.scrollY, transcript: transcriptRef.value?.scrollTop || 0 })
  if (!desktop && previous?.[0] === owner && previous?.[1] === 'analysis') mobileBodyScroll.set(readingSourceKey.value, window.scrollY)
  if (previous?.[0] !== owner) mobileBodyScroll.clear()
  if (desktop) {
    await nextTick()
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
    const saved = detailScroll.target(ticket)
    if (visit !== detailTabEpoch || !saved) return
    if (transcriptRef.value) transcriptRef.value.scrollTop = saved.transcript
    window.scrollTo({ top: saved.y, behavior: 'instant' })
    detailScroll.settled(ticket)
  } else if (tab === 'motion' || previous?.[1] === 'motion') {
    await nextTick()
    if (visit !== detailTabEpoch) return
    window.scrollTo({ top: tab === 'analysis' ? mobileBodyScroll.get(readingSourceKey.value) || 0 : 0, behavior: 'instant' })
  }
}, { flush: 'sync' })
const motionRefresh = ref(0)
// 进入/回到当前页自动核新版本；仅可见动画页每30秒核一次，不建推送平台。
watch([() => d.activeTab, isDetailActive], ([tab, active], _old, onCleanup) => {
  if (tab !== 'motion' || !active) return
  const refresh = () => { if (document.visibilityState === 'visible') motionRefresh.value++ }
  refresh()
  const timer = setInterval(refresh, 30000)
  window.addEventListener('focus', refresh)
  onCleanup(() => { clearInterval(timer); window.removeEventListener('focus', refresh) })
}, { immediate: true })
onActivated(() => { isDetailActive.value = true })
onDeactivated(() => { isDetailActive.value = false })
watch(
  [officialAnalysisSource, detailRouteKey, isDetailActive, motionRefresh],
  async ([source, , active], _old, onCleanup) => {
    const epoch = ++motionEpoch
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    const keepPlaying = source === _old?.[0] && _old?.[1] === detailRouteKey.value && motionState.value === 'ready'
    if (!keepPlaying) { motionEntries.value = []; motionSourceKey.value = ''; motionState.value = 'none' }
    if (!active || !source || Number(source.is_official) !== 1
      || (source.publication_status || 'published') !== 'published'
      || (source.version_status || 'current') !== 'current') return
    const videoId = d.internalId
    if (!videoId) return
    let candidates = []
    if (!keepPlaying) motionState.value = 'checking'
    try {
      const staticEntries = await loadStaticMotionEntries({ videoId: businessVideoKey(d.video), signal: controller.signal }).catch(() => [])
      candidates = motionCandidatesFor(source.id, staticEntries).filter(entry => Number(entry.videoId) === Number(videoId))
      const articleSha256 = await sha256Hex(source.content_markdown || '')
      if (!articleSha256) throw new Error('无法校验来源')
      const json = typeof source.content_json === 'string' ? JSON.parse(source.content_json) : (source.content_json || {})
      const componentFingerprints = Object.create(null)
      for (const component of json?.structure?.components || []) {
        if (component?.component_id) {
          if (Object.hasOwn(componentFingerprints, component.component_id)) throw new Error('重复组件身份')
          componentFingerprints[component.component_id] = await sha256Hex(canonicalStringify(component))
        }
      }
      if (epoch !== motionEpoch || controller.signal.aborted) return
      const binding = { analysisId: source.id, articleSha256, componentFingerprints }
      const hits = matchAnalysisMotions(binding, staticEntries).filter(entry => candidates.includes(entry))
      const sourceKey = `${videoId}:${source.id}:${articleSha256}:${await sha256Hex(canonicalStringify(componentFingerprints))}`
      if (epoch !== motionEpoch || controller.signal.aborted) return
      // Static entries become playable before the optional network branch resolves.
      if (!keepPlaying) {
        motionEntries.value = hits
        motionSourceKey.value = sourceKey
        motionState.value = hits.length ? 'ready' : candidates.length ? 'stale' : 'checking'
      }
      if ((source.publication_status !== 'published' && source.publication_status !== null) || source.version_status !== 'current') {
        if (!hits.length && !candidates.length) motionState.value = 'none'
        return
      }
      try {
        const result = await listVideoMotions(businessVideoKey(d.video), { signal: controller.signal })
        if (epoch !== motionEpoch || controller.signal.aborted) return
        if (invalidDeclaredContentForm(result?.items, source.id, articleSha256)) {
          const error = new Error('动画文字与框架校验未通过');error.code='motion_content_form_invalid';throw error
        }
        const dynamicCandidates = dynamicMotionCandidates(result?.items, source.id)
        const dynamicHits = matchDynamicMotions(result?.items, binding)
        motionSourceKey.value = sourceKey
        motionEntries.value = dynamicHits.length ? dynamicHits : hits
        motionState.value = motionEntries.value.length ? 'ready' : candidates.length || dynamicCandidates.length ? 'stale' : 'none'
      } catch (error) {
        if (epoch !== motionEpoch || controller.signal.aborted) return
        if (error?.code === 'motion_content_form_invalid') {motionEntries.value=[];motionState.value='content-invalid';return}
        // A missing/slow dynamic service never clears a valid static animation.
        if (!hits.length && !candidates.length) motionState.value = 'unavailable'
      }
    } catch {
      if (epoch === motionEpoch && !controller.signal.aborted) motionState.value = 'error'
    }
  }, { immediate: true, deep: true, flush: 'sync' },
)


// 只从详情页已经拿到的可见版本中选择；不会为了导出去请求管理端历史版本。
// key 由来源种类和后端记录 id 组成，同名分析也不会互相串选。
const selectedAnalysisExportKeys = ref([])
const analysisExportInitializedForVisit = ref(false)
const analysisExportEntries = computed(() => analysisTabs.value.map((tab, index) => ({
  tab,
  index,
  key: analysisExportKey(tab, index),
})).filter(entry => entry.tab.source))
const selectedAnalysisExportTabs = computed(() => {
  if (analysisExportEntries.value.length <= 1) return analysisExportEntries.value.map(entry => entry.tab)
  const selected = new Set(selectedAnalysisExportKeys.value)
  return analysisExportEntries.value
    .filter((entry) => selected.has(entry.key))
    .map((entry) => entry.tab)
})
watch(detailRouteKey, () => {
  // 版本页签和导出勾选属于当前视频，不能带到下一条视频。
  analysisTabIdx.value = 0
  selectedAnalysisExportKeys.value = []
  analysisExportInitializedForVisit.value = false
  overviewExportTabs.value = ['formal', 'analysis']
})
// 概览页的“类型化分析”沿用用户最后实际阅读的可见版本；没有可见版本时才回落详情默认值。
// 这个计算属性显式依赖 currentAnalysisTab，切换官方/社区/私有版本后再回到概览会重新构建 HTML。
const overviewExportContext = computed(() => ({
  ...d,
  paragraphSummaryMarkdown: quickSummarySource.value,
  currentAnalysis: currentAnalysisTab.value?.source || d.currentAnalysis,
}))
// 锚点计划含正文哈希校验，必须异步构建；两个出口只调用同一个完整文档构建函数。
const exportHasContent = computed(() => {
  if (d.activeTab === 'motion') return false
  if (d.activeTab === 'analysis') return selectedAnalysisExportTabs.value.length > 0
  if (d.activeTab === 'overview') return OVERVIEW_EXPORT_TABS.some((tab) =>
    overviewExportTabs.value.includes(tab.key) && isOverviewExportAvailable(tab.key, overviewExportContext.value),
  )
  return Boolean(currentExportHtml(contentRef.value, d.activeTab, d))
})

function isAnalysisExportSelected(key) {
  return selectedAnalysisExportKeys.value.includes(key)
}

function toggleAnalysisExportTab(key) {
  const selected = new Set(selectedAnalysisExportKeys.value)
  if (selected.has(key)) selected.delete(key)
  else selected.add(key)
  selectedAnalysisExportKeys.value = analysisExportEntries.value
    .filter((entry) => selected.has(entry.key))
    .map((entry) => entry.key)
}

function analysisExportOptionMeta(tab) {
  const source = tab?.source || {}
  return [source.created_by_display, source.model_name, source.created_at]
    .filter(Boolean)
    .join(' · ') || '来源信息未记录'
}

watch(
  () => [
    d.activeTab,
    currentAnalysisTab.value ? analysisExportKey(currentAnalysisTab.value, analysisTabIdx.value) : '',
    analysisExportEntries.value.map((entry) => entry.key).join('|'),
  ],
  ([activeTab, currentKey]) => {
    const available = new Set(analysisExportEntries.value.map((entry) => entry.key))
    const retained = selectedAnalysisExportKeys.value.filter((key) => available.has(key))
    if (activeTab !== 'analysis') {
      analysisExportInitializedForVisit.value = false
      if (retained.length !== selectedAnalysisExportKeys.value.length) selectedAnalysisExportKeys.value = retained
      return
    }
    // 每次进入类型化分析页，只在第一次默认选择正在阅读的那一份。
    // 用户随后手动取消全部选择，或改读另一版时，都不会被 watch 强行重新勾回。
    if (!analysisExportInitializedForVisit.value && currentKey) {
      selectedAnalysisExportKeys.value = [currentKey]
      analysisExportInitializedForVisit.value = true
    } else if (retained.length !== selectedAnalysisExportKeys.value.length) {
      selectedAnalysisExportKeys.value = retained
    }
  },
  { immediate: true },
)

// 8A 第三件：当前分析的结构状态（只读 content_json.structure.status；
// 旧数据无字段 → null，不显示任何提示，绝不误伤）
function _parseAnalysisJson(a) {
  if (!a?.content_json) return {}
  try {
    return typeof a.content_json === 'string' ? JSON.parse(a.content_json) : (a.content_json || {})
  } catch {
    return {}
  }
}
const currentAnalysisStructureStatus = computed(() => {
  const a = currentAnalysisTab.value?.source
  if (!a) return null
  return _parseAnalysisJson(a)?.structure?.status || null
})
async function submitReJudge() {
  const requestRouteKey = routeVideoKey()
  try {
    const targetKey = d.internalId
    // 用专用 rejudge 端点：先清空旧判定状态(含 not_recommended/pending)再重判，能救误判视频。
    const res = await rejudgeVideo(targetKey)
    if (!isCurrentRouteVideo(requestRouteKey)) return
    jobStore.startJob(res.job_id, {
      label: 'analysis',
      videoId: targetKey,
      onDone: async () => {
        if (!isCurrentRouteVideo(requestRouteKey)) return
        await d.refresh()
        if (isCurrentRouteVideo(requestRouteKey)) loadTrialClassification(targetKey, requestRouteKey)
      },
    })
  } catch (e) {
    if (isCurrentRouteVideo(requestRouteKey)) alert(`提交失败：${e.message}`)
  }
}

function runReJudge() {
  if (!window.confirm('确定要重新判定视频分类？这会清空当前判定并重跑，消耗模型调用。')) return
  submitReJudge()
}

// 11A ③ 人工翻案：admin 推翻非知识判定 → 后端走完整依赖链真实重判（新分类记录、is_current 翻转）
// 11A 后续（产品方 2026-08-14）：翻案成功不自动补跑分析（纠错与生成是两件事，admin 点一下不该静默花钱），
// 但给出「立即生成分析」入口。overrideFlipped 非空时显示成功提示条。
const overrideFlipped = ref(null) // { pathText, typeName } | null

async function runOverrideNonKnowledge() {
  const note = window.prompt('翻案理由（可选，会记入任务日志）：', '') ?? ''
  if (!window.confirm('确定推翻这条非知识判定并重判？会重新跑判定（没有全文梳理会先补生成），消耗模型调用。')) return
  const requestRouteKey = routeVideoKey()
  overrideFlipped.value = null
  try {
    const targetKey = d.internalId
    const res = await overrideNonKnowledge(targetKey, note)
    if (!isCurrentRouteVideo(requestRouteKey)) return
    jobStore.startJob(res.job_id, {
      label: 'analysis',
      videoId: targetKey,
      onDone: async (job) => {
        if (!isCurrentRouteVideo(requestRouteKey)) return
        await d.refresh()
        // 头部试点标签走独立接口（loadTrialClassification），d.refresh() 不覆盖，翻案后必须补刷
        if (!isCurrentRouteVideo(requestRouteKey)) return
        loadTrialClassification(targetKey, requestRouteKey)
        const cur = job?.result?.current_classification
        if (cur && cur.knowledge_status === 'knowledge') {
          overrideFlipped.value = { pathText: cur.path_text || '', typeName: cur.analysis_type_name || '' }
        }
      },
    })
  } catch (e) {
    if (isCurrentRouteVideo(requestRouteKey)) alert(`翻案失败：${e.message}`)
  }
}

// 换视频时清掉翻案提示条
watch(() => d.video?.id, () => { overrideFlipped.value = null })

async function runCaptureTranscript() {
  if (!window.confirm('确定要从 B 站重新抓取字幕/官方摘要？这会覆盖现有字幕和官方摘要。')) return
  const requestRouteKey = routeVideoKey()
  try {
    const payload = { bvid: d.video?.bvid, page_number: d.video?.page_number || 1 }
    await captureVideo(payload)
    if (isCurrentRouteVideo(requestRouteKey)) d.refresh()
  } catch (e) {
    if (isCurrentRouteVideo(requestRouteKey)) alert(`抓取失败：${e.message}`)
  }
}

function initials(name) {
  const n = String(name || '').trim()
  if (!n) return '?'
  const segs = n.split(/[^\u4e00-\u9fa5a-zA-Z0-9]+/).filter(Boolean)
  if (!segs.length) return n.slice(0, 1).toUpperCase()
  // 中文取前两个首字，其他取首字母
  if (/[\u4e00-\u9fa5]/.test(segs[0])) {
    return segs.slice(0, 2).map((s) => s[0]).join('')
  }
  return segs.slice(0, 2).map((s) => s[0].toUpperCase()).join('')
}

function publishedDate(video) {
  return formatDateShort(video?.published_at) || formatDateShort(video?.saved_at)
}

const quickSummarySource = computed(() => {
  const paragraph = d.paragraphSummary
  if (paragraph) return formatParagraphSummaryContract(paragraph)
  if (!d.quickSummary) return ''
  let md = d.quickSummary.content_markdown || ''
  // 合并视频：先补平各源分P 章节时间戳（兼容旧数据未平移的情况）
  if (d.mergeMap?.length) {
    md = normalizeMergedQuickSummary(md, d.mergeMap)
  }
  const raw = d.quickSummary.model_provider === 'bilibili-official'
    ? md
    : addSystemSummaryTimestamps(md, d.transcript)
  return mobile.isMobile ? normalizeParagraphSummaryTitle(raw, paragraphOrigin('', raw) === '站内整理/模拟段落摘要' ? { ...d.quickSummary, model_provider: 'project' } : d.quickSummary) : legacyParagraphDisplay(raw, d.quickSummary.model_provider)
})

function paragraphSourceLabel(source, fallback, content = '', record = null) {
  const origin = paragraphOrigin(source, content, fallback, record?.content_json)
  return source === 'project' && origin === '站内整理' ? '项目生成' : origin
}

function paragraphText(value) {
  if (typeof value === 'string') return value.trim()
  if (value && typeof value === 'object') {
    const parsed = parseSummaryJson(value.content_json)
    return String(value.content || value.content_markdown || value.summary || parsed?.summary || parsed?.raw?.model_result?.summary || value.text || '').trim()
  }
  return ''
}

function paragraphTimestamp(value) {
  if (typeof value === 'number' && Number.isFinite(value)) return formatTimestamp(value)
  const raw = String(value ?? '').trim()
  return /^\d+(?:\.\d+)?$/.test(raw) ? formatTimestamp(Number(raw)) : raw
}

function formatParagraphOutline(outline) {
  if (!Array.isArray(outline)) return ''
  return outline.map((section) => {
    const time = paragraphTimestamp(section?.timestamp)
    const title = paragraphText(section?.title) || '未命名章节'
    const lines = [`## ${time ? `${time} ` : ''}${title}`]
    for (const part of Array.isArray(section?.part_outline) ? section.part_outline : []) {
      const partTime = paragraphTimestamp(part?.timestamp)
      const content = paragraphText(part?.content) || paragraphText(part)
      if (content) lines.push(`${partTime ? `${partTime}：` : ''}${content}`)
    }
    return lines.join('\n')
  }).filter(Boolean).join('\n\n')
}

function formatParagraphSummaryContract(paragraph) {
  const originalOverview = paragraphText(paragraph?.overview)
  const outlineSummary = paragraphText(paragraph?.outline_summary)
  const outline = formatParagraphOutline(paragraph?.outline)
  const overview = mobile.isMobile
    ? originalOverview
    : desktopParagraphOverview(paragraph, originalOverview, outlineSummary)
  const lines = ['# 分段概要']
  if (overview) {
    lines.push('', `## 总体摘要（来源：${(mobile.isMobile ? paragraphSourceLabel(paragraph.overview_source, '已保存内容', originalOverview, paragraph.overview) : paragraphOrigin(paragraph.overview_source, originalOverview, undefined, paragraph.overview?.content_json))}）`, '', overview)
  }
  if (outline) {
    lines.push('', `## 时间章节（来源：${(mobile.isMobile ? paragraphSourceLabel(paragraph.outline_source, '已保存内容', outlineSummary, paragraph.outline_summary) : paragraphOrigin(paragraph.outline_source, outlineSummary, undefined, paragraph.outline_summary?.content_json))}）`, '', outline)
  } else if (outlineSummary && outlineSummary !== originalOverview) {
    lines.push('', `## 章节说明（来源：${(mobile.isMobile ? paragraphSourceLabel(paragraph.outline_source, '已保存内容', outlineSummary, paragraph.outline_summary) : paragraphOrigin(paragraph.outline_source, outlineSummary, undefined, paragraph.outline_summary?.content_json))}）`, '', mobile.isMobile ? outlineSummary : stripParagraphLead(outlineSummary))
  }
  return lines.join('\n')
}

// 手机原文另放折叠面板，便于对照。
function mobileParagraphMaterials(paragraph, legacyQuick) {
  const overview = paragraph?.overview || (!paragraph ? legacyQuick : null)
  const parsed = overview && typeof overview === 'object' ? parseSummaryJson(overview.content_json) : null
  const structured = [parsed?.summary, parsed?.raw?.model_result?.summary]
    .find(value => typeof value === 'string' && value.trim()) || ''
  const original = typeof overview === 'string' ? overview
    : String(overview?.content_markdown || overview?.content || overview?.text || overview?.summary || structured || '')
  const summary = structured || extractParagraphOverview(original)
  const overviewSource = paragraph?.overview_source || (legacyQuick?.model_provider === 'bilibili-official' ? 'bilibili' : '')
  const outlineSource = paragraph?.outline_source || ''
  const outline = formatParagraphOutline(paragraph?.outline)
  const outlineSummary = paragraphText(paragraph?.outline_summary)
  // 只有概要时，outline_summary可能与overview同指一份旧摘要，不能再复制一次。
  const independentOutlineSummary = !outline && outlineSummary && ![original.trim(), summary.trim()].includes(outlineSummary.trim()) ? outlineSummary : ''
  const sections = []
  if (summary) sections.push(`## 总体摘要（来源：${paragraphSourceLabel(overviewSource, '已保存内容', original, overview)}）\n\n${summary}`)
  if (outline) sections.push(`## 时间章节（来源：${paragraphSourceLabel(outlineSource, '已保存内容', outlineSummary, paragraph?.outline_summary)}）\n\n${outline}`)
  else if (independentOutlineSummary) sections.push(`## 章节说明（来源：${paragraphSourceLabel(outlineSource, '已保存内容', outlineSummary, paragraph?.outline_summary)}）\n\n${independentOutlineSummary}`)
  return {
    markdown: sections.join('\n\n'), original,
    originalSource: paragraphSourceLabel(overviewSource, '已保存内容', original, overview),
    hasOverview: Boolean(summary), hasOutline: Boolean(outline || independentOutlineSummary),
    hasAny: Boolean(summary || outline || independentOutlineSummary || original),
  }
}
const mobileMaterials = computed(() => mobileParagraphMaterials(d.paragraphSummary, d.quickSummary))

function tabHas(tab) {
  if (tab.key === 'materials') return d.TABS.filter(item => MATERIAL_TABS.includes(item.key)).some(item => item.has(d.tabContext))
  return tab.has ? tab.has(d.tabContext) : true
}

function onContentClick(e) {
  const link = e.target.closest(
    '.time-link, .summary-time-link, [data-action="jump-transcript"]'
  )
  if (!link) return
  const seconds = Number(link.dataset.seek)
  if (Number.isNaN(seconds)) return
  e.preventDefault()
  e.stopPropagation()
  if (['quick', 'points', 'formal'].includes(d.activeTab)) {
    openVideoAt(seconds)
    return
  }
  if (mobile.isMobile) mobile.visitTranscript(seconds, seekTranscript)
  else seekTranscript(seconds)
}

function videoAt(seconds) {
  return sourceVideoUrl(d.video, seconds, mergeMapSorted.value)
}

function openVideoAt(seconds) {
  const url = videoAt(seconds)
  if (url) window.open(url, '_blank', 'noopener,noreferrer')
}

let transcriptSeekEpoch = 0
watch(() => d.activeTab, (tab) => { if (tab !== 'transcript') transcriptSeekEpoch += 1 }, { flush: 'sync' })
async function seekTranscript(seconds) {
  const request = ++transcriptSeekEpoch
  const owner = routeVideoKey()
  const ownsSeek = () => request === transcriptSeekEpoch && isCurrentRouteVideo(owner) && d.activeTab === 'transcript'

  if (d.activeTab !== 'transcript') {
    d.activeTab = 'transcript'
    detailScroll.cancel()
    await nextTick()
  }

  const list = transcriptRef.value
  if (!list || !ownsSeek()) return

  // 超长字幕列表渲染可能跨帧，轮询直到目标行出现
  let rows = list.querySelectorAll('.transcript-row[data-start]')
  let attempts = 0
  while ((!rows || !rows.length) && attempts < 60) {
    await new Promise((resolve) => requestAnimationFrame(resolve))
    if (!ownsSeek()) return
    rows = list.querySelectorAll('.transcript-row[data-start]')
    attempts += 1
  }
  if (!rows || !rows.length || !ownsSeek()) return

  const valid = [...rows]
    .map((row) => ({ row, start: Number(row.dataset.start || NaN) }))
    .filter((item) => !Number.isNaN(item.start))
    .sort((a, b) => a.start - b.start)
  if (!valid.length) return

  // 取最后一个不晚于点击时间的字幕行；否则取第一行
  let target = valid[0].row
  for (let i = 0; i < valid.length; i += 1) {
    if (valid[i].start <= seconds) {
      target = valid[i].row
    } else {
      break
    }
  }

  target.classList.add('highlight')
  setTimeout(() => target.classList.remove('highlight'), 2000)

  // 直接滚动字幕容器，避免 page scroll 与超长列表下 scrollIntoView 失效
  const listRect = list.getBoundingClientRect()
  const rowRect = target.getBoundingClientRect()
  const rowTopInList = rowRect.top - listRect.top + list.scrollTop
  const targetScrollTop = Math.max(
    0,
    rowTopInList - listRect.height / 2 + rowRect.height / 2,
  )
  list.scrollTo({ top: targetScrollTop, behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' })
}

const formalSummaryText = computed(() => {
  const markdown = d.formalSummary?.content_markdown || ''
  return markdown.trim() ? markdown : (d.formalSummary?.content_text || '')
})
const guide = computed(() => {
  const result = readingGuide(d.formalSummary, d.transcript)
  if (!result) return null
  // 只有能映射回原片的时间才做成按钮，保留没有可靠定位的文字。
  for (const item of result.structure) if (!videoAt(item.time)) item.time = null
  for (const item of result.sections) item.times = item.times.filter(time => videoAt(time))
  return result
})
const legacySections = computed(() =>
  d.activeTab === 'points' && !d.isNonKnowledge && !overviewSummaryData(d.formalSummary).reading_guide
    ? legacyArticleSections(formalSummaryText.value)
    : [],
)

async function jumpLegacySection(section, claim) {
  const owner = routeVideoKey()
  const source = d.formalSummary
  if (d.activeTab !== 'points' || !legacySections.value.includes(section)) return
  if (mobile.isMobile) mobile.selectTab('formal')
  else selectPrimaryTab('formal')
  detailScroll.cancel()
  await nextTick()
  if (!isCurrentRouteVideo(owner) || d.activeTab !== 'formal' || d.formalSummary !== source) return
  const root = contentRef.value?.querySelector('[data-legacy-formal] .markdown-body')
  if (!root) return
  const sections = legacyArticleSections(formalSummaryText.value, root)
  const target = claim === undefined
    ? sections.find(item => item.index === section.index)
    : legacyClaimTargets(overviewSummaryData(source), sections).get(claim)
  if (!target || target.index !== section.index || target.title !== section.title || target.level !== section.level) return
  refreshDirectory()
  const heading = root.querySelectorAll(':scope > h1, :scope > h2, :scope > h3, :scope > h4, :scope > h5')[target.index]
  if (heading?.id) await directoryNavigate(heading.id, { highlight: true })
}

const timeline = computed(() => {
  const p = d.paragraphSummary
  if (!p?.outline?.length || !p.outline.every(ch => ch?.part_outline?.length && Number.isFinite(ch.timestamp))) return null
  const original = paragraphText(p.overview)
  const body = paragraphText(p.outline_summary)
  return {
    original, overview: desktopParagraphOverview(p, original, body),
    overviewSource: paragraphSourceLabel(p.overview_source, '已保存内容', original, p.overview),
    source: paragraphSourceLabel(p.outline_source, '已保存内容', body, p.outline_summary),
    sections: p.outline,
  }
})
async function jumpBoard(index) {
  const owner = detailRouteKey.value
  if (mobile.isMobile) mobile.selectTab('formal')
  else selectPrimaryTab('formal')
  detailScroll.cancel()
  await nextTick()
  if (detailRouteKey.value !== owner || d.activeTab !== 'formal') return
  const block = contentRef.value?.querySelector(`[data-board="${index}"]`)
  block?.focus({ preventScroll: true })
  block?.scrollIntoView({ block: 'center' })
  readingCue(block?.querySelector('h2'), 'locate')
}
const hasFormalSummaryText = computed(() => Boolean(formalSummaryText.value.trim()))
const hasFormalStructuredContent = computed(() => {
  const parsed = parseSummaryJson(d.formalSummary?.content_json)
  const data = parsed?.['标准总结'] || parsed
  if (!data || typeof data !== 'object' || Array.isArray(data)) return false

  const hasReadableValue = (value) => {
    if (typeof value === 'string') return Boolean(value.trim())
    if (Array.isArray(value)) return value.some(hasReadableValue)
    if (value && typeof value === 'object') {
      return Object.entries(value).some(([key, item]) => Boolean(key.trim()) && hasReadableValue(item))
    }
    return false
  }
  return ['主题', '背景', '视频结构', '逻辑来源', '核心论点', '例子细节', '视频关键论点']
    .some((key) => hasReadableValue(data[key]))
})
const nonKnowledgeNote = computed(() => {
  if (!d.isNonKnowledge) return ''
  const parsed = parseSummaryJson(d.formalSummary?.content_json)
  return parsed?.['非知识类说明'] || ''
})
// 5A：非知识类的标准总结默认只显示简短说明；原始总结是判定依据，点开仍可读（不隐藏）
const showNonKnowledgeRaw = ref(false)
const videoFeedback = ref(null)
const refusedStages = computed(() => safetyStages(d.safetyRefusals))
const activeRefusalStage = computed(() => refusedStages.value.find(stage => SAFETY_STAGE_TABS[stage] === d.activeTab))
const unavailableScopes = computed(() => blockedAnalysisScopes(d.safetyRefusals, auth.isAdmin))

const mobileDetailRoot = ref(null)
const motionMenus = ref(null)
watch(() => d.activeTab, async tab => {
  motionMenus.value?.close()
  if(tab==='motion' && mobile.isMobile){await nextTick();window.scrollTo({top:0,behavior:'instant'})}
})
const mobile = useMobileDetailNavigation({ rootRef: mobileDetailRoot, detail: d, videoKey: detailRouteKey, route, contentRef, transcriptRef, versionIndex: analysisTabIdx })
provide('mobileDetailReading', computed(() => mobile.isMobile))
// 手机切回桌面时，v-if里的旧头部要等DOM重新挂载后再按原算法测量。
async function refreshDesktopHeadAfterRender() {
  const owner = routeVideoKey()
  await nextTick()
  if (mobile.isMobile || !isCurrentRouteVideo(owner) || route.name !== 'VideoDetail' || !stickyHead.value?.isConnected) return
  updateHeadHeight()
}
watch([() => mobile.isMobile, stickyHead], refreshDesktopHeadAfterRender, { flush: 'post' })
onActivated(() => {
  window.addEventListener('resize', updateHeadHeight)
  refreshDesktopHeadAfterRender()
})
onDeactivated(() => {
  // 缓存fragment里的节点不是可见桌面头部，不让resize把实高写成0。
  window.removeEventListener('resize', updateHeadHeight)
})
watch(analysisTabs, (tabs, previous) => {
  // 点赞导致重新排序时仍留在原作者的当前结果，不用列表下标冒充记录身份。
  analysisTabIdx.value = preserveReadingIndex(tabs, previous, analysisTabIdx.value)
}, { flush: 'sync' })
</script>

<template>
  <section ref="mobileDetailRoot" class="detail" :class="{ 'mobile-detail-reading': mobile.isMobile, 'motion-active': d.activeTab === 'motion' }">
    <MobileDetailHeader :directory-entries="directoryEnabled ? directoryEntries : null" :current-heading="directoryCurrent" @navigate-heading="navigateDirectory" v-if="mobile.isMobile" :navigation="mobile" :video="d.video" :is-admin="auth.isAdmin" :active-tab="d.activeTab" @back="router.back()">
      <template #motion-tools>
        <MotionPageMenus ref="motionMenus" :display="motionDisplay" :can-export="exportHasContent" :share-message="shareMessage" @theme="motionEmbed?.toggleTheme()" @accent="motionEmbed?.cycleAccent()" @preview="openExportHtml" @download="downloadHtml" @share="shareDetail">
          <template #request><MotionRequest v-if="d.internalId" :video-id="businessVideoKey(d.video)" :has-playable="motionState==='ready'&&motionEntries.length>0" @changed="motionRefresh++" /></template>
        </MotionPageMenus>
      </template>
      <template #metadata>
        <span v-if="d.isNonKnowledge">{{ NON_KNOWLEDGE_HINT }}</span>
        <span v-else-if="d.isPending">判定未完成</span>
        <span v-if="trialClassification?.analysis_type_name">解读类型：{{ trialClassification.analysis_type_name }}</span>
        <span v-if="newClassificationDisplayPath"> · {{ newClassificationDisplayPath }}</span>
        <span v-if="newClassificationPending"> · 待细分</span>
        <div>{{ [publishedDate(d.video), formatDuration(d.video?.duration)].filter(Boolean).join(' · ') }}</div>
        <a v-if="d.video?.url" :href="d.video.url" target="_blank" rel="noreferrer">{{ d.video.bvid }} · 原视频</a>
      </template>
    </MobileDetailHeader>
    <div v-if="d.loading" class="detail-skeleton">
      <div class="skeleton-head">
        <SkeletonBox width="80px" height="18px" />
        <SkeletonBox width="70%" height="24px" />
      </div>
      <div class="skeleton-meta">
        <SkeletonBox width="120px" height="16px" />
        <SkeletonBox width="160px" height="16px" />
        <SkeletonBox width="100px" height="16px" />
      </div>
      <div class="skeleton-tabs">
        <SkeletonBox v-for="n in 8" :key="n" width="80px" height="32px" radius="6px" />
      </div>
      <div class="skeleton-body">
        <SkeletonBox width="100%" height="200px" radius="10px" />
      </div>
    </div>
    <div v-else-if="d.error" class="empty err">加载失败：{{ d.error }}</div>

    <template v-else-if="d.video">
      <!-- 待合并提示 -->
      <div v-if="d.mergeGuidance?.merge_required" class="merge-banner">
        待合并原料，去 UP主主页合并后才进分析列表。
        <button v-if="!mobile.isMobile" class="btn sm" @click="router.push(`/creator/${d.video.creator_mid || d.video.creator_id}`)">
          去合并
        </button>
      </div>

      <div v-if="!mobile.isMobile" ref="stickyHead" class="sticky-head">
        <!-- 头部：返回 + 标题 合并一行 -->
        <header class="head">
          <div class="head-top">
            <button class="back" @click="router.back()">← 返回</button>
            <h1>{{ d.video.title || d.video.bvid }}</h1>
            <!-- 17A：B8「旧版无骨架」角标已随新体系替代从产品界面撤下 -->
          </div>
          <div class="meta">
            <span class="ava sm">{{ initials(d.video.creator_name) }}</span>
            <RouterLink
              :to="`/creator/${d.video.creator_mid || d.video.creator_id}`"
              class="creator-jump"
            >
              {{ d.video.creator_name || '未知UP主' }} ›
            </RouterLink>
            <span v-if="d.isNonKnowledge" class="pill subcat non-knowledge" :title="NON_KNOWLEDGE_HINT">非知识类</span>
            <template v-else-if="hasTrialClassification">
              <template v-if="newClassificationStatus === 'knowledge'">
                <span
                  v-if="trialClassification.analysis_type_name"
                  class="pill new-class-type"
                  :title="'解读类型：' + trialClassification.analysis_type_name"
                >解读类型：{{ trialClassification.analysis_type_name }}</span>
                <span
                  v-if="newClassificationDisplayPath"
                  class="pill new-class-path"
                  :title="newClassificationDisplayPath"
                >{{ newClassificationDisplayPath }}</span>
                <span v-if="newClassificationPending" class="pill new-class-pending" title="该节点只有一级分类，尚无二级内容簇（待细分）">待细分</span>
              </template>
              <span v-else-if="newClassificationStatus === 'non_knowledge'" class="pill new-class-muted">非知识类</span>
              <span v-else class="pill new-class-muted">待判定</span>
            </template>
            <span v-if="!d.isNonKnowledge && d.isPending" class="pill warn">判定未完成</span>
            <a
              class="link"
              :href="d.video.url"
              target="_blank"
              rel="noreferrer"
            >{{ d.video.bvid }}</a>
            <span class="vd-when">
              {{ [publishedDate(d.video), formatDuration(d.video.duration)].filter(Boolean).join(' · ') }}
            </span>
          </div>
        </header>

        <!-- Tab 工具栏 -->
        <div class="tabs">
          <span v-for="tab in visibleDetailTabs" :key="tab.key" class="detail-tab-item">
          <button
            v-reading-tab="isPrimaryTab(tab)"
            :class="[
              'tab',
              isPrimaryTab(tab) ? 'on' : '',
              tabHas(tab) ? '' : 'empty-tab',
              `group-${tab.group}`,
              `kind-${tab.key}`,
            ]"
            @click="selectPrimaryTab(tab.key)"
          >
            {{ visibleTabLabel(tab) }}
          </button>
          </span>
          <HelpTooltip class="detail-help" label="页面阅读与操作说明">
            <p><strong>资料</strong>：查看视频分段概要、原始字幕与基础信息。</p>
            <p><strong>全文梳理</strong>：按逻辑归纳讲者的判断、推理、事实和案例。查看原片顺序请用分段概要。</p>
            <p><strong>专题解读</strong>：深度拆解核心逻辑、论证框架与可视化结构组件。</p>
            <p><strong>重点逻辑动画</strong>：将最关键、最难理解的机制转为分步动态图解，支持滚轮/双指放大细看。</p>
            <p>可先看资料里的要点速览，再用分段概要按时间定位片段。分段概要会注明实际来源。</p>
            <p><strong>运行分析与导出</strong>：只补缺少的项目，仅成功生成项收取 AI 处理费，失败退回预占。导出可离线阅读，站内链接打开当前页；勾选的专题会合并导出。</p>
          </HelpTooltip>
        </div>
      </div>

      <VideoFeedbackDialog v-if="d.isNonKnowledge || refusedStages.length" ref="videoFeedback" :key="businessVideoKey(d.video)" :video="d.video" />
      <div class="workspace">
        <!-- 左侧主栏：子 tab + 内容 -->
        <div class="main-col">
          <section v-if="d.isNonKnowledge" class="non-knowledge-banner">
            <h2>模型初判为非知识类</h2>
            <p>本视频暂不自动生成全文梳理与专题解读。模型判定不代表视频本身无价值。</p>
            <p>如你认为属于知识内容、希望纳入分析，可以向管理员留言反馈。</p>
            <div class="non-knowledge-actions">
              <button type="button" class="non-knowledge-feedback" @click="videoFeedback?.open()">向管理员留言</button>
              <button
                v-if="!mobile.isMobile && auth.isAdmin && d.activeTab === 'analysis'"
                class="btn"
                :disabled="isRunning('analysis')"
                @click="runOverrideNonKnowledge"
              >{{ isRunning('analysis') ? '判定中…' : '翻案重判' }}</button>
            </div>
          </section>
          <SafetyRefusalNotice v-if="activeRefusalStage" :stages="[activeRefusalStage]" @feedback="videoFeedback?.open()" />
          <div v-else-if="!d.isNonKnowledge && d.isPending && d.activeTab === 'analysis'" class="nr-banner pending-banner">
            <strong>判定未完成</strong>
            <span>{{ mobile.isMobile ? '判定尚未完成，请稍后查看分析状态。' : '暂未取到内容，可点击下方按钮重新判定' }}</span>
            <button
              v-if="!mobile.isMobile && auth.isAdmin"
              class="btn primary"
              :disabled="!canRunLLM || isRunning('analysis')"
              @click="runReJudge"
            >{{ isRunning('analysis') ? '⏳ 判定中…' : '重新判定' }}</button>
          </div>

          <!-- 11A 后续：翻案成功提示条（不自动补跑分析，给显式生成入口） -->
          <div v-if="!mobile.isMobile && overrideFlipped && !d.isNonKnowledge && d.activeTab === 'analysis'" class="nr-banner override-ok-banner">
            <strong>翻案成功：已重判为知识类{{ overrideFlipped.pathText ? `（${overrideFlipped.pathText}）` : '' }}{{ overrideFlipped.typeName ? ` · ${overrideFlipped.typeName}` : '' }}</strong>
            <span>解读不会自动补做（纠错与生成是两件事）。要现在生成站内专题解读，点下面的按钮；也可以稍后从右栏手动开始。</span>
            <div class="override-ok-actions">
              <button class="btn" @click="overrideFlipped = null">稍后</button>
            </div>
          </div>

          <!-- 子 tab 栏（拿到 .content 外部，确保 sticky 不受 panel 滚动影响） -->
          <div v-if="isMaterials" class="mobile-material-tabs material-tabs" aria-label="资料分类">
            <span class="material-tab-item"><button v-reading-tab="d.activeTab === 'points'" :class="{ on: d.activeTab === 'points' }" @click="mobile.isMobile ? mobile.selectTab('points') : selectPrimaryTab('points')">要点速览</button></span>
            <span class="material-tab-item"><button v-reading-tab="d.activeTab === 'quick'" :class="{ on: d.activeTab === 'quick' }" @click="mobile.isMobile ? mobile.selectTab('quick') : selectPrimaryTab('quick')">分段概要</button></span>
            <button v-reading-tab="d.activeTab === 'transcript'" :class="{ on: d.activeTab === 'transcript' }" @click="mobile.isMobile ? mobile.selectTab('transcript') : selectPrimaryTab('transcript')">字幕</button>
          </div>
          <button v-if="mobile.isMobile && mobile.bookmark && d.activeTab === 'transcript'" class="mobile-return-reading" @click="mobile.returnToReading()">返回刚才的阅读位置</button>
          <label v-if="d.activeTab === 'analysis' && analysisTabs.length > 1" class="analysis-source-picker">
            解读来源
            <select :value="analysisTabIdx" @change="selectReadingTab(Number($event.target.value))">
              <option v-for="(tab, idx) in analysisTabs" :key="tab.kind + ':' + tab.source?.id" :value="idx">{{ tab.label }}</option>
            </select>
          </label>

          <div ref="contentRef" class="content" @click="onContentClick">
          <!-- 分段概要 -->
          <div v-if="d.activeTab === 'points'" class="panel points-panel">
            <h3>要点速览</h3>
            <template v-if="d.isNonKnowledge">
              <p v-if="nonKnowledgeNote" class="hint">{{ nonKnowledgeNote }}</p>
            </template>
            <ReadingGuide v-else-if="guide" :guide="guide" overview @jump="jumpBoard" @seek="openVideoAt" />
            <StructuredSummary v-else-if="hasFormalStructuredContent" :content-json="d.formalSummary.content_json"
              :sections="legacySections" @locate="jumpLegacySection" />
            <p v-else-if="d.formalSummary" class="empty">已有全文梳理，但尚无可展示的要点速览。可继续阅读全文梳理。</p>
            <p v-else class="empty">尚未生成要点速览，完成全文梳理后才会有内容。</p>
          </div>

          <div v-if="d.activeTab === 'quick'" class="panel quick-panel">
            <ParagraphSummaryRequest v-if="d.internalId" :key="d.internalId" :video-id="d.internalId"
              :existing="Boolean(d.paragraphSummary?.has_outline)" :refused="Boolean(d.safetyRefusals.paragraph)"
              :non-knowledge="d.isNonKnowledge" @changed="d.refresh()" />
            <p v-if="isMergedUnit && d.video?.description" class="merge-origin-note">{{ d.video.description }}</p>
            <template v-if="timeline">
              <template v-if="timeline.overview">
                <h3>总体摘要 · {{ timeline.overviewSource }}</h3>
                <MarkdownRenderer :source="timeline.overview" />
              </template>
              <TimelineOutline :key="detailRouteKey" :sections="timeline.sections" :source="timeline.source" />
              <details v-if="timeline.original && (mobile.isMobile || !timeline.overview)" data-reading-original>
                <summary>查看原始摘要全文 · {{ timeline.overviewSource }}</summary>
                <MarkdownRenderer :source="timeline.original" />
              </details>
            </template>
            <template v-else-if="mobile.isMobile && d.paragraphSummary">
              <template v-if="mobileMaterials.hasAny">
                <p v-if="!mobileMaterials.hasOverview" class="mobile-summary-note">未提供可单独提取的总体摘要。<template v-if="mobileMaterials.original">可展开原始摘要全文查看。</template></p>
                <div v-if="mobileMaterials.markdown" class="markdown-wrap" data-mobile-materials>
                  <MarkdownRenderer :source="mobileMaterials.markdown" />
                </div>
                <details v-if="mobileMaterials.original" class="mobile-original-summary" data-reading-original>
                  <summary>查看原始摘要全文</summary>
                  <p class="mobile-summary-note">来源：{{ mobileMaterials.originalSource }}。以下保留原始内容，可能包含与上方相同的章节。</p>
                  <MarkdownRenderer :source="mobileMaterials.original" />
                </details>
              </template>
              <p v-else class="empty">暂无分段概要。</p>
            </template>
            <template v-else>
              <div v-if="quickSummarySource" class="markdown-wrap">
                <MarkdownRenderer :source="quickSummarySource" />
              </div>
              <p v-else class="empty">暂无分段概要。</p>
            </template>
          </div>

          <!-- 字幕 -->
          <div v-if="d.activeTab === 'transcript'" class="panel">
            <div class="panel-head">
              <h3>字幕</h3>
              <button
                v-if="!mobile.isMobile && !d.transcriptSegments.length && !d.transcript?.content_text"
                class="btn sm"
                :disabled="!canRunLLM"
                title="从 B 站抓取字幕/已有摘要"
                @click="runCaptureTranscript"
              >
                抓取字幕
              </button>
            </div>
            <div v-if="d.transcriptSegments.length" ref="transcriptRef" class="transcript-list">
              <template v-for="(row, idx) in transcriptRows" :key="idx">
                <div v-if="row.partStart" class="merge-part-divider"><span>{{ row.partLabel }}</span></div>
                <div
                  class="transcript-row"
                  :data-start="Math.floor(row.seg.from ?? row.seg.start ?? 0)"
                >
                  <a
                    v-if="row.href"
                    class="transcript-time"
                    :href="row.href"
                    target="_blank"
                    rel="noreferrer"
                  >
                    {{ formatTimestamp(row.seg.from ?? row.seg.start ?? 0) }}
                  </a>
                  <span v-else class="transcript-time">{{ formatTimestamp(row.seg.from ?? row.seg.start ?? 0) }}</span>
                  <span class="transcript-text">{{ row.seg.text || row.seg.content || '' }}</span>
                </div>
              </template>
            </div>
            <pre v-else-if="d.transcript?.content_text" class="text">{{ d.transcript.content_text }}</pre>
            <p v-else class="empty">暂无字幕原文。</p>
          </div>

          <!-- 通用版总结 -->
          <div v-if="d.activeTab === 'formal'" class="panel">
            <div v-if="d.isNonKnowledge && (nonKnowledgeNote || (!mobile.isMobile && d.formalSummary && auth.isAdmin))" class="non-knowledge-context">
              <p v-if="nonKnowledgeNote">{{ nonKnowledgeNote }}</p>
              <button
                v-if="!mobile.isMobile && d.formalSummary && auth.isAdmin"
                class="btn sm raw-toggle"
                @click="showNonKnowledgeRaw = !showNonKnowledgeRaw"
              >
                {{ showNonKnowledgeRaw ? '收起原始梳理' : '查看原始梳理（判定依据）' }}
              </button>
            </div>
            <!-- 产品方 2026-08-14：非知识类的标准化分析**放到后台**——它是判定的必要输入、
                 必然存在的数字资产，但不该出现在前台。只有 admin 能展开查看（多一重保险）。
                 （原 5A 是"任何人点开仍可读"，本条推翻它。） -->
            <div v-if="!mobile.isMobile && d.isNonKnowledge && d.formalSummary && showNonKnowledgeRaw && auth.isAdmin" class="markdown-wrap non-knowledge-raw">
              <MarkdownRenderer :source="formalSummaryText" />
            </div>
            <div v-else-if="!d.formalSummary && !d.isNonKnowledge && !activeRefusalStage" class="empty">暂无全文梳理。</div>
            <template v-else-if="!d.isNonKnowledge && d.formalSummary">
              <p class="hint">已有全文梳理 · 免费阅读</p>
              <ReadingGuide v-if="guide" :guide="guide" @seek="openVideoAt" />
              <div v-else-if="hasFormalSummaryText" class="markdown-wrap" data-legacy-formal>
                <MarkdownRenderer :source="formalSummaryText" />
              </div>
              <p v-else class="empty">这份历史记录尚无完整正文，已有要点可在资料中查看。</p>
            </template>
          </div>

          <section v-if="motionVisited" v-show="d.activeTab === 'motion'" class="analysis-motion-page">
            <MotionEmbed allow-section-jump @jump-section="jumpMotionSection" :mode="route.query.mode === 'plugin' ? 'plugin' : 'full'" ref="motionEmbed" @display-state="motionDisplay = $event" v-if="motionState === 'ready'" :key="motionSourceKey" :entries="motionEntries" :source-key="motionSourceKey" :active="d.activeTab === 'motion' && isDetailActive" />
            <p v-else-if="motionState === 'checking'" class="empty" role="status">正在核对动画来源…</p>
            <p v-else-if="motionState === 'stale'" class="empty" role="status">来源已更新，动画待更新。</p>
            <p v-else-if="motionState === 'content-invalid'" class="empty" role="status">动画文字与框架校验未通过，暂不可播放；专题解读仍可阅读。</p>
            <p v-else-if="['unavailable', 'error'].includes(motionState)" class="empty" role="status">暂时无法获取动画。请切换到其它顶部页签，再返回动画重新加载；专题解读仍可阅读。</p>
            <p v-else class="empty" role="status">这份官方专题暂无重点逻辑动画。</p>
          </section>

          <!-- 专题解读 -->
          <div v-if="d.activeTab === 'analysis'" class="panel">
            <p v-if="isMergedUnit && d.video?.description" class="merge-origin-note">{{ d.video.description }}</p>
            <p v-if="d.isNonKnowledge && officialAnalysisTab?.source" class="hint">以下为判定前生成的旧解读，可继续阅读。</p>
            <p v-if="!currentAnalysisTab?.source && !d.isNonKnowledge && !activeRefusalStage" class="empty">暂无专题解读。</p>
            <template v-if="currentAnalysisTab?.source">
              <p v-if="officialAnalysisTab?.source" class="hint">已有专题解读 · 免费阅读</p>
              <section class="analysis-body-page">
              <!-- 8A 第三件：structure 非 completed 的分析给出提示，让读者知道组件可能不全。
                   只读 content_json.structure.status；旧数据无字段不提示。 -->
              <div
                v-if="currentAnalysisStructureStatus && currentAnalysisStructureStatus !== 'completed'"
                class="structure-status-warn"
                :title="'内容整理状态：' + currentAnalysisStructureStatus"
              >
                ⚠️ 本篇内容整理为「{{ currentAnalysisStructureStatus }}」，组成内容可能不全，判断质量前请先核对。
              </div>
              <StructuredAnalysis :source="currentAnalysisTab?.source" />
              <div v-if="currentAnalysisTab && !mobile.isMobile" class="result-actions">
                <button class="tool" @click="shareDetail">复制站内页面链接</button>
              </div>
              <details class="raw-md">
                <summary>原始 Markdown</summary>
                <div class="markdown-wrap">
                  <MarkdownRenderer :source="currentAnalysisTab?.content || ''" />
                </div>
              </details>
              </section>
            </template>
            <!-- 内容核查提示是系统层结构，固定在分析内容之后；无项时组件自行不渲染。 -->
            <ContentReviewPanel
              v-if="!mobile.isMobile && (promptV2Shadow || auth.isAdmin)"
              :video-key="videoKey"
              :force-display="auth.isAdmin"
            />
          </div>

        </div>
        </div>

        <!-- 右侧工具栏 -->
        <aside v-if="!(mobile.isMobile && d.activeTab==='motion')" ref="toolsRef" class="toolbar" data-detail-tools>
          <ReadingDirectory v-if="directoryEnabled && !mobile.isMobile" desktop :entries="directoryEntries" :current-id="directoryCurrent" @navigate="navigateDirectory" />
          <section v-if="d.isNonKnowledge && !mobile.isMobile" class="non-knowledge-banner non-knowledge-status" aria-label="分析状态">
            <h2>分析状态</h2>
            <p>模型初判为非知识类。暂不自动生成全文梳理与专题解读。模型判定不代表视频本身无价值。</p>
            <button type="button" class="non-knowledge-feedback" @click="videoFeedback?.open()">向管理员留言</button>
          </section>
          <SafetyRefusalNotice v-if="refusedStages.length && !mobile.isMobile" :stages="refusedStages" show-stages @feedback="videoFeedback?.open()" />
          <MotionRequest v-if="d.activeTab === 'motion' && d.internalId" :video-id="businessVideoKey(d.video)" :has-playable="motionState === 'ready' && motionEntries.length > 0" @changed="motionRefresh++" />
          <OfficialAnalysisRequest v-else-if="d.internalId && !d.isNonKnowledge" :video-id="d.internalId" :has-summary="Boolean(d.formalSummary)" :has-topic="Boolean(officialAnalysisSource)" :running="analysisChainRunning" :state="analysisChain" :blocked-scopes="unavailableScopes" @submitted="refreshAnalysisChain()" @refresh="d.refresh()">
            <p v-if="analysisChainError" class="analysis-chain-error" role="alert">{{ analysisChainError }}</p>
            <details v-if="auth.isLoggedIn" class="analysis-steps-details">
              <summary>查看处理步骤</summary>
              <ol class="analysis-chain-steps">
                <li v-for="step in chainStepsForPage('typed')" :key="step.key" :class="'status-' + analysisChainStep('typed', step.key).status">
                  <span>{{ step.label }}</span><strong>{{ analysisChainStepLabel('typed', step.key) }}</strong>
                </li>
              </ol>
            </details>
          </OfficialAnalysisRequest>
          <ReadingDirectory v-if="directoryEnabled && mobile.isMobile" :entries="directoryEntries" :current-id="directoryCurrent" @navigate="navigateDirectory" />
          <div class="export-box">
            <header class="tool-heading"><h5>导出</h5></header>
            <div class="export-actions">
              <button class="tool" :disabled="!exportHasContent" title="在新标签页预览导出内容" @click="openExportHtml">预览导出内容</button>
            </div>
            <div class="export-actions">
              <button class="tool" :disabled="!exportHasContent" title="下载可离线阅读的网页文件" @click="downloadHtml">下载网页文件（HTML）</button>
              <button class="tool" title="复制当前站内页面链接" @click="shareDetail">复制站内页面链接</button>
            </div>
            <p v-if="d.activeTab === 'motion'" class="hint">动画离线导出暂未提供；可复制站内页面链接。</p>
            <p v-if="shareMessage" class="hint" role="status">{{ shareMessage }}</p>
            <div v-if="d.activeTab === 'analysis' && analysisExportEntries.length > 1" class="analysis-export-picker">
              <h6>选择专题解读（可多选）</h6>
              <label
                v-for="entry in analysisExportEntries"
                :key="entry.key"
                :class="['analysis-export-option', isAnalysisExportSelected(entry.key) ? 'active' : '']"
              >
                <input
                  type="checkbox"
                  :checked="isAnalysisExportSelected(entry.key)"
                  @change="toggleAnalysisExportTab(entry.key)"
                />
                <span class="analysis-export-option-main">{{ entry.tab.label }}</span>
                <small>{{ analysisExportOptionMeta(entry.tab) }}</small>
              </label>
            </div>
          </div>

          <section v-if="d.activeTab === 'motion' && (motionDisplay.canTheme || motionDisplay.canAccent)" class="display-box">
            <h4>动画显示</h4>
            <div class="export-actions"><button v-if="motionDisplay.canTheme" class="tool" :aria-pressed="motionDisplay.theme === 'dark'" @click="motionEmbed?.toggleTheme()">明暗</button><button v-if="motionDisplay.canAccent" class="tool" @click="motionEmbed?.cycleAccent()">配色</button></div>
          </section>
        </aside>
      </div>
    </template>

    <div v-else class="empty">视频不存在</div>

  </section>
</template>

<style scoped>
.tool-heading{display:flex;align-items:center;justify-content:space-between}.mobile-detail-reading .toolbar[data-detail-tools]{position:static;margin:12px 0}.mobile-detail-reading.motion-active .toolbar[data-detail-tools]{margin-top:12px}

.analysis-source-picker{display:flex;gap:8px;align-items:center;padding:8px 0;font-size:.8125rem}
.analysis-source-picker select{min-width:0;max-width:80%;padding:6px;border:1px solid var(--line);border-radius:6px;background:var(--surface);color:var(--t1)}
/* 动画独占导航以下的视区；离开页签即恢复正文原来的滚动布局。 */
:global(body:has(.detail.motion-active)){overflow-y:auto}
:global(body:has(.detail.motion-active) .detail-reader-wrap){padding-bottom:0}
:global(body:has(.detail.motion-active) .site-footer){display:none}
.detail.motion-active{padding-bottom:0}
.detail.motion-active .content{padding-bottom:0}
.motion-active .toolbar{max-height:calc(100dvh - var(--detail-head-height, 220px) - 60px);overflow:auto;box-sizing:border-box}

.analysis-motion-page{min-width:0}

.material-tabs{display:flex;gap:4px;padding:8px 0;border-bottom:1px solid var(--ui-line)}
.material-tabs button{flex:1;border:0;border-radius:5px;background:var(--paper-soft, #f5f6f7);color:var(--ui-secondary);padding:8px;font-size:.8125rem;cursor:pointer}
.material-tabs button.on{background:var(--paper-soft, #fff0f5);color:var(--paper-accent-hover, #dc477c);font-weight:600}
.analysis-motion-page{min-width:0}

.detail {
  overflow-anchor: none;
  padding: 0 0 60px;
}
.sticky-head {
  position: sticky;
  top: 60px;
  z-index: 30;
  background: var(--ui-card);
  padding: 10px 0 6px;
  margin-bottom: 0;
  border-bottom: 1px solid var(--ui-line);
}

.merge-banner {
  margin-bottom: 14px;
  padding: 10px 14px;
  border-radius: 8px;
  background: var(--ui-note);
  border: 1px solid var(--paper-secondary-line, #ffd8a8);
  color: var(--paper-link, #a05a00);
  font-size: 0.8125rem;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.merge-banner .btn {
  padding: 5px 12px;
  border-radius: 6px;
  border: 1px solid var(--paper-secondary-line, #ffd8a8);
  background: var(--ui-card);
  color: var(--paper-link, #a05a00);
  cursor: pointer;
  font-size: 0.75rem;
}
.head {
  margin-bottom: 6px;
}
.head-top {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  margin-bottom: 6px;
}
.head h1 {
  margin: 0;
  font-size: 1.25rem;
  line-height: 1.4;
  flex: 1;
  min-width: 0;
}
.back {
  margin: 0;
  height: 1.75rem; /* Same as the title first line: 1.25rem × 1.4. */
  display: flex;
  align-items: center;
  box-sizing: border-box;
  line-height: 20px;
  padding: 3px 12px;
  border-radius: 8px;
  border: 1px solid var(--ui-line);
  background: var(--ui-card);
  color: var(--ui-secondary);
  cursor: pointer;
  font-size: 0.8125rem;
  flex-shrink: 0;
}
.back:hover {
  background: var(--ui-soft);
}
.meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  font-size: 0.8125rem;
  color: var(--ui-secondary);
  margin-bottom: 0;
}
.ava {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  background: var(--ui-soft);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 0.6875rem;
  color: var(--ui-secondary);
  font-weight: 600;
}
.creator-jump {
  color: var(--ui-second);
  text-decoration: none;
}
.creator-jump:hover {
  text-decoration: underline;
}
.pill {
  font-size: 0.75rem;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--ui-soft);
  border: 1px solid var(--ui-line);
  color: var(--ui-secondary);
}
.pill.type {
  background: var(--ui-accent-soft);
  color: var(--ui-accent-hover);
  border-color: var(--paper-accent-line, #ffd4e2);
}
.pill.subcat {
  background: var(--paper-soft, #eef6ff);
  color: var(--paper-link, #3b7dd8);
  border-color: var(--paper-secondary-line, #cfe4ff);
}
.pill.trial-label {
  background: var(--paper-soft, #fff8e8);
  color: var(--paper-link, #9a6a12);
  border-color: var(--paper-secondary-line, #f4d69b);
}
.pill.trial {
  background: var(--ui-contrast);
  color: var(--ui-contrast-ink);
  border-color: var(--ui-contrast-line);
}
.pill.new-class-label {
  background: var(--paper-soft, #fff8e8);
  color: var(--paper-link, #9a6a12);
  border-color: var(--paper-secondary-line, #f4d69b);
  font-weight: 600;
}
.pill.new-class-type {
  background: var(--ui-contrast);
  color: var(--ui-contrast-ink);
  border-color: var(--ui-contrast-line);
  max-width: 280px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pill.new-class-path {
  background: var(--ui-contrast);
  color: var(--ui-contrast-ink);
  border-color: var(--ui-contrast-line);
  max-width: 280px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pill.new-class-muted {
  background: var(--ui-soft);
  color: var(--ui-muted);
  border-color: var(--ui-line);
}
.link {
  color: var(--ui-second);
  text-decoration: none;
}
.link:hover {
  text-decoration: underline;
}
.vd-when {
  color: var(--ui-muted);
}
.tabs {
  display: flex;
  gap: 4px;
  overflow-x: auto;
  scrollbar-width: none;
  border-bottom: 2px solid var(--ui-line);
  margin-bottom: 0;
}
.tabs>.detail-help{margin-left:auto;align-self:center;padding:0 9px}
.tabs::-webkit-scrollbar { display: none; }
.tab {
  transition: color 0.2s ease, border-color 0.2s ease, background 0.2s ease;
}
.tab {
  padding: 10px 16px;
  border: none;
  background: none;
  font-size: 0.875rem;
  color: var(--ui-secondary);
  cursor: pointer;
  border-bottom: 2px solid transparent;
  margin-bottom: -2px;
  flex: 0 0 auto;
}
.tab:hover {
  color: var(--ui-text);
}
.tab.on {
  font-weight: 600;
  border-bottom-color: currentColor;
}
.tab.empty-tab {
  color: #c0c4cc;
  cursor: not-allowed;
}
.tab.group-main.on {
  color: var(--ui-accent);
}
.tab.group-raw.on {
  color: var(--ui-second);
}
.tab.group-ai.on {
  color: var(--paper-second, #f59f00);
}
.tab.group-link.on {
  color: var(--ui-success);
}
.tab.compare-entry {
  margin-left: auto;
  color: var(--paper-link, #a05a00);
  background: var(--ui-note);
  border-radius: 6px;
  border: 1px solid var(--paper-secondary-line, #ffecce);
  margin-bottom: 0;
  align-self: center;
}
.workspace {
  display: grid;
  grid-template-columns: 1fr 220px;
  gap: 20px;
}
.main-col {
  min-width: 0;
  display: flex;
  flex-direction: column;
}
.content {
  background: var(--ui-card);
  border: 1px solid var(--ui-line);
  border-radius: 10px;
  padding: 0 20px 20px;
}
.panel {
  padding-top: 16px;
  animation: panel-in 0.22s ease;
}
.panel h3 {
  margin: 0 0 16px;
  font-size: 1.0rem;
}
@keyframes panel-in {
  from { opacity: 0; }
  to { opacity: 1; }
}
.non-knowledge-banner {
  background: var(--paper-soft, #fff9ed);
  border: 1px solid var(--paper-secondary-line, #efdcad);
  border-radius: 10px;
  padding: 14px 16px;
  color: var(--paper-link, #654815);
}
.non-knowledge-banner h2 { margin: 0 0 6px; font-size: .9375rem; }
.non-knowledge-banner p { margin: 0 0 6px; font-size: .875rem; line-height: 1.55; }
.non-knowledge-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.non-knowledge-feedback {
  min-height: 36px;
  border: 1px solid var(--paper-link, #086b91);
  border-radius: 7px;
  padding: 6px 11px;
  background: var(--paper-link, #086b91);
  color: #fff;
  font: inherit;
  font-size: .875rem;
  cursor: pointer;
}
.non-knowledge-feedback:hover { background: var(--paper-link, #075b7b); }
.non-knowledge-status .non-knowledge-feedback { margin-top: 4px; background: var(--ui-card); color: var(--paper-link, #086b91); }
.non-knowledge-status .non-knowledge-feedback:hover { background: var(--paper-secondary-soft, #eef8fc); }
@media (max-width:767px) {
  .non-knowledge-feedback { min-height: 40px; }
}
.non-knowledge-context { margin-bottom: 12px; }
/* 5A：非知识类原始标准总结（判定依据）——点开可读，置灰但完整呈现，不隐藏 */
.non-knowledge-raw {
  opacity: 0.72;
  filter: saturate(0.55);
}
.non-knowledge-raw :deep(.markdown-body) {
  background: var(--ui-soft);
  border: 1px dashed var(--ui-line);
  border-radius: 8px;
  padding: 14px 16px;
}
.raw-toggle {
  margin-top: 10px;
}
.markdown-wrap {
  min-width: 0;
}
.quick-panel .markdown-wrap :deep(.markdown-body) {
  line-height: 1.55;
}
.quick-panel .markdown-wrap :deep(.markdown-body p) {
  margin-bottom: 8px;
}
.quick-panel .markdown-wrap :deep(.markdown-body h1),
.quick-panel .markdown-wrap :deep(.markdown-body h2),
.quick-panel .markdown-wrap :deep(.markdown-body h3) {
  margin: 14px 0 8px;
}
.quick-panel .markdown-wrap :deep(.markdown-body ul),
.quick-panel .markdown-wrap :deep(.markdown-body ol) {
  margin-bottom: 8px;
}
.quick-panel .markdown-wrap :deep(.markdown-body li) {
  margin-bottom: 3px;
}
.text {
  white-space: pre-wrap;
  word-break: break-word;
  font-family: inherit;
  line-height: 1.7;
  color: var(--ui-text);
  margin: 0;
}

/* 7A ③：合并单元说明——特殊加粗字号，让人一眼看到这是合并单元 */
.merge-origin-note {
  margin: 0 0 8px;
  padding: 8px 12px;
  border-radius: 6px;
  background: linear-gradient(90deg, rgba(0, 174, 236, 0.12), rgba(0, 174, 236, 0.04));
  border-left: 4px solid var(--ui-second);
  color: var(--paper-link, #005e83);
  font-size: 0.9rem;
  font-weight: 800;
  line-height: 1.5;
}
/* 8A：structure 非 completed 提示 + 模型回退标记 */
.structure-status-warn {
  margin: 0 0 10px;
  padding: 8px 12px;
  border-radius: 6px;
  background: var(--paper-soft, #fff7e6);
  border: 1px solid var(--paper-secondary-line, #ffd591);
  color: var(--paper-link, #ad6800);
  font-size: 0.8125rem;
  font-weight: 600;
  line-height: 1.5;
}
.fallback-tag {
  display: inline-block;
  margin-left: 8px;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--paper-accent-hover, #ff4d4f);
  color: #fff;
  font-size: 0.75rem;
  font-weight: 700;
}

.transcript-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
  max-height: 60vh;
  overflow: auto;
  padding-right: 6px;
}
/* 7A ②：合并单元字幕里两个分P 交界处的分割线 */
.merge-part-divider {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 6px 0 2px;
  padding: 3px 6px;
  border-top: 2px dashed var(--ui-second);
  border-bottom: 1px dashed var(--paper-secondary-line, #b9dff5);
  background: rgba(0, 174, 236, 0.06);
  color: var(--paper-link, #0087b5);
  font-size: 0.75rem;
  font-weight: 700;
}
.transcript-row {
  display: flex;
  gap: 10px;
  font-size: 0.8125rem;
  line-height: 1.45;
  padding: 2px 4px;
}
.transcript-time {
  flex-shrink: 0;
  color: var(--ui-second);
  font-variant-numeric: tabular-nums;
  cursor: pointer;
}
.transcript-text {
  color: var(--ui-text);
}

.point-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.point-card {
  border: 1px solid var(--ui-line);
  border-radius: 10px;
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.point-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.point-type {
  font-size: 0.6875rem;
  padding: 2px 6px;
  border-radius: 4px;
  background: var(--ui-secondary-soft);
  color: var(--ui-second);
}
.link {
  font-size: 0.75rem;
  color: var(--ui-second);
  text-decoration: none;
}
.point-title {
  font-size: 0.9375rem;
  line-height: 1.4;
}
.point-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 0.75rem;
  color: var(--ui-secondary);
}
.point-body {
  margin: 0;
  color: var(--ui-text);
  font-size: 0.8125rem;
  line-height: 1.6;
}
.point-quote {
  margin: 0;
  padding: 10px 14px;
  border-left: 3px solid var(--ui-accent);
  background: var(--paper-soft, #fff5f7);
  border-radius: 0 8px 8px 0;
  font-size: 0.8125rem;
  color: var(--ui-secondary);
}
.ring-list {
  background: var(--ui-soft);
  border-radius: 8px;
  padding: 10px 12px;
}
.ring-head {
  font-size: 0.75rem;
  color: var(--ui-muted);
  margin-bottom: 6px;
}
.ring-item {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 0.75rem;
  padding: 6px 0;
  border-bottom: 1px dashed var(--ui-line);
}
.ring-item:last-child {
  border-bottom: none;
}
.ring-num {
  flex-shrink: 0;
  color: var(--ui-muted);
}
.ring-claim {
  flex: 1;
  color: var(--ui-text);
}
.ring-nature {
  flex-shrink: 0;
  padding: 2px 5px;
  border-radius: 4px;
  background: var(--ui-card);
  color: var(--ui-secondary);
}
.ring-item.speculative .ring-nature {
  background: var(--ui-note);
  color: var(--paper-link, #a05a00);
}
.point-source {
  font-size: 0.75rem;
  color: var(--ui-muted);
  display: flex;
  gap: 8px;
}

.related-columns {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
  overflow: hidden;
}
.related-col {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  max-height: calc(100vh - 230px);
  overflow: auto;
  padding-right: 4px;
}
.related-col h4 {
  margin: 0;
  font-size: 0.8125rem;
  color: var(--ui-secondary);
  font-weight: 600;
  flex-shrink: 0;
}
.related-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 12px;
  border: 1px solid var(--ui-line);
  border-radius: 8px;
  text-decoration: none;
  color: inherit;
}
.related-card:hover {
  background: var(--ui-soft);
}
.related-card span {
  font-size: 0.75rem;
  color: var(--ui-muted);
}
.related-concept {
  color: var(--ui-second);
}


.toolbar {
  position: sticky;
  top: 76px;
  height: fit-content;
  background: var(--ui-card);
  border: 1px solid var(--ui-line);
  border-radius: 10px;
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.toolbar h4 {
  margin: 0 0 6px;
  font-size: 0.875rem;
}
.analysis-chain-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.analysis-chain-box h4,
.analysis-chain-box .hint {
  margin: 0;
}
.analysis-chain-status,
.analysis-chain-error {
  margin: 0;
  font-size: 0.75rem;
  color: var(--ui-secondary);
  line-height: 1.45;
}
.analysis-chain-error {
  color: var(--paper-error, #f85f4e);
}
.analysis-chain-steps {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.analysis-chain-steps li {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 3px 8px;
  align-items: baseline;
  padding: 6px 8px;
  border-radius: 6px;
  background: var(--ui-soft);
  color: var(--ui-secondary);
  font-size: 0.75rem;
}
.analysis-chain-steps strong {
  font-size: 0.6875rem;
  font-weight: 600;
  white-space: nowrap;
}
.analysis-chain-steps .status-completed {
  background: var(--paper-soft, #f0f9f4);
  color: var(--paper-success, #24885c);
}
.analysis-chain-steps .status-running,
.analysis-chain-steps .status-queued {
  background: var(--paper-soft, #fff8ed);
  color: var(--paper-link, #a96a16);
}
.analysis-chain-steps .status-partial,
.analysis-chain-steps .status-failed {
  background: var(--paper-soft, #fff3f5);
  color: var(--paper-accent-hover, #c64d70);
}
.analysis-chain-steps .status-not_applicable {
  background: var(--paper-soft, #f3f4f5);
  color: var(--ui-muted);
}
.analysis-chain-steps .status-unknown {
  background: var(--paper-soft, #f3f4f5);
  color: var(--ui-muted);
}
.analysis-chain-step-detail {
  grid-column: 1 / -1;
  overflow-wrap: anywhere;
  margin: 0;
  font-size: 0.6875rem;
  line-height: 1.4;
  color: inherit;
}
.tool {
  padding: 8px 10px;
  border-radius: 6px;
  border: 1px solid var(--ui-line);
  background: var(--ui-card);
  font-size: 0.75rem;
  color: var(--ui-text);
  cursor: pointer;
}
.tool:hover:not(:disabled) {
  background: var(--ui-soft);
  border-color: var(--ui-accent);
  color: var(--ui-accent-hover);
}
.tool:disabled {
  color: var(--ui-muted);
  background: var(--ui-line);
  border-color: var(--paper-line, #d2d4d7);
  cursor: not-allowed;
}
.tool.official-complete:disabled {
  color: var(--paper-accent-hover, #b46a82);
  background: var(--paper-soft, #fff1f5);
  border-color: var(--paper-accent-line, #f6c4d3);
  font-weight: 700;
}
.hint {
  font-size: 0.6875rem;
  color: var(--ui-muted);
  margin: 4px 0 0;
}
.empty {
  padding: 40px 0;
  text-align: center;
  color: var(--ui-muted);
}
.err {
  color: var(--paper-error, #f85f4e);
}
@media (max-width: 760px) {
  .workspace {
    grid-template-columns: 1fr;
  }
  .toolbar {
    position: static;
  }
  .meta {
    gap: 6px;
  }
}
.subtab-bar {
  position: sticky;
  top: calc(60px + var(--vd-head-height, 120px));
  z-index: 35;
  background: var(--ui-soft);
  border-bottom: 2px solid var(--ui-line);
  margin: 0 0 0;
  padding: 0 20px;
}
.nr-banner {
  display: flex;
  flex-direction: column;
  gap: 4px;
  background: var(--paper-soft, #fff5f5);
  border: 1px solid var(--paper-accent-line, #efb4b4);
  border-radius: 8px;
  padding: 12px 16px;
  margin-bottom: 12px;
  color: var(--paper-accent-hover, #a94442);
}
.nr-banner strong {
  font-weight: 600;
  font-size: 0.875rem;
}
.nr-banner span {
  font-size: 0.8125rem;
}
.nr-banner.pending-banner {
  background: var(--paper-soft, #fffbe6);
  border-color: var(--paper-secondary-line, #fadb9c);
  color: var(--paper-link, #946f00);
}
.nr-banner.pending-banner .btn {
  margin-top: 8px;
  align-self: flex-start;
}
/* 11A 后续：翻案成功提示条（绿色，与警示色区分） */
.nr-banner.override-ok-banner {
  background: var(--paper-soft, #f0fbea);
  border-color: var(--paper-line-strong, #b7eb8f);
  color: var(--paper-success, #2c6e1f);
}
.override-ok-actions {
  display: flex;
  gap: 8px;
  margin-top: 8px;
}
.transcript-row.highlight {
  background: var(--paper-secondary-soft, #fff3cd);
  border-radius: 6px;
  transition: background 0.3s ease;
}
.subtabs,
.analysis-ver-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  padding: 0;
  background: var(--ui-card);
}
.compare-entry {
  align-self: center;
  margin-left: auto;
  font-size: 0.75rem;
  color: var(--ui-second);
  text-decoration: none;
  padding: 4px 10px;
  border-radius: 8px;
  white-space: nowrap;
}
.compare-entry:hover {
  background: var(--ui-secondary-soft);
}
.subtab,
.analysis-ver-tab {
  padding: 9px 14px;
  border: none;
  background: none;
  font-size: 0.875rem;
  color: var(--ui-secondary);
  cursor: pointer;
  border-bottom: 2px solid transparent;
  margin-bottom: -2px;
  transition: color 0.2s ease, border-color 0.2s ease;
}
.subtab:hover,
.analysis-ver-tab:hover {
  color: var(--ui-text);
}
.subtab.on,
.analysis-ver-tab.on {
  color: var(--ui-accent-hover);
  font-weight: 600;
  border-bottom-color: currentColor;
}
.analysis-ver-tab.official { color: var(--ui-accent-hover); }
.analysis-ver-tab.custom.on,
.analysis-ver-tab.community.on {
  color: var(--ui-second);
}
.analysis-ver-tab.private.on {
  color: var(--paper-second, #f59f00);
}
.ana-lock {
  color: var(--ui-accent);
  font-size: 0.6875rem;
  margin-right: 4px;
}
.structured-wrap {
  min-width: 0;
}
.raw-md {
  margin-top: 16px;
  border: 1px dashed var(--ui-line);
  border-radius: 8px;
  padding: 10px 12px;
  font-size: 0.75rem;
  color: var(--ui-muted);
}
.raw-md summary {
  cursor: pointer;
}

.job-msg {
  color: var(--ui-second);
}

.tool.primary {
  background: var(--ui-accent);
  color: #fff;
  border-color: var(--ui-accent);
}
.export-box {
  margin-top: 10px;
  padding-top: 12px;
  border-top: 1px solid var(--ui-line);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.export-box h5,
.export-box h6 {
  margin: 0;
  font-size: 0.75rem;
  color: var(--ui-muted);
}
.export-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.export-actions .tool {
  flex: 1 1 auto;
  min-width: 48px;
}
.analysis-export-picker {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.analysis-export-option {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  column-gap: 6px;
  align-items: center;
  font-size: 0.75rem;
  color: var(--ui-text);
  cursor: pointer;
}
.analysis-export-option input {
  grid-row: span 2;
}
.analysis-export-option-main {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.analysis-export-option small {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--ui-muted);
  font-size: 0.6875rem;
}
.analysis-export-option.active .analysis-export-option-main {
  color: var(--ui-accent-hover);
}
.analysis-export-empty {
  margin: 0;
  color: var(--ui-muted);
  font-size: 0.75rem;
}
.kp-header,
.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}
.kp-header h3,
.panel-head h3 {
  margin: 0;
}
.kp-actions {
  display: flex;
  gap: 8px;
}
.kp-subtabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 12px;
}
.kp-subtab {
  padding: 5px 10px;
  border: 1px solid var(--ui-line);
  border-radius: 6px;
  background: var(--ui-card);
  font-size: 0.75rem;
  color: var(--ui-secondary);
  cursor: pointer;
}
.kp-subtab.on {
  border-color: var(--ui-accent);
  color: var(--ui-accent-hover);
  background: var(--paper-accent-soft, #fff5f8);
}
.kp-badge {
  margin-left: 3px;
  color: var(--ui-accent);
  font-size: 0.625rem;
}
.point-concepts {
  margin: 4px 0 8px;
}
.point-concepts .pill.concept {
  cursor: pointer;
}
.point-concepts .pill.concept:hover {
  border-color: var(--ui-accent);
  color: var(--ui-accent-hover);
}
.point-title.editable {
  display: block;
  padding: 4px 6px;
  border: 1px dashed transparent;
  border-radius: 4px;
  cursor: text;
}
.point-title.editable:hover {
  border-color: var(--ui-line);
}
.point-title.editable:focus {
  outline: none;
  border-color: var(--ui-accent);
  background: var(--paper-accent-soft, #fff5f8);
}
.kp-del {
  margin-left: auto;
  font-size: 0.6875rem;
  color: var(--ui-muted);
  background: none;
  border: none;
  cursor: pointer;
}
.kp-del:hover {
  color: var(--paper-error, #f85f4e);
}
.legacy-kp-box {
  margin-top: 16px;
  padding: 10px 12px;
  border: 1px dashed var(--ui-line);
  border-radius: 8px;
  font-size: 0.8125rem;
  color: var(--ui-muted);
}
.legacy-kp-box summary {
  cursor: pointer;
}
.point-card.legacy {
  opacity: 0.85;
  background: var(--paper-soft, #f8f9fa);
}
.claim-line {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 6px 0;
}
.claim-input {
  flex: 1;
  min-width: 0;
  padding: 6px 10px;
  border: 1px solid var(--ui-accent);
  border-radius: 6px;
  font-size: 0.875rem;
}
.btn.mini {
  padding: 4px 8px;
  border-radius: 5px;
  border: 1px solid var(--ui-line);
  background: var(--ui-card);
  font-size: 0.6875rem;
  cursor: pointer;
}
.btn.mini:hover {
  border-color: var(--ui-accent);
  color: var(--ui-accent-hover);
}
.result-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin: 12px 0;
  padding: 10px 12px;
  border: 1px dashed var(--ui-line);
  border-radius: 8px;
}
.result-actions .tool.on {
  border-color: var(--ui-accent);
  color: var(--ui-accent-hover);
  background: var(--paper-accent-soft, #fff5f8);
}
.result-actions .tool.admin {
  border-color: var(--paper-secondary-line, #ffd8a8);
  color: var(--paper-link, #a05a00);
}
.result-actions .tool.admin:hover:not(:disabled) {
  background: var(--ui-note);
}

.detail-skeleton {
  max-width: 1100px;
  margin: 0 auto;
  padding: 20px 16px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.skeleton-head {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.skeleton-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
}
.skeleton-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 4px;
}
.skeleton-body {
  margin-top: 6px;
}
@media (max-width: 768px) {
  .detail-skeleton {
    padding: 14px 12px;
  }
  .skeleton-tabs > * {
    width: 64px !important;
  }
}
.concept-linkable { cursor: pointer; }

/* 手机导航只改变详情容器，正文组件由阅读组件自己的规则负责。 */
@media (max-width:767px) {
  .detail.mobile-detail-reading{padding:0;min-width:0}
  .detail.motion-active .content{padding-bottom:0}
  .mobile-detail-reading .workspace{display:block;padding:0 10px;min-width:0}
  .mobile-detail-reading .main-col{min-width:0}
  .mobile-detail-reading .content{padding:0 0 12px;border:0;border-radius:0;min-width:0;overflow-wrap:anywhere}
  .mobile-detail-reading .panel{padding-top:10px}
  .mobile-original-summary{margin-top:12px;border-top:1px solid var(--paper-line, #e4e9ef);padding-top:9px}
  .mobile-original-summary>summary{font-size:.8125rem;color:var(--paper-secondary, #4b6076);cursor:pointer;line-height:1.7}
  .mobile-summary-note{font-size:.75rem;color:var(--paper-secondary, #536174);line-height:1.7;margin:8px 0}
  .mobile-detail-reading .analysis-ver-tabs{min-width:0;flex:1}
  .mobile-detail-reading .analysis-ver-tab{font-size:.75rem;padding:7px 9px;max-width:100%;overflow-wrap:anywhere;text-align:left}
  .mobile-detail-reading .subtab-bar{position:sticky;top:75px;z-index:30;padding:0;gap:4px;overflow-x:auto;flex-wrap:nowrap;min-height:35px;align-items:center}
  .mobile-detail-reading .subtab-bar>button,.mobile-detail-reading .subtab-bar>a{flex-shrink:0;max-width:85vw;overflow-wrap:anywhere;white-space:normal;font-size:.75rem;padding:7px 9px}
  .mobile-detail-reading .toolbar{scroll-margin-top:82px;position:static;width:auto;margin:12px 0;min-width:0}
  .mobile-material-tabs{display:flex;border-bottom:1px solid var(--paper-line, #e8ebef);background:var(--ui-card);position:sticky;top:75px;z-index:30;min-height:35px}
  .mobile-material-tabs button,.mobile-return-reading,.mobile-close-tools{font:inherit;font-size:.75rem;line-height:1.5;padding:7px 10px;border:0;background:var(--paper-soft, #f4f7fa);color:var(--paper-secondary, #4b6076);cursor:pointer}
  .mobile-material-tabs button.on{color:var(--paper-accent-hover, #d83e74);background:var(--paper-accent-soft, #fff1f6)}
  .mobile-return-reading{display:block;position:sticky;top:110px;z-index:29;width:100%;text-align:left;border-bottom:1px solid var(--paper-line, #dce5ef)}
  .mobile-detail-reading .transcript-list{max-height:65dvh;overscroll-behavior:contain;padding:0 4px}
  .mobile-detail-reading .transcript-row{font-size:.84375rem;line-height:1.65}
  .mobile-detail-reading .point-card{padding:10px;font-size:.84375rem;line-height:1.65}
  .mobile-detail-reading .point-meta{font-size:.75rem;color:var(--paper-secondary, #526174);gap:4px 10px}
  .mobile-detail-reading .ring-item{display:flex;flex-wrap:wrap;gap:4px 8px;padding:8px 0}
  .mobile-detail-reading .ring-claim{flex:1;min-width:160px}
  .mobile-ring-field{display:block;flex-basis:100%;color:var(--paper-text, #34445a);font-size:.84375rem;overflow-wrap:anywhere}
  .mobile-ring-field b{font-size:.75rem;color:var(--paper-secondary, #526174);margin-right:8px}
  .mobile-detail-reading .ring-nature{font-size:.75rem;color:var(--paper-secondary, #526174)}
  .mobile-detail-reading :is(h1,h2,h3,h4,h5){scroll-margin-top:var(--mobile-reader-offset,126px)}
  .mobile-detail-reading .content{scroll-margin-top:var(--mobile-reader-offset,152px)}
  .mobile-detail-reading .related-columns{grid-template-columns:1fr;gap:10px}
}


/* 四类内容共用已确认的色值，维持原按钮尺寸。 */
.tab.kind-materials{--reading-ink:var(--status-quick-ink, #64748b);--reading-bg:var(--status-quick-bg, #f1f5f9);--reading-icon:url('../assets/reading/file.svg')}
.tab.kind-formal{--reading-ink:var(--status-transcript-ink, #009bd3);--reading-bg:var(--status-transcript-bg, #eefaff);--reading-icon:url('../assets/reading/full.svg')}
.tab.kind-analysis{--reading-ink:var(--status-analysis-ink, #ef5b8d);--reading-bg:var(--status-analysis-bg, #fff1f6);--reading-icon:url('../assets/reading/layers.svg')}
.tab.kind-motion{--reading-ink:var(--status-motion-ink, #b45309);--reading-bg:var(--status-motion-bg, #fff7ed);--reading-icon:url('../assets/reading/play.svg')}
.tab.kind-materials,.tab.kind-formal,.tab.kind-analysis,.tab.kind-motion{color:var(--reading-ink);position:relative}
.tab.on{color:var(--reading-ink);background:var(--reading-bg);border-bottom-color:currentColor}
.tab::before{content:"";position:absolute;inset:0 auto 0 2px;width:12px;background:currentColor;mask:var(--reading-icon) center/contain no-repeat;pointer-events:none}
.main-col:has(>.material-tabs)>.content{position:relative;background-color:var(--paper-card, #fffdf8);background-image:linear-gradient(var(--ui-card-veil),var(--ui-card-veil)),url('../assets/reading/paper-grain.svg');border-color:var(--paper-line, #ebe6da)}
.main-col:has(>.material-tabs)>.content::after{content:"";position:absolute;inset:auto 0 0;height:9px;background:var(--paper-soft, #ebe6da);mask:url('../assets/reading/torn-edge.svg') left top/120px 9px repeat-x;pointer-events:none}
.toolbar[data-detail-tools]{background:transparent;border:0;padding:0;gap:12px}
.toolbar[data-detail-tools]>.export-box,.toolbar[data-detail-tools]>.display-box{background:var(--ui-card);border:1px solid var(--paper-line, #e3e7ed);border-radius:10px;padding:12px;margin:0}
@media(max-width:767px){:global(body:has(.detail.motion-active)){overflow:auto}.motion-active .toolbar{max-height:none;overflow:visible}.mobile-detail-reading .toolbar[data-detail-tools]{position:static;display:flex;margin:12px 0;gap:10px}.mobile-detail-reading .workspace{padding-bottom:12px}.mobile-detail-reading.motion-active .workspace{padding-bottom:0}}

/* desktop-reading-prose: 只命中纯 Markdown 根/段落；不向 analysis-body 或视觉组件继承字体。 */
@media(min-width:768px){
  .detail-tab-item,.material-tab-item{display:inline-flex;align-items:center;gap:0}
  .detail-tab-item{padding-right:8px}.material-tab-item{padding-right:8px;flex:1}.material-tab-item>button{flex:1}
  .content :deep(:is(.markdown-wrap > .markdown-body, .analysis-body > .markdown-body)),
  .content :deep(:is(.analysis-body, .sa-section-body, .ts-unit-body) > :is(p, ul, ol)),
  .content :deep(.overview-copy),.content .transcript-row,.content pre.text{
    font-family:"PingFang SC","Microsoft YaHei",system-ui,sans-serif;font-size:15px;line-height:1.85
  }
  .content :deep(:is(.markdown-wrap > .markdown-body, .analysis-body > .markdown-body) :is(p, li)){
    font-size:15px;line-height:1.85
  }
  .content :deep(:is(.markdown-wrap > .markdown-body, .analysis-body > .markdown-body) h1),.content :deep(.analysis-body > h1){font-size:20px;line-height:1.5}
  .content :deep(:is(.markdown-wrap > .markdown-body, .analysis-body > .markdown-body) h2),.content :deep(.analysis-body > h2){font-size:17px;line-height:1.6}
  .content :deep(:is(.markdown-wrap > .markdown-body, .analysis-body > .markdown-body) h3),.content :deep(.analysis-body > h3){font-size:15.5px;line-height:1.6}
  .content :deep(:is(.markdown-wrap > .markdown-body, .analysis-body > .markdown-body) :is(h4,h5,h6)),.content :deep(.analysis-body > :is(h4,h5,h6)){font-size:14.5px;line-height:1.65}
}
@media(max-width:767px){.detail-tab-item,.material-tab-item{display:contents}}
</style>

<style scoped>
@media(min-width:768px){
  .toolbar[data-detail-tools]{position:sticky;align-self:start;top:calc(60px + var(--vd-head-height,120px) + 12px);max-height:calc(100dvh - 60px - var(--vd-head-height,120px) - 24px);overflow-y:auto;overscroll-behavior:contain;box-sizing:border-box;scrollbar-gutter:stable}
  .toolbar[data-detail-tools]>*{flex-shrink:0}
}
.content :deep(h1),.content :deep(h2),.content :deep(h3),.content :deep(h4),.content :deep(h5),.content :deep(h6){scroll-margin-top:calc(60px + var(--vd-head-height,120px) + 16px)}
@media(min-width:768px){
.material-tabs{position:sticky;top:calc(60px + var(--vd-head-height,120px));z-index:29;background:var(--ui-card)}
}

</style>
