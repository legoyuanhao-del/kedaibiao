import { reactive, ref, computed, watch } from 'vue'
import { getCreatorHome } from '@/api/creators.js'
import { declineMerge, suggestMerge, commitMerge } from '@/api/videos.js'
import {
  getCreatorDomainProjection,
  getCreatorDomainFilterOptions,
  getCreatorClassificationMap,
} from '@/api/knowledge.js'
import { useFeatureFlags } from '@/composables/useFeatureFlags.js'
import { formatDateShort, formatDuration } from '@/utils/format.js'
import { STATUS_LABELS } from '@/config/library.js'

function pubTs(v) {
  const s = String(v == null ? '' : v).trim()
  if (/^\d+$/.test(s)) return Number(s)
  const t = Date.parse(s)
  return Number.isNaN(t) ? 0 : t / 1000
}

function groupSortTime(g) {
  const arr = [...(g.parts || []), ...(g.merged_units || [])]
  return arr.length ? Math.max(...arr.map((v) => pubTs(v.published_at))) : 0
}

function groupMaxDur(g) {
  const arr = [...(g.parts || []), ...(g.merged_units || [])]
  return arr.length ? Math.max(...arr.map((v) => Number(v.duration) || 0)) : 0
}

// 17A：组级"有正式类型化分析"= 组内任一可点击单元（分P或合并单元）has_analysis。
// 合并单元也算可点击单元，避免有分析的合并单元被藏到无分析组后面。
function groupHasAnalysis(g) {
  const arr = [...(g.parts || []), ...(g.merged_units || [])]
  return arr.some((v) => v && v.has_analysis)
}

