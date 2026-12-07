import { reactive, ref, computed, watch } from 'vue'
import { isNonKnowledge as classificationIsNonKnowledge } from '@/utils/videoClassification.js'
import { getVideo, getVideoByBvid } from '@/api/videos.js'
import { parseVideoKey } from '@/utils/videoLinks.js'
import { currentOfficialAnalysis } from '@/utils/topicReadingTabs.js'

function looksLikeBvid(key) {
  // 认普通 BV，也认合并/多P 单元的复合 bvid（BV..::merge_id，如 BV1Qu4y1U7Hk::m17815006491）
  return /^BV[0-9A-Za-z]{10}(::.+)?$/i.test(String(key))
}

export const TABS = [
  // 新合同允许只保留总体摘要；不能因为旧 quick 字段缺失就把可读内容的入口藏掉。
  { key: 'points', label: '要点速览', group: 'raw', has: (ctx) => Boolean(ctx.formalSummary?.content_json) },
  { key: 'quick', label: '分段概要', group: 'raw', has: (ctx) => Boolean(ctx.paragraphSummary?.overview || ctx.paragraphSummary?.outline_summary || ctx.quickSummary) },
  { key: 'transcript', label: '字幕', group: 'raw', has: (ctx) => Boolean(ctx.transcript?.content_text) },
  // 分析链本身会补齐缺失前置；不能因尚无结果而把入口藏掉。
  { key: 'formal', label: '全文梳理', group: 'ai', has: () => true },
  { key: 'analysis', label: '专题解读', group: 'ai', has: () => true },
  { key: 'motion', label: '重点逻辑动画', group: 'ai', has: () => true },
]

export function useVideoDetail(videoKey, videoPart = ref(undefined)) {
  const loading = ref(false)
  const error = ref('')
  const activeTab = ref('points')

  const video = ref(null)
  const mergeGuidance = ref(null)
  const mergeMap = ref([])
  const quickSummary = ref(null)
  // 段落总结的新合同：保留 B 站总体摘要，同时独立给出可跳转的章节补充。
  const paragraphSummary = ref(null)
  const formalSummary = ref(null)
  const safetyRefusals = ref({})
  const analyses = ref([])
  const transcript = ref(null)
  const artifacts = ref([])
  // 5A：当前新分类投影（与库列表同形状；无记录=unclassified）——非知识类级联的权威判据来源
  const classification = ref(null)

  // 每次路由进入新视频、或当前视频主动刷新时递增。所有异步读都带着当时的
  // token 和路由 key 回来；两者任一不一致就静默丢弃，绝不能把旧视频结果写进新页。
  let requestEpoch = 0
  function routeKey() {
    return JSON.stringify([String(videoKey.value || ''), videoPart.value ?? null])
  }
  function currentRequest() {
    return { epoch: requestEpoch, key: routeKey(), videoKey: String(videoKey.value || ''), part: videoPart.value }
  }
  function ownsRequest(request) {
    return request?.epoch === requestEpoch && request?.key === routeKey()
  }
  function clearVideoState() {
    error.value = ''
    video.value = null
    mergeGuidance.value = null
    mergeMap.value = []
    quickSummary.value = null
    paragraphSummary.value = null
    formalSummary.value = null
    safetyRefusals.value = {}
    analyses.value = []
    transcript.value = null
    artifacts.value = []
    classification.value = null
  }
  function beginRouteLoad() {
    requestEpoch += 1
    clearVideoState()
    return currentRequest()
  }

  const currentAnalysis = computed(() => currentOfficialAnalysis(analyses.value))
  const videoType = computed(() => video.value?.video_type || currentAnalysis.value?.video_type || '通用类型')
  const subCategoryStatus = computed(() => video.value?.sub_category_status || null)
  const isNonKnowledge = computed(() => classificationIsNonKnowledge({
    ...video.value, classification: classification.value,
  }))
  const isNotRecommended = isNonKnowledge
  const isPending = computed(() => classification.value && !classification.value.synthesized
    ? classification.value.completion_status === 'pending'
    : subCategoryStatus.value === 'pending')
  const internalId = computed(() => video.value?.id || null)
  const transcriptSegments = computed(() => {
    const raw = transcript.value?.segments_json
    if (!raw) return []
    try {
      const parsed = typeof raw === 'string' ? JSON.parse(raw) : raw
      return Array.isArray(parsed) ? parsed : []
    } catch (e) {
      console.warn('parse transcript segments failed', e)
      return []
    }
  })

  const tabContext = computed(() => ({
    quickSummary: quickSummary.value,
    paragraphSummary: paragraphSummary.value,
    transcript: transcript.value,
    formalSummary: formalSummary.value,
    currentAnalysis: currentAnalysis.value,
    video: video.value,
  }))

  async function resolveDetail(key, part) {
    const parsed = parseVideoKey(key)
    if (parsed?.page) {
      if (part !== undefined && Number(part) !== parsed.page) throw new Error('视频与分P不一致')
      return getVideo(key)
    }
    if (looksLikeBvid(key)) {
      return getVideoByBvid(key, part)
    }
    const id = Number(key)
    if (!id || Number.isNaN(id)) {
      throw new Error('无效的视频编号')
    }
    return getVideo(id)
  }

  async function loadDetail(request = currentRequest()) {
    if (!ownsRequest(request)) return
    loading.value = true
    error.value = ''
    try {
      const data = await resolveDetail(request.videoKey, request.part)
      if (!ownsRequest(request)) return
      video.value = data.video || null
      mergeGuidance.value = data.merge_guidance || null
      mergeMap.value = data.merge_map || []
      quickSummary.value = data.quick_summary || null
      paragraphSummary.value = data.paragraph_summary || null
      formalSummary.value = data.formal_summary || null
      safetyRefusals.value = data.safety_refusals || {}
      analyses.value = data.analyses || (data.analysis ? [data.analysis] : [])
      transcript.value = data.transcript || null
      artifacts.value = data.artifacts || []
      classification.value = data.classification || data.video?.classification || null

    } catch (e) {
      if (ownsRequest(request)) error.value = e.message
    } finally {
      if (ownsRequest(request)) loading.value = false
    }
  }

  watch(
    () => routeKey(),
    () => {
      const request = beginRouteLoad()
      loadDetail(request)
    },
    { immediate: true, flush: 'sync' },
  )

  return reactive({
    TABS,
    loading,
    error,
    activeTab,
    video,
    internalId,
    mergeGuidance,
    mergeMap,
    quickSummary,
    paragraphSummary,
    formalSummary,
    safetyRefusals,
    analyses,
    classification,
    currentAnalysis,
    transcript,
    artifacts,
    videoType,
    subCategoryStatus,
    isNotRecommended,
    isPending,
    isNonKnowledge,
    transcriptSegments,
    tabContext,
    refresh: () => {
      requestEpoch += 1
      return loadDetail(currentRequest())
    },

  })
}
