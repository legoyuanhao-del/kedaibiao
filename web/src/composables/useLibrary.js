import { reactive, ref, computed, watch, onBeforeUnmount } from 'vue'
import { listVideos } from '@/api/videos.js'
import { STATUS_LABELS } from '@/config/library.js'

const DEFAULT_SORT = 'published'
const PAGE_SIZE = 20
// U5：左侧 UP 主列表默认只显示 20 个，超出的收在「更多」后面
const CREATOR_CAP = 20

export function useLibrary() {
  const loading = ref(false)
  const loadingMore = ref(false)
  const error = ref('')
  const total = ref(0)
  let requestVersion = 0
  let applying = false

  const allVideos = ref([])
  const creators = ref([])
  const hasMore = ref(false)
  const offset = ref(0)

  const search = ref('')
  // 类型 tabs = 现行 10 种分析类型（analysis_types.type_id）。
  // 2026-08-17 多选改造（U10 接线）：后端 analysis_type_id 已支持逗号分隔多值（OR 并集），
  // 前端改为数组，空数组 = 不筛选（不传该参数），与旧单选的空串语义一致。
  const analysisTypeIds = ref([])
  // 知识地图学科过滤：当前生效的 taxonomy_nodes.id（含子孙，后端展开）
  const nodeId = ref(null)
  const creatorId = ref(null)
  const statusFilters = ref([])
  const sort = ref(DEFAULT_SORT)
  const deepSearch = ref(false)
  const showAllCreators = ref(false)
  // 选中 UP 主的名字缓存：facet 聚合跟随其余筛选条件，选中的 UP 主可能因 0 条匹配
  // 从聚合里消失——用缓存名字把它钉回列表（计数 0），侧栏不突然少一项。
  const creatorNameCache = new Map()

  function snapshotFilters() {
    return {
      creatorId: creatorId.value, nodeId: nodeId.value,
      search: search.value, deepSearch: deepSearch.value,
      analysisTypeIds: [...analysisTypeIds.value], statusFilters: [...statusFilters.value],
      sort: sort.value,
    }
  }

  function paramsFor(filters, pageOffset = 0) {
    const params = { cards: 1, limit: PAGE_SIZE, offset: pageOffset, sort: filters.sort || DEFAULT_SORT }
    if (filters.creatorId) params.creator_id = filters.creatorId
    if (filters.nodeId) params.node_id = filters.nodeId
    if (filters.search?.trim()) {
      params.q = filters.search.trim()
      if (filters.deepSearch) params.deep_search = '1'
    }
    if (filters.analysisTypeIds?.length) params.analysis_type_id = filters.analysisTypeIds.join(',')
    // 五种已有内容在服务器整库取交集；翻页与预览共用同一组条件。
    if (filters.statusFilters?.length) params.content_status = filters.statusFilters.join(',')
    return params
  }

  async function previewFilters(filters) {
    const res = await listVideos({ ...paramsFor(filters), limit: 1, with_facets: '1', facets_only: '1' })
    if (Array.isArray(res)) throw new Error('筛选预览接口尚未就绪，请更新服务端')
    return { total: Number(res.total) || 0, creators: res.creators || [], nodes: res.nodes || [] }
  }

  async function fetchVideos(reset) {
    const params = paramsFor(snapshotFilters(), offset.value)
    if (reset) params.with_creators = '1'
    else params.with_page = '1'
    const res = await listVideos(params)
    const items = Array.isArray(res) ? res : (res.items || [])
    return {
      items,
      has_more: Array.isArray(res) ? items.length === PAGE_SIZE : Boolean(res.has_more),
      creators: Array.isArray(res) ? null : res.creators || null,
      total: Array.isArray(res) ? null : res.total,
    }
  }

  function applyCreatorFacets(list) {
    list.forEach((c) => creatorNameCache.set(c.id, c.name))
    list.sort((a, b) => {
      const ca = Number(a.video_count) || 0
      const cb = Number(b.video_count) || 0
      if (ca !== cb) return cb - ca
      return String(a.name || '').localeCompare(String(b.name || ''), 'zh-CN')
    })
    creators.value = list
    showAllCreators.value = false
  }

  async function load(reset = true) {
    const version = ++requestVersion
    if (reset) {
      offset.value = 0
      allVideos.value = []
      hasMore.value = false
    }
    loading.value = reset
    if (!reset) loadingMore.value = true
    error.value = ''
    try {
      const res = await fetchVideos(reset)
      if (version !== requestVersion) return
      if (res.total != null) total.value = Number(res.total) || 0
      if (reset && res.creators) applyCreatorFacets(res.creators)
      if (reset) allVideos.value = res.items
      else allVideos.value.push(...res.items)
      hasMore.value = res.has_more
      offset.value += res.items.length
    } catch (e) {
      if (version === requestVersion) error.value = e.message
    } finally {
      if (version === requestVersion) {
        loading.value = false
        loadingMore.value = false
      }
    }
  }

  async function loadMore() {
    if (loading.value || loadingMore.value || !hasMore.value) return
    await load(false)
  }

  const videos = computed(() => allVideos.value)

  // U5：选中 UP 主在其余筛选下 0 条时会从聚合里消失，钉回列表顶部（计数 0）
  const creatorsWithSelection = computed(() => {
    const list = creators.value
    if (creatorId.value != null && !list.some((c) => c.id === creatorId.value)) {
      const name = creatorNameCache.get(creatorId.value)
      if (name) return [{ id: creatorId.value, name, video_count: 0 }, ...list]
    }
    return list
  })
  const visibleCreators = computed(() =>
    showAllCreators.value
      ? creatorsWithSelection.value
      : creatorsWithSelection.value.slice(0, CREATOR_CAP),
  )
  const creatorOverflow = computed(() =>
    Math.max(0, creatorsWithSelection.value.length - CREATOR_CAP),
  )

  function toggleStatus(key) {
    const idx = statusFilters.value.indexOf(key)
    if (idx >= 0) statusFilters.value.splice(idx, 1)
    else statusFilters.value.push(key)
    // B9：server 型 chip 切换后从后端重新拉第一页（一次请求），不再本地过滤
    load()
  }

  // 点类型 tab = 切换该成员的选中态（多选）；已选再点 = 取消
  function toggleAnalysisType(typeId) {
    if (!typeId) return
    const idx = analysisTypeIds.value.indexOf(typeId)
    if (idx >= 0) analysisTypeIds.value.splice(idx, 1)
    else analysisTypeIds.value.push(typeId)
    load()
  }

  // 点「视频结构筛选」chip = 一键清空全部选中（回退到不筛选）
  function clearAnalysisTypes() {
    if (!analysisTypeIds.value.length) return
    analysisTypeIds.value = []
    load()
  }

  function setNodeFilter(id) {
    const next = id || null
    if (next === nodeId.value) return
    nodeId.value = next
    load()
  }

  function selectCreator(id) {
    creatorId.value = id === creatorId.value ? null : id
    load()
  }

  function toggleShowAllCreators() {
    showAllCreators.value = !showAllCreators.value
  }

  let timer = null
  function onSearch() {
    clearTimeout(timer)
    timer = setTimeout(() => {
      load()
    }, 250)
  }

  function applyFilters(filters) {
    clearTimeout(timer)
    applying = true
    if ('creatorId' in filters) creatorId.value = filters.creatorId || null
    if ('nodeId' in filters) nodeId.value = filters.nodeId || null
    if ('analysisTypeIds' in filters) analysisTypeIds.value = [...filters.analysisTypeIds]
    if ('statusFilters' in filters) statusFilters.value = [...filters.statusFilters]
    if ('search' in filters) search.value = filters.search
    if ('deepSearch' in filters) deepSearch.value = Boolean(filters.deepSearch)
    if ('sort' in filters) sort.value = filters.sort
    applying = false
    return load()
  }

  watch(sort, () => {
    if (!applying) load()
  }, { flush: 'sync' })
  onBeforeUnmount(() => {
    clearTimeout(timer)
    requestVersion++
  })

  load()

  return reactive({
    loading,
    total,
    snapshotFilters,
    previewFilters,
    applyFilters,
    loadingMore,
    error,
    videos,
    allVideos,
    creators,
    visibleCreators,
    creatorOverflow,
    hasMore,
    search,
    analysisTypeIds,
    nodeId,
    creatorId,
    statusFilters,
    sort,
    deepSearch,
    showAllCreators,
    toggleAnalysisType,
    clearAnalysisTypes,
    setNodeFilter,
    selectCreator,
    toggleStatus,
    toggleShowAllCreators,
    onSearch,
    loadMore,
    refresh: () => load(true),
    STATUS_LABELS,
  })
}