export function useCreatorHome(creatorKey) {
  const loading = ref(false)
  const error = ref('')
  const data = ref(null)
  const sort = ref('date_desc')
  const selection = ref({})
  const mergeModal = ref({ open: false, bvid: '', topics: [], pageMap: {} })
  const mergeWorking = ref(false)

  // 知识体系 v2：开关 ON 才拉取；拉取失败静默回退（不显示新 UI，等同旧读取）
  const { knowledgeV2Read } = useFeatureFlags()
  const projection = ref(null)
  const filterOptions = ref(null)
  const classMap = ref(null)
  const activeFilter = ref('all') // 'all' | 'domain:<node_id>' | 'non_knowledge' | 'unclassified'

  const creator = computed(() => data.value?.creator)
  const stats = computed(() => data.value?.stats || {})
  const internalId = computed(() => creator.value?.id || null)

  const groups = computed(() => {
    if (!data.value?.groups) return []
    const arr = data.value.groups.slice()
    arr.sort((a, b) => {
      // 17A：有/未分析优先——第一键是组级 has_analysis，同类内按发布时间新到旧
      if (sort.value === 'analysis_first' || sort.value === 'no_analysis_first') {
        const ha = groupHasAnalysis(a) ? 1 : 0
        const hb = groupHasAnalysis(b) ? 1 : 0
        if (ha !== hb) return sort.value === 'analysis_first' ? hb - ha : ha - hb
        return groupSortTime(b) - groupSortTime(a)
      }
      if (sort.value === 'dur_desc') return groupMaxDur(b) - groupMaxDur(a)
      const ta = groupSortTime(a)
      const tb = groupSortTime(b)
      return sort.value === 'date_asc' ? ta - tb : tb - ta
    })
    return arr
  })

  async function resolveHome() {
    const key = String(creatorKey.value)
    if (!key) throw new Error('无效的 UP 主编号')
    return getCreatorHome(key)
  }

  async function load() {
    loading.value = true
    error.value = ''
    projection.value = null
    filterOptions.value = null
    classMap.value = null
    activeFilter.value = 'all'
    try {
      data.value = await resolveHome()
      if (knowledgeV2Read.value) loadKnowledge()
    } catch (e) {
      error.value = e.message || '加载失败'
      data.value = null
    } finally {
      loading.value = false
    }
  }

  // ===== 知识体系 v2：主领域投影 + 客户端筛选 =====

  async function loadKnowledge() {
    const key = String(creatorKey.value)
    if (!key) return
    try {
      const [proj, opts, map] = await Promise.all([
        getCreatorDomainProjection(key),
        getCreatorDomainFilterOptions(key),
        getCreatorClassificationMap(key),
      ])
      projection.value = proj || null
      filterOptions.value = opts || null
      classMap.value = (map && map.map) || {}
    } catch (_) {
      // 新读取失败时静默回退：不显示新 UI
      projection.value = null
      filterOptions.value = null
      classMap.value = null
    }
  }

  // 锁定状态：后端把投影行嵌在 projection 字段里（{ projection: { status, lock_reason, ... } }），
  // 防御性兼容扁平返回（status/lock_reason 被提升到顶层的情况）
  const domainLocked = computed(() => {
    const p = projection.value
    if (!p) return false
    return (p.status ?? p.projection?.status) === 'locked'
  })
  const domainLockReason = computed(() => {
    const p = projection.value
    return p?.lock_reason ?? p?.projection?.lock_reason ?? ''
  })

  const filterChips = computed(() => {
    if (!knowledgeV2Read.value || !filterOptions.value) return []
    const chips = [{ key: 'all', label: '全部' }]
    for (const d of filterOptions.value.domains || []) {
      chips.push({ key: `domain:${d.node_id}`, label: `${d.name}(${d.count ?? 0})` })
    }
    chips.push({ key: 'non_knowledge', label: `非知识类(${filterOptions.value.non_knowledge_count ?? 0})` })
    chips.push({ key: 'unclassified', label: `未分类(${filterOptions.value.unclassified_count ?? 0})` })
    return chips
  })

  // classification-map 的 key 防御性匹配：按视频 id / bvid / bvid+page 多种形态尝试
  function classEntry(video, group) {
    const map = classMap.value
    if (!map || !video) return null
    const keys = []
    if (video.id != null) keys.push(String(video.id))
    if (video.bvid) keys.push(String(video.bvid))
    const bvid = video.bvid || group?.bvid
    const page = video.page_number
    if (bvid && page != null) {
      keys.push(`${bvid}#P${page}`, `${bvid}#${page}`, `${bvid}:${page}`, `${bvid}_p${page}`)
    }
    for (const k of keys) {
      if (map[k]) return map[k]
    }
    return null
  }

  function matchesFilter(video, group) {
    const f = activeFilter.value
    if (f === 'all') return true
    const e = classEntry(video, group)
    if (f === 'non_knowledge') return e?.knowledge_status === 'non_knowledge'
    if (f === 'unclassified') return !e || e.knowledge_status === 'unclassified'
    if (f.startsWith('domain:')) {
      const nid = f.slice('domain:'.length)
      return e?.knowledge_status === 'knowledge' && String(e.l1_node_id) === nid
    }
    return true
  }

  // 开关 OFF 或「全部」时原样返回 groups（DOM 与旧版一致）；选中筛选后客户端过滤
  const visibleGroups = computed(() => {
    if (!knowledgeV2Read.value || activeFilter.value === 'all' || !classMap.value) {
      return groups.value
    }
    const out = []
    for (const g of groups.value) {
      if (!g.is_series) {
        if (matchesFilter(g.parts[0], g)) out.push(g)
        continue
      }
      const units = (g.merged_units || []).filter((m) => matchesFilter(m, g))
      const parts = (g.parts || []).filter((p) => matchesFilter(p, g))
      if (units.length || parts.length) {
        out.push({ ...g, merged_units: units, parts, part_count: parts.length })
      }
    }
    return out
  })

  function isSelected(bvid, page) {
    return selection.value[bvid]?.has(page) ?? false
  }

  function selectedCount(bvid) {
    return selection.value[bvid]?.size || 0
  }

  function setSelection(bvid, pages) {
    selection.value = { ...selection.value, [bvid]: new Set(pages) }
  }

  function selectAll(bvid) {
    const g = data.value?.groups?.find((x) => x.bvid === bvid)
    if (!g) return
    setSelection(bvid, g.parts.filter((p) => p.needs_disposition).map((p) => p.page_number))
  }

  function selectNone(bvid) {
    setSelection(bvid, [])
  }

  function togglePart(bvid, page) {
    const cur = new Set(selection.value[bvid] || [])
    if (cur.has(page)) cur.delete(page)
    else cur.add(page)
    setSelection(bvid, Array.from(cur))
  }

  async function decline(bvid) {
    if (!window.confirm('确定将待处理的分P各自发布？发布后可以单独分析。')) return
    try {
      await declineMerge(bvid)
      await load()
    } catch (e) {
      alert('操作失败：' + e.message)
    }
  }

  function pageMapFor(bvid) {
    const g = data.value?.groups?.find((x) => x.bvid === bvid)
    if (!g) return {}
    const map = {}
    for (const p of g.parts || []) {
      if (p.needs_disposition) map[p.page_number] = p.id
    }
    return map
  }

  async function openMerge(bvid) {
    const sel = selection.value[bvid]
    if (!sel || sel.size < 2) {
      alert('请先勾选至少 2 个分P（可用「全选」），再点合并。')
      return
    }
    mergeWorking.value = true
    try {
      const pages = Array.from(sel).sort((a, b) => a - b)
      const res = await suggestMerge(bvid, pages)
      mergeModal.value = {
        open: true,
        bvid,
        topics: res.topics || [],
        pageMap: pageMapFor(bvid),
      }
    } catch (e) {
      alert('归类建议失败：' + e.message)
    } finally {
      mergeWorking.value = false
    }
  }

  async function commitMergeTopics(bvid, topics) {
    if (!topics.length) return
    // 18A：合并提交必须给每个源分P 明确归宿——先算出未纳入主题单元的分P，
    // 让用户显式选择（明确废弃 / 中止），不许静默吞掉（服务端同样强制 400）。
    const g = data.value?.groups?.find((x) => x.bvid === bvid)
    const allPages = (g?.parts || []).filter((p) => p.needs_disposition).map((p) => p.page_number)
    const covered = new Set()
    for (const t of topics) {
      for (const s of t.segments || []) {
        const part = (g?.parts || []).find((p) => p.id === s.video_id)
        if (part) covered.add(part.page_number)
      }
    }
    const uncovered = allPages.filter((p) => !covered.has(p))
    let unselectedAction = null
    if (uncovered.length) {
      const ok = window.confirm(
        `还有 ${uncovered.length} 个分P（P${uncovered.join('、P')}）未纳入任何主题单元。\n\n` +
          '点「确定」：确认这些原分P将继续保留为私有原料，且不会被发布。\n' +
          '点「取消」：中止提交，回去重新勾选。',
      )
      if (!ok) return
      unselectedAction = 'discard'
    }
    mergeWorking.value = true
    try {
      await commitMerge(bvid, topics, unselectedAction)
      mergeModal.value.open = false
      setSelection(bvid, [])
      await load()
    } catch (e) {
      alert('合并提交失败：' + e.message)
    } finally {
      mergeWorking.value = false
    }
  }

  function closeMergeModal() {
    mergeModal.value.open = false
  }

  function statusLabelsFor(video) {
    return STATUS_LABELS.filter((s) => s.has(video))
  }

  watch(() => creatorKey.value, load, { immediate: true })
  // 功能开关异步到达：变 ON 时补拉知识 v2 数据
  watch(knowledgeV2Read, (on) => {
    if (on && data.value) loadKnowledge()
  })

  return reactive({
    loading,
    error,
    data,
    sort,
    selection,
    mergeModal,
    mergeWorking,
    creator,
    internalId,
    stats,
    groups,
    knowledgeV2Read,
    projection,
    domainLocked,
    domainLockReason,
    filterChips,
    activeFilter,
    visibleGroups,
    formatDuration,
    formatDateShort,
    isSelected,
    selectedCount,
    selectAll,
    selectNone,
    togglePart,
    decline,
    openMerge,
    commitMergeTopics,
    closeMergeModal,
    statusLabelsFor,
    load,
  })
}
