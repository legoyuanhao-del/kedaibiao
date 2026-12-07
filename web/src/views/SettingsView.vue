<script setup>
import { videoPath } from '@/utils/videoLinks.js'
import { ref, watch, computed, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAdmin } from '@/composables/useAdmin.js'
import { useJobStore } from '@/stores/jobs.js'
import { generateAsync } from '@/api/videos.js'
import { health as healthApi } from '@/api/health.js'
import { updateFeatures } from '@/api/config.js'
import { get, post, put } from '@/api/client.js'
import { useFeatureFlags } from '@/composables/useFeatureFlags.js'
import { ASSIGNABLE_VIDEO_TYPES } from '@/config/library.js'
import LlmConfigEditor from '@/components/admin/LlmConfigEditor.vue'
import SystemPromptEditor from '@/components/admin/SystemPromptEditor.vue'
import PromptTemplateEditor from '@/components/admin/PromptTemplateEditor.vue'
import PromptTestLab from '@/components/admin/PromptTestLab.vue'
import CreatorTypeGrid from '@/components/admin/CreatorTypeGrid.vue'
import RemediationPanel from '@/components/admin/RemediationPanel.vue'
import ContentReviewAdminPanel from '@/components/admin/ContentReviewAdminPanel.vue'

const a = useAdmin()
const route = useRoute()
const router = useRouter()
const jobStore = useJobStore()

const selectedSummaryIds = ref(new Set())
const selectedAnalysisIds = ref(new Set())
const batchSearch = ref('')
const newUser = ref({ phone: '', password: '', role: 'user' })
const topUpAmount = ref({})
const versionInfo = ref(null)
const versionLoading = ref(false)

// 功能开关：知识体系·新分类读取（reactive 单例，保存后 refresh）
const { knowledgeV2Read, refresh: refreshFeatures } = useFeatureFlags()
const featureSaving = ref(false)

async function toggleKnowledgeV2Read(e) {
  const next = !!e.target.checked
  featureSaving.value = true
  try {
    await updateFeatures({ knowledge_v2_read: next })
    await refreshFeatures()
  } catch (err) {
    e.target.checked = !next
    alert('保存失败：' + err.message)
  } finally {
    featureSaving.value = false
  }
}

// 12C / P4：官方骨架心法（writing_mindset）纯文本读写入口。
// 只改心法（每行一句）；sections 不进这个入口——它不进模型，给人看只会误导"改了它有用"。
// 草稿不生效，发布才生效（发布后旧版本转 archived）。
const mindsetList = ref([])
const mindsetLoading = ref(false)
const mindsetTypeId = ref('')
const mindsetText = ref('')
const mindsetSaving = ref(false)
const mindsetMsg = ref('')

const currentMindsetEntry = computed(
  () => mindsetList.value.find((x) => x.type_id === mindsetTypeId.value) || null
)

// 编辑起点：有草稿接着草稿改，没有就从线上生效文本开始
function fillMindsetText() {
  const e = currentMindsetEntry.value
  mindsetText.value = e?.latest_draft?.mindset_text || e?.published?.mindset_text || ''
  mindsetMsg.value = ''
}

async function loadMindsets(keepSelection) {
  mindsetLoading.value = true
  try {
    mindsetList.value = await get('/admin/skeleton-mindsets')
    if (!keepSelection || !mindsetList.value.some((x) => x.type_id === mindsetTypeId.value)) {
      mindsetTypeId.value = mindsetList.value[0]?.type_id || ''
    }
    fillMindsetText()
  } catch (e) {
    alert('加载骨架心法失败：' + e.message)
  } finally {
    mindsetLoading.value = false
  }
}

function mindsetSourceLabel(src) {
  return { module: '模块库', builtin_fallback: '内置回退（模块未带心法）', none: '无' }[src] || src || '—'
}

watch(mindsetTypeId, fillMindsetText)

async function saveMindsetDraft() {
  if (!mindsetTypeId.value) return
  mindsetSaving.value = true
  try {
    const res = await put(`/admin/skeleton-mindsets/${mindsetTypeId.value}/draft`, {
      mindset_text: mindsetText.value,
    })
    mindsetMsg.value = `已存草稿 v${res.draft.version}（线上未变，发布后生效）`
    await loadMindsets(true)
  } catch (e) {
    alert('存草稿失败：' + e.message)
  } finally {
    mindsetSaving.value = false
  }
}

async function publishMindset() {
  const e = currentMindsetEntry.value
  if (!e?.latest_draft) {
    alert('当前类型没有可发布的草稿')
    return
  }
  if (!window.confirm(`确定发布「${e.name_zh}」草稿 v${e.latest_draft.version}？发布后旧版本转 archived，线上立即生效。`)) return
  mindsetSaving.value = true
  try {
    const res = await post(`/admin/skeleton-mindsets/${mindsetTypeId.value}/publish`, {})
    mindsetMsg.value = `已发布 v${res.published.version}（旧版本已归档，当前 published ${res.published_count} 条）`
    await loadMindsets(true)
  } catch (e) {
    alert('发布失败：' + e.message)
  } finally {
    mindsetSaving.value = false
  }
}

async function loadVersion() {
  versionLoading.value = true
  try {
    versionInfo.value = await healthApi.health()
  } catch (e) {
    versionInfo.value = { error: e.message || '获取版本信息失败' }
  } finally {
    versionLoading.value = false
  }
}

onMounted(() => {
  if (route.params.section === 'version-info') loadVersion()
})

const domains = [
  { key: 'video', label: '视频分析设置', icon: '📹' },
  { key: 'prompts', label: 'Prompt 与分类系统', icon: '📝' },
  { key: 'system', label: '系统设置', icon: '⚙️' },
  { key: 'tasks', label: '任务与内容治理', icon: '📋' },
]

const domainDefaultSub = {
  video: 'creator-types',
  prompts: 'templates',
  system: 'api-config',
  tasks: 'content-issues',
}

const subTabs = {
  video: [
    { key: 'creator-types', label: 'UP 主分类' },
    { key: 'video-sys-prompt', label: '全文梳理模板' },
    { key: 'batch-analyze', label: '批量分析' },
  ],
  prompts: [
    { key: 'templates', label: 'Prompt 模板' },
    { key: 'skeleton-mindset', label: '骨架心法' },
    { key: 'pending-subdivision', label: '待细分视频' },
    { key: 'classification-gaps', label: '分类缺口提案' },
    { key: 'skeleton-gaps', label: '骨架缺口(type_gap)' },
    { key: 'prompt-test-lab', label: 'Prompt 测试台' },
  ],
  system: [
    { key: 'api-config', label: 'API 配置' },
    { key: 'task-assign', label: '模型任务分配' },
    { key: 'user-mgmt', label: '用户管理' },
    { key: 'version-info', label: '版本信息' },
  ],
  tasks: [
    { key: 'content-issues', label: '内容治理' },
    { key: 'content-review', label: '内容核查' },
    { key: 'merge-duplicates', label: '合并遗留查重' },
    { key: 'remediation', label: '存量补救' },
  ],
}

const sectionMap = {
  video: 'video',
  'creator-types': 'video',
  'video-sys-prompt': 'video',
  'batch-analyze': 'video',
  prompts: 'prompts',
  templates: 'prompts',
  'skeleton-mindset': 'prompts',
  'pending-subdivision': 'prompts',
  'classification-gaps': 'prompts',
  'skeleton-gaps': 'prompts',
  'prompt-test-lab': 'prompts',
  system: 'system',
  'api-config': 'system',
  'task-assign': 'system',
  'user-mgmt': 'system',
  'version-info': 'system',
  tasks: 'tasks',
  'content-issues': 'tasks',
  'content-review': 'tasks',
  'merge-duplicates': 'tasks',
  remediation: 'tasks',
  content: 'tasks',
  users: 'system',
  concepts: 'knowledge',
}

const activeDomain = ref('video')
const activeSub = ref('creator-types')

// 12C：进入「骨架心法」子页时才拉取（activeSub 在上面声明后才能 watch）
watch(activeSub, (s) => {
  if (s === 'skeleton-mindset' && !mindsetList.value.length) loadMindsets()
})

function normalizeSection(section) {
  return sectionMap[section] || 'video'
}

function setDomain(key) {
  activeDomain.value = key
  activeSub.value = domainDefaultSub[key]
  router.push(`/settings/${domainDefaultSub[key]}`)
}

function setSub(key) {
  activeSub.value = key
  router.push(`/settings/${key}`)
}

watch(
  () => route.params.section,
  (section) => {
    const domain = normalizeSection(section)
    activeDomain.value = domain
    const validSubs = subTabs[domain] || []
    const wanted = validSubs.find((s) => s.key === section)
    activeSub.value = wanted ? wanted.key : domainDefaultSub[domain]
  },
  { immediate: true }
)

function formatDate(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString('zh-CN')
}

function jobStatusClass(status) {
  if (status === 'completed') return 'done'
  if (status === 'failed') return 'err'
  if (status === 'running') return 'running'
  return ''
}

async function resolveReviewItem(id) {
  if (!window.confirm('确定标记该复核项为已处理？')) return
  try {
    await a.resolve(id)
  } catch (e) {
    alert('操作失败：' + e.message)
  }
}

function batchSelected(id) {
  return a.selectedBatchIds.has(id)
}

function toggleBatch(id) {
  a.toggleBatch(id)
}

function selectAllBatch() {
  a.setBatchSelection(filteredBatchCandidates.value.map((v) => v.id))
}

async function submitBatch() {
  const count = a.selectedBatchIds.size
  if (!count) return
  if (!window.confirm(`确定提交 ${count} 个视频进行批量全文梳理（并补齐分类信息与知识坐标）？此操作会消耗模型调用。`)) return
  try {
    await a.submitBatch()
  } catch (e) {
    alert('提交失败：' + e.message)
  }
}

function formatClassification(clf) {
  if (!clf) return '—'
  if (clf.status === 'skipped') return `跳过（${clf.reason || '已有分类/锁定'}）`
  if (clf.status === 'failed') return `分类失败（${clf.reason || ''}）`
  if (clf.status !== 'done') return `未知（${clf.status}）`
  const ks = clf.knowledge_status === 'knowledge' ? '知识类' : clf.knowledge_status === 'non_knowledge' ? '非知识类' : '未分类'
  const domain = clf.path_text || '—'
  const atype = clf.analysis_type_name || clf.analysis_type_id || '—'
  return `${ks} · ${domain} · ${atype}`
}

function batchItemStatusText(it) {
  if (it.status === 'completed') return '✅ 完成'
  if (it.status === 'failed') return `❌ ${it.error || '失败'}`
  if (it.status === 'running') return '⏳ 处理中…'
  return it.status || '—'
}

function retryIncompleteBatch() {
  a.retryIncomplete()
}

// ---- R1/R2：批量重判面板 helpers ----
const gapNotes = ref({})
const gapApproveMsg = ref('')
const gapApproveErr = ref('')

// ---- 骨架「说不」：type_gap 观察 / 候选面板 helpers ----
const tgConfirms = ref({}) // structure -> { selected:Set(video_id), reason, structure }
const tgDismissNotes = ref({})
const tgMsg = ref('')
const tgErr = ref('')

function tgSelected(vid, structure) {
  const c = tgConfirms.value[structure]
  return !!(c && c.selected && c.selected.has(vid))
}
function tgToggle(vid, structure) {
  const c = (tgConfirms.value[structure] = tgConfirms.value[structure] || { selected: new Set(), reason: '', structure })
  if (c.selected.has(vid)) c.selected.delete(vid)
  else c.selected.add(vid)
}
function tgConfReason(structure) {
  const c = tgConfirms.value[structure]
  return (c && c.reason) || ''
}
function tgSetReason(structure, val) {
  const c = (tgConfirms.value[structure] = tgConfirms.value[structure] || { selected: new Set(), reason: '', structure })
  c.reason = val
}
async function tgConfirm(group) {
  const c = tgConfirms.value[group.structure] || { selected: new Set(), reason: '', structure: group.structure }
  const vids = [...c.selected]
  if (vids.length < 2) {
    tgErr.value = '至少勾选 2 个不同视频才能确认成候选（单条不算，铁律 §1）'
    return
  }
  tgMsg.value = ''
  tgErr.value = ''
  try {
    const res = await a.confirmTypeGap({ video_ids: vids, structure: group.structure, reason: c.reason })
    tgMsg.value = `已确认骨架候选 #${res.candidate_id}（${res.video_count} 条视频）`
    tgConfirms.value[group.structure] = undefined
    await a.loadTypeGapObservations('pending')
  } catch (e) {
    tgErr.value = '确认失败：' + e.message
  }
}
async function tgDismiss(v) {
  const note = (tgDismissNotes.value[v.observation_id] || '').trim()
  if (!window.confirm(`把这条观察标记为已处理？${note ? '备注：' + note : ''}`)) return
  tgMsg.value = ''
  tgErr.value = ''
  try {
    await a.dismissTypeGap(v.observation_id, note)
    tgMsg.value = '已标记处理'
  } catch (e) {
    tgErr.value = '标记失败：' + e.message
  }
}
async function tgReview(c, status) {
  const label = status === 'accepted' ? '已处理/accepted' : '驳回/rejected'
  if (!window.confirm(`把候选 #${c.id} 标记为「${label}」？`)) return
  tgMsg.value = ''
  tgErr.value = ''
  try {
    await a.reviewTypeGap(c.id, { status, note: '' })
    tgMsg.value = `候选 #${c.id} → ${status}`
    await a.loadTypeGapCandidates('pending')
  } catch (e) {
    tgErr.value = '标记失败：' + e.message
  }
}

function rejudgeSelected(id) {
  return a.rejudgeSelected.has(id)
}

function toggleRejudge(id) {
  a.toggleRejudge(id)
}

async function submitRejudgeBatch() {
  const count = a.rejudgeSelected.size
  if (!count) return
  if (!window.confirm(`确定对选中的 ${count} 个视频批量重判分类？此操作会调用判定模型，并新增一条分类版本（旧版本转历史保留）。`)) return
  try {
    await a.submitRejudgeBatch()
  } catch (e) {
    alert('提交失败：' + e.message)
  }
}

async function runSwitchOfficial(dryRun) {
  if (!dryRun && !window.confirm('确定切换站内展示版本？会把已验收 7 类视频切到最新专题解读（旧版仍保留，可逆）。')) return
  try {
    await a.runSwitchOfficial(dryRun)
  } catch (e) {
    alert('切换失败：' + e.message)
  }
}

function rejudgeClfText(snapshot) {
  if (!snapshot) return '—'
  if (snapshot.knowledge_status === 'non_knowledge') return `非知识类 v${snapshot.classification_version}`
  const node = snapshot.path_text || snapshot.node_name || `node#${snapshot.node_id}`
  const conf = snapshot.confidence != null ? `· 置信 ${snapshot.confidence}` : ''
  return `${node}${conf} v${snapshot.classification_version}`
}

async function rejectGap(g) {
  const note = (gapNotes.value[g.key] || '').trim()
  if (!window.confirm(`确定驳回提案「${g.parent_name || ''} > ${g.proposed_node}」（共 ${g.count} 条）？${note ? '备注：' + note : ''}`)) return
  try {
    for (const cid of g.candidate_ids) {
      await a.rejectGapCandidate(cid, note)
    }
    gapNotes.value[g.key] = ''
    gapApproveMsg.value = ''
    gapApproveErr.value = ''
    alert(`已驳回 ${g.count} 条提案`)
  } catch (e) {
    gapApproveErr.value = '驳回失败：' + e.message
  }
}

const gapDraft = ref(null)
const gapSaving = ref(false)
const gapParents = computed(() => gapDraft.value?.group.parent_options.filter(
  node => node.depth === gapDraft.value.depth - 1,
) || [])

function openGapDraft(group) {
  gapApproveMsg.value = ''
  gapApproveErr.value = ''
  gapDraft.value = {
    group, depth: group.proposed_depth, parent_node_id: group.proposed_parent_node_id,
    name: group.proposed_node, definition: group.definition || '', focus: '',
    resume_missing: true, rejudge_other_pending: false,
  }
}

function changeGapDepth() {
  gapDraft.value.parent_node_id = gapParents.value[0]?.id ?? null
  if (gapDraft.value.depth === 3) gapDraft.value.focus = ''
}

async function approveGap() {
  if (!gapDraft.value || gapSaving.value) return
  gapApproveErr.value = ''
  gapSaving.value = true
  try {
    const { group, ...draft } = gapDraft.value
    const res = await a.approveGapCandidate(group.candidate_ids[0], draft)
    gapDraft.value = null
    const resume = res.resume_video_ids.length ? `，续跑 ${res.resume_video_ids.length} 篇已入队` : ''
    const rejudge = res.rejudge_count ? `，另有 ${res.rejudge_count} 篇同学科视频已提交重判` : ''
    gapApproveMsg.value = `已创建「${res.parent} > ${res.cluster}」，已归类 ${res.classified_video_ids.length} 篇${resume}${rejudge}`
    if (res.queue_errors.length) gapApproveErr.value = `归类已生效，有 ${res.queue_errors.length} 个续跑或重判任务未能入队。`
  } catch (e) {
    gapApproveErr.value = '审批失败：' + e.message
  } finally {
    gapSaving.value = false
  }
}

function groupIssues(items) {
  if (!items) return { garbage: [], stale: [], staleAnalysis: [], aggregate: [], political: [], domainMismatch: [], domainMismatchCreator: [] }
  return {
    garbage: items.garbage_quick || [],
    stale: items.stale_formal || [],
    staleAnalysis: items.stale_analysis || [],
    aggregate: items.creator_aggregate_mismatch || [],
    political: items.political_misclass || [],
    domainMismatch: items.domain_mismatch || [],
    domainMismatchCreator: items.domain_mismatch_creator || [],
  }
}

function issueKey(item) {
  return item.summary_type === 'analysis' ? `a-${item.analysis_id}` : `s-${item.summary_id}`
}

function isIssueSelected(item) {
  if (item.summary_type === 'analysis') return selectedAnalysisIds.value.has(item.analysis_id)
  return selectedSummaryIds.value.has(item.summary_id)
}

function toggleIssue(item) {
  if (item.summary_type === 'analysis') {
    if (selectedAnalysisIds.value.has(item.analysis_id)) selectedAnalysisIds.value.delete(item.analysis_id)
    else selectedAnalysisIds.value.add(item.analysis_id)
  } else {
    if (selectedSummaryIds.value.has(item.summary_id)) selectedSummaryIds.value.delete(item.summary_id)
    else selectedSummaryIds.value.add(item.summary_id)
  }
}

function selectIssues(items) {
  for (const item of items) {
    if (item.summary_type === 'analysis') selectedAnalysisIds.value.add(item.analysis_id)
    else selectedSummaryIds.value.add(item.summary_id)
  }
}

function selectAllIssues() {
  if (!a.contentIssues) return
  const g = groupIssues(a.contentIssues)
  selectIssues([...g.garbage, ...g.stale, ...g.staleAnalysis])
}

function clearIssueSelection() {
  selectedSummaryIds.value.clear()
  selectedAnalysisIds.value.clear()
}

const selectedIssueCount = computed(
  () => selectedSummaryIds.value.size + selectedAnalysisIds.value.size,
)

const filteredBatchCandidates = computed(() => {
  const q = batchSearch.value.trim().toLowerCase()
  if (!q) return a.batchCandidates
  return a.batchCandidates.filter((v) =>
    (v.title || '').toLowerCase().includes(q) ||
    (v.bvid || '').toLowerCase().includes(q) ||
    (v.creator_name || '').toLowerCase().includes(q),
  )
})

const filteredCreators = computed(() => {
  const q = (a.creatorSearch || '').trim().toLowerCase()
  if (!q) return a.creators
  return a.creators.filter((c) => (c.name || '').toLowerCase().includes(q))
})

async function deleteSelectedIssues() {
  const total = selectedIssueCount.value
  if (!total) return alert('请先勾选要删除的内容')
  if (!window.confirm(`确定删除选中的 ${total} 条内容？删除后可对该视频重新生成。`)) return
  try {
    const summaryIds = Array.from(selectedSummaryIds.value)
    const analysisIds = Array.from(selectedAnalysisIds.value)
    const [sRes, aRes] = await Promise.all([a.removeSummaries(summaryIds), a.removeAnalyses(analysisIds)])
    const deleted = (sRes?.deleted_count || 0) + (aRes?.deleted_count || 0)
    alert(`已删除 ${deleted} 条，可对该视频重新生成`)
    clearIssueSelection()
  } catch (e) {
    alert('删除失败：' + e.message)
  }
}

async function regenerateAnalysis(item) {
  if (!window.confirm(`确定重新生成「${item.video_title || '未知视频'}」的专题解读？这会消耗模型调用，并新增一条解读，旧内容仍需手动删除。`)) return
  try {
    const res = await generateAsync(item.video_id, 'analysis', true)
    jobStore.startJob(res.job_id, { label: 'analysis', videoId: item.video_id, onDone: () => a.loadAll() })
  } catch (e) {
    alert('提交失败：' + e.message)
  }
}

async function createUser() {
  if (!newUser.value.phone || !newUser.value.password) {
    alert('请填写手机号和密码')
    return
  }
  try {
    await a.createUserAccount(newUser.value)
    newUser.value = { phone: '', password: '', role: 'user' }
    alert('创建成功')
  } catch (e) {
    alert('创建失败：' + e.message)
  }
}

async function topUpUser(userId) {
  const amount = Number(topUpAmount.value[userId] || 0)
  if (!amount) {
    alert('请输入充值点数')
    return
  }
  try {
    const res = await a.topUpUser(userId, amount)
    topUpAmount.value[userId] = ''
    alert(`充值成功，当前余额 ${res.credits}`)
  } catch (e) {
    alert('充值失败：' + e.message)
  }
}

async function reclassifyCreatorItem(item) {
  if (!item.creator_id) return
  if (!window.confirm('确定清掉该 UP主当前默认大分类，并按现有分区信号重新判断吗？聚合只会给复核建议，不会自动顶替。')) return
  try {
    const res = await a.reclassifyCreatorById(item.creator_id)
    const pref = res.preference || {}
    alert(pref.video_type ? `已重判为「${pref.video_type}」` : '已清空，暂未命中自动分类')
  } catch (e) {
    alert('重判失败：' + e.message)
  }
}

async function approveDomainMismatch(item) {
  if (!item.video_id || !item.suggested_video_type) return
  if (!window.confirm(`确定将该视频设为大类例外？\n当前：${item.current_video_type || '未分类'} → 建议：${item.suggested_video_type}\n这会清空小分类并锁定新的大类，需要重新生成专题解读。`)) return
  try {
    await a.overrideVideoType(item.video_id, item.suggested_video_type)
    await a.resolve(item.id)
    alert('已设为大类例外并标记复核项为已处理')
  } catch (e) {
    alert('操作失败：' + e.message)
  }
}

function openVideo(video) {
  if (!video?.video_id) return
  router.push(videoPath(video))
}

function formatJson(obj) {
  try {
    return JSON.stringify(obj, null, 2)
  } catch {
    return String(obj)
  }
}
</script>

<template>
  <section class="settings">
    <div class="settings-head">
      <div>
        <h2>设置与管理</h2>
        <p class="subhead">系统配置与管理工具，修改后请谨慎保存。</p>
      </div>
      <button class="refresh-btn" @click="a.loadAll">刷新数据</button>
    </div>

    <div class="layout">
      <aside class="domain-sidebar">
        <button
          v-for="d in domains"
          :key="d.key"
          :class="['domain-item', activeDomain === d.key ? 'on' : '']"
          @click="setDomain(d.key)"
        >
          <span class="icon">{{ d.icon }}</span>
          <span>{{ d.label }}</span>
        </button>
      </aside>

      <div class="main">
        <div class="subtabs">
          <button
            v-for="s in subTabs[activeDomain]"
            :key="s.key"
            :class="['subtab', activeSub === s.key ? 'on' : '']"
            @click="setSub(s.key)"
          >
            {{ s.label }}
          </button>
        </div>

        <div v-if="a.loading" class="empty">加载中…</div>
        <div v-else-if="a.error" class="empty err">{{ a.error }}</div>

        <!-- ===== 视频分析设置 ===== -->
        <template v-else-if="activeDomain === 'video'">
          <!-- UP 主分类 -->
          <div v-if="activeSub === 'creator-types'" class="panel">
            <h3>UP 主分类</h3>
            <div class="feature-switch">
              <label class="fs-row">
                <input
                  type="checkbox"
                  :checked="knowledgeV2Read"
                  :disabled="featureSaving"
                  @change="toggleKnowledgeV2Read"
                />
                <span>知识体系·新分类读取（knowledge_v2_read）</span>
              </label>
              <p class="fs-hint">开启后作者领域由视频统计投影自动管理；关闭后旧分类读取立即恢复。</p>
            </div>
            <p class="hint">拖拽 UP 主到对应分类区域，松开即保存。可用搜索框快速定位。</p>
            <input v-model="a.creatorSearch" class="filter-input" placeholder="搜索 UP 主…" style="margin-bottom: 12px" />
            <div v-if="!filteredCreators.length" class="empty">暂无 UP 主数据</div>
            <CreatorTypeGrid
              v-else
              :creators="filteredCreators"
              :types="ASSIGNABLE_VIDEO_TYPES"
              @update="a.setCreatorTypePreference"
            />
          </div>

          <!-- 全文梳理模板 -->
          <div v-else-if="activeSub === 'video-sys-prompt'" class="panel">
            <h3>全文梳理模板（视频分析侧）</h3>
            <SystemPromptEditor :system-prompts="a.systemPrompts" @save="a.saveSystemPrompts" />
          </div>

          <!-- 批量分析 -->
          <div v-else-if="activeSub === 'batch-analyze'" class="panel">
            <h3>批量全文梳理与分类</h3>
            <p class="hint">按大分类 / UP 主二级筛选后勾选视频，提交后补齐全文梳理、内容分类与知识坐标（不会自动生成专题解读）。断点续跑：重跑已完成条目会自动跳过。</p>
            <div class="section-actions">
              <select v-model="a.batchVideoType" class="filter-select">
                <option value="">全部大分类</option>
                <option v-for="t in ASSIGNABLE_VIDEO_TYPES" :key="t" :value="t">{{ t }}</option>
              </select>
              <select v-model="a.batchCreatorId" class="filter-select">
                <option value="">全部 UP 主</option>
                <option v-for="c in a.batchCreators" :key="c.id" :value="c.id">{{ c.name }} ({{ c.video_count }})</option>
              </select>
              <input v-model="batchSearch" class="filter-input" placeholder="搜索标题 / BV号…" />
              <button class="btn sm" @click="selectAllBatch">全选</button>
              <button class="btn sm" @click="a.setBatchSelection([])">清空</button>
              <button
                class="btn sm primary"
                :disabled="!a.selectedBatchIds.size || a.batchRunning || (a.batchJobStatus === 'running' || a.batchJobStatus === 'queued')"
                @click="submitBatch"
              >
                {{ a.batchRunning ? '提交中…' : `提交分析 (${a.selectedBatchIds.size})` }}
              </button>
            </div>
            <div v-if="!filteredBatchCandidates.length" class="empty-sm">暂无候选视频</div>
            <div v-else class="candidate-list">
              <label v-for="v in filteredBatchCandidates.slice(0, 200)" :key="v.id" class="candidate-row">
                <input type="checkbox" :checked="batchSelected(v.id)" @change="toggleBatch(v.id)" />
                <span class="title">{{ v.title || v.bvid }}</span>
                <span class="meta">{{ v.creator_name || '未知UP主' }} · {{ v.video_type || '通用类型' }}</span>
              </label>
            </div>

            <!-- 批量结果（B1：跑完之后看得到逐条结果） -->
            <div v-if="a.batchJobId" class="batch-result-panel">
              <h4>批量运行结果</h4>
              <p v-if="a.batchJobStatus === 'queued' || a.batchJobStatus === 'running'" class="batch-status running">
                ⏳ 运行中：{{ a.batchResults.length }}/{{ a.batchSummary?.total || a.batchRequestedIds.length }} 已处理（完成 {{ a.batchSummary?.completed_count || 0 }}，失败 {{ a.batchSummary?.failed_count || 0 }}）
              </p>
              <p v-else-if="a.batchJobStatus === 'succeeded'" class="batch-status done">
                ✅ 批次完成：{{ a.batchSummary?.completed_count || 0 }} 条完成，0 条失败
              </p>
              <p v-else-if="a.batchJobStatus === 'failed'" class="batch-status err">
                ⚠️ 批次未完成：完成 {{ a.batchSummary?.completed_count || 0 }} 条，失败 {{ a.batchSummary?.failed_count || 0 }} 条
                （{{ a.batchIncompleteIds().length }} 条未完成，可点「重试未完成」续跑）
              </p>
              <button
                v-if="a.batchJobStatus === 'failed' && a.batchIncompleteIds().length"
                class="btn sm primary"
                :disabled="a.batchRunning"
                @click="retryIncompleteBatch"
              >
                重试未完成 ({{ a.batchIncompleteIds().length }})
              </button>
              <div v-if="a.batchResults.length" class="batch-result-table-wrap">
                <table class="data-table batch-result-table">
                  <thead>
                    <tr>
                      <th>BVID</th>
                      <th>标题</th>
                      <th>全文梳理</th>
                      <th>分类结果（知识状态 · 内容领域 · 解读类型）</th>
                      <th>node_id</th>
                      <th>状态 / 失败原因</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="it in a.batchResults" :key="it.video_id">
                      <td class="mono">{{ it.bvid }}</td>
                      <td class="title">{{ it.title || '—' }}</td>
                      <td>{{ it.status === 'completed' ? (it.summary_created ? '🆕 新生成' : '已有') : '未生成' }}</td>
                      <td>{{ formatClassification(it.classification) }}</td>
                      <td class="mono">{{ it.classification?.node_id ?? '—' }}</td>
                      <td :class="it.status === 'failed' ? 'err' : ''">{{ batchItemStatusText(it) }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>

            <!-- B3：正式版切换（7 类已验收） -->
            <div class="batch-result-panel">
              <h4>站内展示版本切换（B3）</h4>
              <p class="hint">把已验收的 7 类（科普讲解/事件分析/观点论证/深度访谈/持仓复盘/思想梳理/实操演示）视频切到新版专题解读；未验收 3 类（战役叙事/数据解读/运作纪实）不受影响。可逆：旧版仍保留，对比页可见。已验收类型的新解读会自动切为站内展示版本，无需每次手动切。</p>
              <div class="section-actions">
                <button class="btn sm" :disabled="a.switchOfficial.running" @click="runSwitchOfficial(true)">预览（dry-run）</button>
                <button class="btn sm primary" :disabled="a.switchOfficial.running" @click="runSwitchOfficial(false)">执行切换</button>
              </div>
              <p v-if="a.switchOfficial.message" class="batch-status done">{{ a.switchOfficial.message }}</p>
              <p v-if="a.switchOfficial.error" class="batch-status err">{{ a.switchOfficial.error }}</p>
              <div v-if="a.switchOfficial.items.length" class="batch-result-table-wrap" style="max-height:300px">
                <table class="data-table batch-result-table">
                  <thead>
                    <tr><th>BVID</th><th>解读类型</th><th>旧站内版本</th><th>新站内版本</th><th>结果</th></tr>
                  </thead>
                  <tbody>
                    <tr v-for="it in a.switchOfficial.items" :key="it.video_id">
                      <td class="mono">{{ it.bvid }}</td>
                      <td>{{ it.analysis_type }}</td>
                      <td class="mono">{{ it.old_official_id ?? '—' }}</td>
                      <td class="mono">{{ it.new_official_id ?? '—' }}</td>
                      <td :class="it.switched ? '' : 'muted'">{{ it.note }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        </template>

        <!-- ===== Prompt 与分类系统 ===== -->
        <template v-else-if="activeDomain === 'prompts'">
          <div v-if="activeSub === 'templates'" class="panel">
            <h3>Prompt 模板管理</h3>
            <PromptTemplateEditor
              :templates="a.templates"
              @save="a.savePromptTemplate"
              @set-default="a.setPromptDefault"
            />
          </div>

          <!-- R2：待细分视频（只判到一级 depth==1 → 二级位置"待细分"） -->
          <div v-else-if="activeSub === 'pending-subdivision'" class="panel">
            <h3>待细分视频（depth==1）</h3>
            <p class="hint">分类完成的定义是 depth ≥ 2（blueprint §2.12.3）。以下视频只判到一级学科，尚无二级内容簇，是"该给哪个学科长二级了"的信号。勾选后可批量重判（新增二级节点后重判落位）。</p>
            <div class="section-actions">
              <label class="fs-row" style="display:inline-flex;align-items:center;gap:6px">
                <input type="checkbox" v-model="a.rejudgePendingOnly" /> 只看待细分（depth==1）
              </label>
              <select v-model="a.rejudgeL1Name" class="filter-select">
                <option value="">全部一级学科</option>
                <option v-for="l1 in a.rejudgeL1Options" :key="l1" :value="l1">{{ l1 }}</option>
              </select>
              <select v-model="a.rejudgeVideoType" class="filter-select">
                <option value="">全部解读类型</option>
                <option v-for="t in ASSIGNABLE_VIDEO_TYPES" :key="t" :value="t">{{ t }}</option>
              </select>
              <select v-model="a.rejudgeCreatorId" class="filter-select">
                <option value="">全部 UP 主</option>
                <option v-for="c in a.rejudgeCreators" :key="c.id" :value="c.id">{{ c.name }} ({{ c.video_count }})</option>
              </select>
              <button class="btn sm" @click="a.setRejudgeSelection(a.rejudgeCandidates.map((v) => v.id))">全选</button>
              <button class="btn sm" @click="a.setRejudgeSelection([])">清空</button>
              <button
                class="btn sm primary"
                :disabled="!a.rejudgeSelected.size || a.rejudgeRunning || (a.rejudgeJobStatus === 'running' || a.rejudgeJobStatus === 'queued')"
                @click="submitRejudgeBatch"
              >
                {{ a.rejudgeRunning ? '提交中…' : `批量重判 (${a.rejudgeSelected.size})` }}
              </button>
            </div>
            <div v-if="!a.rejudgeCandidates.length" class="empty-sm">暂无待细分视频</div>
            <div v-else class="candidate-list">
              <label v-for="v in a.rejudgeCandidates.slice(0, 200)" :key="v.id" class="candidate-row">
                <input type="checkbox" :checked="rejudgeSelected(v.id)" @change="toggleRejudge(v.id)" />
                <span class="title">{{ v.title || v.bvid }}</span>
                <span class="meta">{{ v.creator_name || '未知UP主' }} · {{ v.video_type || '通用类型' }}</span>
              </label>
            </div>

            <!-- 批量重判结果（逐条新旧分类对比） -->
            <div v-if="a.rejudgeJobId" class="batch-result-panel">
              <h4>批量重判结果</h4>
              <p v-if="a.rejudgeJobStatus === 'queued' || a.rejudgeJobStatus === 'running'" class="batch-status running">
                ⏳ 运行中：{{ a.rejudgeResults.length }}/{{ a.rejudgeSummary?.total || a.rejudgeRequestedIds.length }} 已处理（完成 {{ a.rejudgeSummary?.completed_count || 0 }}，失败 {{ a.rejudgeSummary?.failed_count || 0 }}）
              </p>
              <p v-else-if="a.rejudgeJobStatus === 'succeeded'" class="batch-status done">
                ✅ 批次完成：{{ a.rejudgeSummary?.completed_count || 0 }} 条重判完成
              </p>
              <p v-else-if="a.rejudgeJobStatus === 'failed'" class="batch-status err">
                ⚠️ 批次未完成：完成 {{ a.rejudgeSummary?.completed_count || 0 }} 条，失败 {{ a.rejudgeSummary?.failed_count || 0 }} 条
                （{{ a.rejudgeIncompleteIds().length }} 条未完成，可「重试未完成」续跑）
              </p>
              <button
                v-if="a.rejudgeJobStatus === 'failed' && a.rejudgeIncompleteIds().length"
                class="btn sm primary"
                :disabled="a.rejudgeRunning"
                @click="retryRejudgeIncomplete"
              >重试未完成 ({{ a.rejudgeIncompleteIds().length }})</button>
              <div v-if="a.rejudgeResults.length" class="batch-result-table-wrap">
                <table class="data-table batch-result-table">
                  <thead>
                    <tr>
                      <th>BVID</th>
                      <th>旧分类</th>
                      <th>新分类</th>
                      <th>状态 / 失败原因</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="it in a.rejudgeResults" :key="it.video_id">
                      <td class="mono">{{ it.bvid }}</td>
                      <td>{{ rejudgeClfText(it.old_classification) }}</td>
                      <td>{{ rejudgeClfText(it.current_classification) }}</td>
                      <td :class="it.status === 'failed' ? 'err' : ''">{{ it.status === 'completed' ? '✅ 完成' : ('❌ ' + (it.error || '失败')) }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          </div>

          <!-- R3：分类缺口提案池 -->
          <div v-else-if="activeSub === 'classification-gaps'" class="panel">
            <h3>分类缺口提案</h3>
            <p class="hint">先审核分类草案，确认后创建节点并直接归类提出该提案的视频。</p>
            <button class="btn sm" @click="a.loadGapCandidates">刷新</button>
            <div v-if="!a.gapCandidates.length" class="empty-sm">暂无 pending 提案</div>
            <table v-else class="data-table">
              <thead>
                <tr>
                  <th>建议节点</th>
                  <th>父节点</th>
                  <th>来源视频（当前落点）</th>
                  <th>理由</th>
                  <th>时间</th>
                  <th>重复数</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="g in a.gapCandidates" :key="g.key">
                  <td>{{ g.proposed_node }} · {{ g.proposed_depth === 3 ? '三级' : '二级' }}</td>
                  <td>{{ g.parent_name }}</td>
                  <td>
                    <div v-for="v in g.videos" :key="v.video_id" class="gap-video-cell">
                      <a :href="videoPath(v)" class="gap-video-link" target="_blank">{{ v.bvid }}</a>
                      <span class="gap-current">{{ v.current_path }}</span>
                    </div>
                  </td>
                  <td class="gap-reason">{{ g.reason }}</td>
                  <td>{{ formatDate(g.created_at) }}</td>
                  <td>{{ g.count }}</td>
                  <td>
                    <button class="btn sm primary" :disabled="gapSaving || !g.parent_options.length" @click="openGapDraft(g)">审核新建</button>
                    <input v-model="gapNotes[g.key]" class="filter-input" placeholder="驳回备注(可选)" style="width:110px" />
                    <button class="btn sm" @click="rejectGap(g)">驳回</button>
                  </td>
                </tr>
              </tbody>
            </table>
            <form v-if="gapDraft" class="gap-draft" @submit.prevent="approveGap">
              <h4>审核分类草案</h4>
              <fieldset :disabled="gapSaving">
                <label>层级
                  <select v-model.number="gapDraft.depth" @change="changeGapDepth">
                    <option :value="2">二级</option>
                    <option :value="3" :disabled="!gapDraft.group.parent_options.some(node => node.depth === 2)">三级</option>
                  </select>
                </label>
                <label>父分类
                  <select v-model.number="gapDraft.parent_node_id" required>
                    <option v-for="node in gapParents" :key="node.id" :value="node.id">{{ node.name }}</option>
                  </select>
                </label>
                <label>分类名 <input v-model.trim="gapDraft.name" maxlength="40" required /></label>
                <label>定义（最多 80 字） <textarea v-model.trim="gapDraft.definition" maxlength="80" rows="3" required /></label>
                <label v-if="gapDraft.depth === 2">补充关注点（可选，最多 80 字）
                  <textarea v-model.trim="gapDraft.focus" maxlength="80" rows="2" />
                </label>
                <label class="gap-check"><input v-model="gapDraft.resume_missing" type="checkbox" />续跑这些视频缺失的分段与专题</label>
                <label class="gap-check"><input v-model="gapDraft.rejudge_other_pending" type="checkbox" />重判同一级学科的其他待细分视频</label>
                <div>
                  <button type="submit" class="btn sm primary" :disabled="!gapDraft.parent_node_id">确认创建并归类</button>
                  <button type="button" class="btn sm" @click="gapDraft = null">取消</button>
                </div>
              </fieldset>
            </form>
            <p v-if="gapApproveMsg" class="batch-status done">{{ gapApproveMsg }}</p>
            <p v-if="gapApproveErr" class="batch-status err">{{ gapApproveErr }}</p>
          </div>

          <!-- 骨架「说不」：type_gap 观察 + 已确认候选 -->
          <div v-else-if="activeSub === 'skeleton-gaps'" class="panel">
            <h3>骨架缺口（type_gap）</h3>
            <p class="hint">系统初步判断现有解读类型无法覆盖某类内容时，会记录为待观察的问题。单条视频不算数；<b>同一类问题被 ≥2 个不同视频报出</b>才会列为候选，你可勾选多条视频确认（写入 analysis_type_candidates）。新增解读类型由管理线程/产品方决定，这里只提供查看与上报入口。</p>
            <div class="section-actions">
              <button class="btn sm" @click="a.loadTypeGapObservations('pending')">刷新观察</button>
              <button class="btn sm" @click="a.loadTypeGapCandidates('pending')">刷新候选</button>
            </div>
            <p v-if="tgMsg" class="batch-status done">{{ tgMsg }}</p>
            <p v-if="tgErr" class="batch-status err">{{ tgErr }}</p>

            <h4>待确认观察（按结构缺口归组）</h4>
            <div v-if="!a.typeGapObservations.length" class="empty-sm">暂无 pending 观察（产线未触发为预期，见任务书 §4）</div>
            <div v-else>
              <div v-for="g in a.typeGapObservations" :key="g.structure" class="candidate-group">
                <div class="gap-group-head">
                  <b>缺口：{{ g.structure }}</b>
                  <span class="meta">来源 {{ g.count }} 个视频{{ g.count >= 2 ? '（可确认）' : '（不足 2 条）' }}</span>
                </div>
                <div class="gap-videos">
                  <label v-for="v in g.videos" :key="v.observation_id" class="candidate-row">
                    <input type="checkbox" :checked="tgSelected(v.video_id, g.structure)" @change="tgToggle(v.video_id, g.structure)" />
                    <span class="title">{{ v.bvid }} · {{ v.title }}</span>
                    <span class="meta">落点：{{ v.current_path || '未分类' }}{{ v.current_type ? '（' + v.current_type + '）' : '' }}
                      <template v-if="v.reason"> ｜ 理由：{{ v.reason }}</template>
                      <template v-if="v.handled"> ｜ 已处理{{ v.handled_by ? ' by ' + v.handled_by : '' }}</template>
                    </span>
                    <button class="btn sm" @click="tgDismiss(v)">标记已处理</button>
                  </label>
                </div>
                <div class="section-actions">
                  <span v-if="g.confirmable">
                    <label>确认理由：<input :value="tgConfReason(g.structure)" @input="tgSetReason(g.structure, $event.target.value)" class="filter-input" style="width:200px" placeholder="为什么认为缺一个骨架（选填）" /></label>
                    <button class="btn sm primary" @click="tgConfirm(g)">确认成候选（≥2 视频）</button>
                  </span>
                  <span v-else class="meta">至少 2 个不同视频有该观察才能确认成候选</span>
                </div>
              </div>
            </div>

            <h4>已确认候选</h4>
            <div v-if="!a.typeGapCandidates.length" class="empty-sm">暂无已确认候选</div>
            <table v-else class="data-table">
              <thead>
                <tr><th>ID</th><th>缺口 / 理由</th><th>来源视频</th><th>状态</th><th>确认人</th><th>时间</th><th>操作</th></tr>
              </thead>
              <tbody>
                <tr v-for="c in a.typeGapCandidates" :key="c.id">
                  <td>#{{ c.id }}</td>
                  <td>{{ c.structure_note || c.reason }}</td>
                  <td>{{ (c.video_ids || []).join('、') }}</td>
                  <td>{{ c.status }}</td>
                  <td>{{ c.confirmed_by || c.reviewed_by || '—' }}</td>
                  <td>{{ formatDate(c.created_at) }}</td>
                  <td>
                    <template v-if="c.status === 'pending'">
                      <button class="btn sm primary" @click="tgReview(c, 'accepted')">已处理</button>
                      <button class="btn sm" @click="tgReview(c, 'rejected')">驳回</button>
                    </template>
                    <span v-else class="meta">{{ c.status }}</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <div v-else-if="activeSub === 'prompt-test-lab'" class="panel lab-panel">
            <PromptTestLab />
          </div>

          <!-- 骨架心法（12C/P4）：只读写 writing_mindset 纯文本，sections 不进这个入口 -->
          <div v-else-if="activeSub === 'skeleton-mindset'" class="panel">
            <h3>骨架心法（官方写作 mindset）</h3>
            <p class="hint">
              改的是每种解读类型的 writing_mindset——一组纯文本句子，每行一句。存草稿不影响线上；发布后才生效（旧版本自动转 archived）。
              sections 不在此处编辑：它不进模型，改了也没用。
            </p>
            <div v-if="mindsetLoading" class="empty">加载中…</div>
            <template v-else-if="mindsetList.length">
              <div class="section-actions">
                <select v-model="mindsetTypeId" class="filter-select">
                  <option v-for="m in mindsetList" :key="m.type_id" :value="m.type_id">
                    {{ m.name_zh }}（{{ m.type_id }}）{{ m.latest_draft ? '·有草稿' : '' }}
                  </option>
                </select>
                <button class="btn sm" @click="loadMindsets(true)">刷新</button>
              </div>
              <template v-if="currentMindsetEntry">
                <p class="hint">
                  线上：v{{ currentMindsetEntry.published?.version ?? '—' }}（生效来源：{{ mindsetSourceLabel(currentMindsetEntry.published?.mindset_source) }}）
                  <template v-if="currentMindsetEntry.latest_draft">
                    · 草稿：v{{ currentMindsetEntry.latest_draft.version }}（{{ formatDate(currentMindsetEntry.latest_draft.created_at) }}，未发布不生效）
                  </template>
                  <template v-else>· 暂无草稿</template>
                </p>
                <textarea
                  v-model="mindsetText"
                  class="mindset-editor"
                  rows="12"
                  placeholder="每行一句心法"
                ></textarea>
                <div class="section-actions">
                  <button class="btn sm" :disabled="mindsetSaving" @click="saveMindsetDraft">存草稿（线上不变）</button>
                  <button
                    class="btn primary sm"
                    :disabled="mindsetSaving || !currentMindsetEntry.latest_draft"
                    @click="publishMindset"
                  >
                    发布草稿
                  </button>
                  <span v-if="mindsetMsg" class="mindset-msg">{{ mindsetMsg }}</span>
                </div>
              </template>
            </template>
            <div v-else class="empty">暂无骨架数据</div>
          </div>
        </template>

        <!-- ===== 系统设置 ===== -->
        <template v-else-if="activeDomain === 'system'">
          <div v-if="activeSub === 'api-config'" class="panel">
            <h3>API 配置 / LLM</h3>
            <div class="config-block">
              <h4>公开配置</h4>
              <pre v-if="a.publicConfig">{{ formatJson(a.publicConfig) }}</pre>
              <p v-else class="empty-sm">无公开配置</p>
            </div>
            <div class="config-block">
              <LlmConfigEditor :llm-config="a.llmConfig" :public-config="a.publicConfig" @save="a.saveLlmConfig" />
            </div>
          </div>

          <div v-else-if="activeSub === 'task-assign'" class="panel">
            <h3>模型任务分配</h3>
            <p class="hint">各任务当前使用的厂商与模型。完整编辑请在「API 配置」页修改 LLM 配置。</p>
            <div v-if="!a.llmConfig?.tasks" class="empty">暂无任务分配数据</div>
            <table v-else class="data-table">
              <thead>
                <tr><th>任务</th><th>厂商</th><th>模型</th><th>超时(s)</th><th>重试</th><th>温度</th></tr>
              </thead>
              <tbody>
                <tr v-for="(cfg, task) in a.llmConfig.tasks" :key="task">
                  <td>{{ task }}</td>
                  <td>{{ cfg.provider || '默认' }}</td>
                  <td>{{ cfg.model || '默认' }}</td>
                  <td>{{ cfg.timeout_seconds ?? '-' }}</td>
                  <td>{{ cfg.retries ?? '-' }}</td>
                  <td>{{ cfg.temperature ?? '-' }}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <div v-else-if="activeSub === 'user-mgmt'" class="panel">
            <h3>用户管理</h3>
            <div class="section-actions">
              <input v-model="newUser.phone" class="filter-input" placeholder="手机号" />
              <input v-model="newUser.password" class="filter-input" type="password" placeholder="初始密码" />
              <select v-model="newUser.role" class="filter-select">
                <option value="user">普通用户</option>
                <option value="admin">管理员</option>
              </select>
              <button class="btn primary sm" @click="createUser">创建用户</button>
            </div>
            <div v-if="!a.users.length" class="empty">暂无用户数据</div>
            <table v-else class="data-table">
              <thead>
                <tr><th>ID</th><th>手机号</th><th>角色</th><th>余额</th><th>操作</th></tr>
              </thead>
              <tbody>
                <tr v-for="u in a.users" :key="u.id">
                  <td>{{ u.id }}</td>
                  <td>{{ u.phone }}</td>
                  <td>{{ u.role }}</td>
                  <td>{{ u.credits }}</td>
                  <td>
                    <div class="row gap8">
                      <input v-model="topUpAmount[u.id]" class="topup-input" type="number" placeholder="点数" />
                      <button class="btn sm" @click="topUpUser(u.id)">充值</button>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <div v-else-if="activeSub === 'version-info'" class="panel">
            <h3>版本信息</h3>
            <button class="btn ghost sm" :disabled="versionLoading" @click="loadVersion">刷新</button>
            <div v-if="versionLoading" class="empty">加载中…</div>
            <div v-else-if="versionInfo?.error" class="empty err">{{ versionInfo.error }}</div>
            <table v-else-if="versionInfo" class="data-table version-table">
              <tbody>
                <tr><td>服务版本</td><td><code>{{ versionInfo.server_version || '-' }}</code></td></tr>
                <tr><td>插件版本</td><td><code>{{ versionInfo.extension_version || '-' }}</code></td></tr>
                <tr><td>状态</td><td>{{ versionInfo.status || '-' }}</td></tr>
              </tbody>
            </table>
            <div v-else class="empty">点击刷新获取版本信息</div>
          </div>
        </template>

        <!-- ===== 任务与内容治理 ===== -->
        <template v-else-if="activeDomain === 'tasks'">
          <div v-if="activeSub === 'content-issues'" class="panel">
            <h3>内容治理</h3>
            <p class="hint">先列出候选，再勾选删除。删除后可回到视频详情重新生成。</p>
            <div v-if="!a.contentIssues" class="empty">暂无数据</div>
            <template v-else>
              <div class="content-issue-toolbar">
                <button class="btn ghost sm" @click="selectAllIssues">全选全部</button>
                <button class="btn primary sm" :disabled="!selectedIssueCount" @click="deleteSelectedIssues">删除选中 ({{ selectedIssueCount }})</button>
                <button v-if="selectedIssueCount" class="btn ghost sm" @click="clearIssueSelection">清空选择</button>
                <span class="meta">
                  异常分段概要 {{ groupIssues(a.contentIssues).garbage.length }} 条 · 过时全文梳理 {{ groupIssues(a.contentIssues).stale.length }} 条 · 过时专题解读 {{ groupIssues(a.contentIssues).staleAnalysis.length }} 条 · 分类复核 {{ groupIssues(a.contentIssues).aggregate.length }} 条 · 时政漏判 {{ groupIssues(a.contentIssues).political.length }} 条 · 视频大类偏离 {{ groupIssues(a.contentIssues).domainMismatch.length }} 条 · UP主大类偏离 {{ groupIssues(a.contentIssues).domainMismatchCreator.length }} 条
                </span>
              </div>
              <div class="issue-groups">
                <div class="issue-group">
                  <div class="issue-group-head">
                    <h4>异常分段概要 <span class="count">({{ groupIssues(a.contentIssues).garbage.length }})</span></h4>
                    <button v-if="groupIssues(a.contentIssues).garbage.length" class="btn mini ghost" @click="selectIssues(groupIssues(a.contentIssues).garbage)">全选本组</button>
                  </div>
                  <div v-if="!groupIssues(a.contentIssues).garbage.length" class="empty-sm">暂未发现问题</div>
                  <div v-else class="issue-list">
                    <label v-for="item in groupIssues(a.contentIssues).garbage" :key="`g-${item.summary_id}`" class="issue-row">
                      <input type="checkbox" :checked="isIssueSelected(item)" @change="toggleIssue(item)" />
                      <div class="issue-main">
                        <strong>{{ item.video_title || '未知视频' }}</strong>
                        <p>{{ item.reason }}</p>
                        <span class="preview">{{ item.preview }}</span>
                      </div>
                    </label>
                  </div>
                </div>

                <div class="issue-group">
                  <div class="issue-group-head">
                    <h4>过时全文梳理 <span class="count">({{ groupIssues(a.contentIssues).stale.length }})</span></h4>
                    <button v-if="groupIssues(a.contentIssues).stale.length" class="btn mini ghost" @click="selectIssues(groupIssues(a.contentIssues).stale)">全选本组</button>
                  </div>
                  <div v-if="!groupIssues(a.contentIssues).stale.length" class="empty-sm">暂未发现问题</div>
                  <div v-else class="issue-list">
                    <label v-for="item in groupIssues(a.contentIssues).stale" :key="`s-${item.summary_id}`" class="issue-row">
                      <input type="checkbox" :checked="isIssueSelected(item)" @change="toggleIssue(item)" />
                      <div class="issue-main">
                        <strong>{{ item.video_title || '未知视频' }}</strong>
                        <p>{{ item.reason }}</p>
                      </div>
                    </label>
                  </div>
                </div>

                <div class="issue-group">
                  <div class="issue-group-head">
                    <h4>过时专题解读 <span class="count">({{ groupIssues(a.contentIssues).staleAnalysis.length }})</span></h4>
                    <button v-if="groupIssues(a.contentIssues).staleAnalysis.length" class="btn mini ghost" @click="selectIssues(groupIssues(a.contentIssues).staleAnalysis)">全选本组</button>
                  </div>
                  <div v-if="!groupIssues(a.contentIssues).staleAnalysis.length" class="empty-sm">暂未发现问题</div>
                  <div v-else class="issue-list">
                    <label v-for="item in groupIssues(a.contentIssues).staleAnalysis" :key="`a-${item.analysis_id}`" class="issue-row">
                      <input type="checkbox" :checked="isIssueSelected(item)" @change="toggleIssue(item)" />
                      <div class="issue-main">
                        <strong>{{ item.video_title || '未知视频' }}</strong>
                        <p>{{ item.reason }}</p>
                      </div>
                      <button type="button" class="btn mini ghost" @click="regenerateAnalysis(item)">重新生成</button>
                    </label>
                  </div>
                </div>

                <div class="issue-group">
                  <h4>聚合建议待复核 <span class="count">({{ groupIssues(a.contentIssues).aggregate.length }})</span></h4>
                  <div v-if="!groupIssues(a.contentIssues).aggregate.length" class="empty-sm">暂无</div>
                  <div v-else class="issue-list">
                    <div v-for="item in groupIssues(a.contentIssues).aggregate" :key="`ag-${item.id}`" class="issue-row review-row">
                      <div class="issue-main">
                        <strong>{{ item.creator_name || item.video_title || '未知' }}</strong>
                        <p>{{ item.reason }} {{ item.confidence != null ? `· 置信度 ${Math.round(item.confidence * 100)}%` : '' }}</p>
                        <span class="preview">当前：{{ item.current_video_type || '未分类' }} · 建议：{{ item.suggested_video_type }}</span>
                      </div>
                      <div class="review-actions">
                        <button v-if="item.video_id" class="btn mini ghost" @click="openVideo(item)">看视频</button>
                        <button v-if="item.creator_id" class="btn mini primary" @click="reclassifyCreatorItem(item)">重判UP主大分类</button>
                        <button class="btn mini ghost" @click="resolveReviewItem(item.id)">标记已处理</button>
                      </div>
                    </div>
                  </div>
                </div>

                <div class="issue-group">
                  <h4>时政漏判待复核 <span class="count">({{ groupIssues(a.contentIssues).political.length }})</span></h4>
                  <div v-if="!groupIssues(a.contentIssues).political.length" class="empty-sm">暂无</div>
                  <div v-else class="issue-list">
                    <div v-for="item in groupIssues(a.contentIssues).political" :key="`po-${item.id}`" class="issue-row review-row">
                      <div class="issue-main">
                        <strong>{{ item.video_title || '未知视频' }}</strong>
                        <p>{{ item.reason }}</p>
                      </div>
                      <div class="review-actions">
                        <button v-if="item.video_id" class="btn mini ghost" @click="openVideo(item)">看视频</button>
                        <button class="btn mini ghost" @click="resolveReviewItem(item.id)">标记已处理</button>
                      </div>
                    </div>
                  </div>
                </div>

                <div class="issue-group">
                  <h4>视频大类偏离待复核 <span class="count">({{ groupIssues(a.contentIssues).domainMismatch.length }})</span></h4>
                  <div v-if="!groupIssues(a.contentIssues).domainMismatch.length" class="empty-sm">暂无</div>
                  <div v-else class="issue-list">
                    <div v-for="item in groupIssues(a.contentIssues).domainMismatch" :key="`dm-${item.id}`" class="issue-row review-row">
                      <div class="issue-main">
                        <strong>{{ item.video_title || '未知视频' }}</strong>
                        <p>{{ item.reason }} {{ item.confidence != null ? `· 置信度 ${Math.round(item.confidence * 100)}%` : '' }}</p>
                        <span class="preview">当前：{{ item.current_video_type || '未分类' }} · 建议：{{ item.suggested_video_type }}</span>
                      </div>
                      <div class="review-actions">
                        <button v-if="item.video_id" class="btn mini ghost" @click="openVideo(item)">看视频</button>
                        <button v-if="item.video_id && item.suggested_video_type" class="btn mini primary" @click="approveDomainMismatch(item)">设为大类例外</button>
                        <button class="btn mini ghost" @click="resolveReviewItem(item.id)">驳回</button>
                      </div>
                    </div>
                  </div>
                </div>

                <div class="issue-group">
                  <h4>UP主大类偏离信号 <span class="count">({{ groupIssues(a.contentIssues).domainMismatchCreator.length }})</span></h4>
                  <div v-if="!groupIssues(a.contentIssues).domainMismatchCreator.length" class="empty-sm">暂无</div>
                  <div v-else class="issue-list">
                    <div v-for="item in groupIssues(a.contentIssues).domainMismatchCreator" :key="`dmc-${item.id}`" class="issue-row review-row">
                      <div class="issue-main">
                        <strong>{{ item.creator_name || item.title || '未知' }}</strong>
                        <p>{{ item.reason }} {{ item.confidence != null ? `· 占比 ${Math.round(item.confidence * 100)}%` : '' }}</p>
                        <span class="preview">当前：{{ item.current_video_type || '未分类' }} · 建议主域：{{ item.suggested_video_type }}</span>
                      </div>
                      <div class="review-actions">
                        <button v-if="item.creator_id" class="btn mini primary" @click="reclassifyCreatorItem(item)">重判UP主大分类</button>
                        <button class="btn mini ghost" @click="resolveReviewItem(item.id)">标记已处理</button>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </template>
          </div>

          <div v-else-if="activeSub === 'content-review'" class="panel">
            <ContentReviewAdminPanel />
          </div>

          <div v-else-if="activeSub === 'merge-duplicates'" class="panel">
            <h3>合并遗留查重</h3>
            <p class="hint">只展示记录，删除功能暂未开放。</p>
            <div v-if="!a.mergeDuplicates.length" class="empty-sm">没有发现合并遗留重复</div>
            <div v-else class="candidate-list">
              <div v-for="v in a.mergeDuplicates" :key="v.video_id" class="candidate-row">
                <span class="title">{{ v.title || v.bvid }}</span>
                <span class="meta">P{{ v.page_number }} · 分析 {{ v.analysis_count }} · 总结 {{ v.summary_count }}</span>
              </div>
            </div>
          </div>

          <div v-else-if="activeSub === 'remediation'" class="panel">
            <RemediationPanel />
          </div>
        </template>
      </div>
    </div>

    <!-- 任务记录常驻区 -->
    <div class="panel jobs-panel">
      <h3>任务记录（{{ a.jobs.length }} 条）</h3>
      <div v-if="!a.jobs.length" class="empty-sm">暂无任务</div>
      <div v-else class="job-list">
        <div v-for="j in a.jobs.slice(0, 20)" :key="j.id" class="job-row">
          <span class="job-id">{{ String(j.id).slice(0, 8) }}…</span>
          <span class="job-type">{{ j.type }}</span>
          <span :class="['status-pill', jobStatusClass(j.status)]">{{ j.status }}</span>
          <span class="job-target">{{ j.video_title || j.target_bvid || '-' }}</span>
          <span class="date">{{ formatDate(j.created_at) }}</span>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.settings {
  padding: 20px 0 60px;
}
.settings-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  margin-bottom: 16px;
}
.settings h2 {
  margin: 0 0 6px;
}
.subhead {
  margin: 0;
  font-size: 0.8125rem;
  color: #9499a0;
}
.refresh-btn {
  padding: 7px 14px;
  border-radius: 8px;
  border: 1px solid #e3e5e7;
  background: #fff;
  font-size: 0.8125rem;
  color: #61666d;
  cursor: pointer;
}
.layout {
  display: grid;
  grid-template-columns: 180px 1fr;
  gap: 20px;
  align-items: start;
}
.domain-sidebar {
  display: flex;
  flex-direction: column;
  gap: 4px;
  background: #fff;
  border: 1px solid #e3e5e7;
  border-radius: 10px;
  padding: 10px;
  position: sticky;
  top: 76px;
}
.domain-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  border-radius: 8px;
  border: none;
  background: none;
  text-align: left;
  font-size: 0.875rem;
  color: #61666d;
  cursor: pointer;
}
.domain-item:hover {
  background: #f6f7f8;
}
.domain-item.on {
  background: #fff5f7;
  color: #e85d86;
  font-weight: 600;
}
.domain-item .icon {
  font-size: 1.0rem;
}
.main {
  min-width: 0;
}
.subtabs {
  display: flex;
  gap: 4px;
  border-bottom: 2px solid #e3e5e7;
  margin-bottom: 16px;
}
.subtab {
  padding: 10px 16px;
  border: none;
  background: none;
  font-size: 0.875rem;
  color: #61666d;
  cursor: pointer;
  border-bottom: 2px solid transparent;
  margin-bottom: -2px;
}
.subtab:hover {
  color: #18191c;
}
.subtab.on {
  color: #fb7299;
  border-bottom-color: #fb7299;
  font-weight: 600;
}
.panel {
  background: #fff;
  border: 1px solid #e3e5e7;
  border-radius: 10px;
  padding: 20px;
  margin-bottom: 16px;
}
.panel h3 {
  margin: 0 0 16px;
  font-size: 1.0rem;
}
.empty {
  padding: 24px 0;
  text-align: center;
  color: #9499a0;
}
.empty-sm {
  padding: 14px 0;
  text-align: center;
  color: #9499a0;
  font-size: 0.8125rem;
}
.err {
  color: #f85f4e;
}
.hint {
  font-size: 0.75rem;
  color: #9499a0;
  margin: 0 0 12px;
}
.mindset-editor {
  width: 100%;
  box-sizing: border-box;
  font-family: inherit;
  font-size: 0.8125rem;
  line-height: 1.7;
  color: #18191c;
  padding: 10px 12px;
  border: 1px solid #e3e5e7;
  border-radius: 8px;
  margin-bottom: 12px;
  resize: vertical;
}
.mindset-editor:focus {
  outline: none;
  border-color: #00aeec;
}
.mindset-msg {
  font-size: 0.75rem;
  color: #2f9e44;
}
.feature-switch {
  border: 1px solid #e3e5e7;
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 12px;
  background: #f9fafb;
}
.fs-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 0.8125rem;
  color: #18191c;
  cursor: pointer;
}
.fs-hint {
  font-size: 0.75rem;
  color: #9499a0;
  margin: 4px 0 0;
}
.section-actions {
  display: flex;
  gap: 8px;
  margin-bottom: 12px;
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
.btn.sm {
  padding: 5px 10px;
  font-size: 0.75rem;
}
.btn.primary {
  background: #fb7299;
  color: #fff;
  border-color: #fb7299;
}
.btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.candidate-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 360px;
  overflow: auto;
}
.candidate-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid #e3e5e7;
  border-radius: 6px;
  font-size: 0.8125rem;
}
.candidate-row input {
  cursor: pointer;
}
.candidate-row .title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.candidate-row .meta {
  color: #9499a0;
  font-size: 0.75rem;
}
.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.8125rem;
}
.data-table th,
.data-table td {
  text-align: left;
  padding: 9px 10px;
  border-bottom: 1px solid #e3e5e7;
}
.data-table th {
  color: #9499a0;
  font-weight: 500;
}
.batch-result-panel {
  margin-top: 20px;
  padding-top: 16px;
  border-top: 1px dashed #d7dade;
}
.batch-result-panel h4 {
  margin: 0 0 8px;
  font-size: 0.9375rem;
}
.batch-status {
  margin: 6px 0 10px;
  font-size: 0.875rem;
  font-weight: 600;
}
.batch-status.running {
  color: #2b6cb0;
}
.batch-status.done {
  color: #1f9d55;
}
.batch-status.err {
  color: #c53030;
}
.batch-result-table-wrap {
  margin-top: 10px;
  max-height: 420px;
  overflow: auto;
  border: 1px solid #e3e5e7;
  border-radius: 6px;
}
.batch-result-table .title {
  max-width: 260px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 0.75rem;
}
.issue-groups {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.issue-group h4 {
  margin: 0 0 10px;
  font-size: 0.875rem;
  color: #18191c;
}
.issue-group .count {
  color: #9499a0;
  font-weight: 400;
}
.issue-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.issue-row {
  border: 1px solid #e3e5e7;
  border-radius: 8px;
  padding: 12px;
  font-size: 0.8125rem;
}
.issue-row strong {
  display: block;
  margin-bottom: 4px;
  font-size: 0.875rem;
}
.issue-row p {
  margin: 0 0 4px;
  color: #61666d;
}
.issue-row .preview {
  color: #9499a0;
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.issue-row-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
}
.issue-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
}
.issue-row input[type='checkbox'] {
  margin-top: 3px;
  flex-shrink: 0;
}
.issue-row .issue-main {
  flex: 1;
  min-width: 0;
}
.issue-row.review-row {
  flex-direction: column;
  gap: 8px;
}
.review-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.content-issue-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin: 0 0 14px;
}
.content-issue-toolbar .meta {
  font-size: 0.75rem;
  color: #9499a0;
}
.issue-group-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
}
.issue-group-head h4 {
  margin: 0;
}
.config-block {
  margin-bottom: 20px;
}
.config-block h4 {
  margin: 0 0 10px;
  font-size: 0.875rem;
}
.config-block pre {
  background: #f6f7f8;
  padding: 12px;
  border-radius: 8px;
  font-size: 0.75rem;
  overflow: auto;
  max-height: 200px;
}
.job-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.job-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 10px;
  border: 1px solid #e3e5e7;
  border-radius: 6px;
  font-size: 0.8125rem;
}
.job-id {
  color: #9499a0;
}
.job-type {
  background: #f6f7f8;
  padding: 2px 6px;
  border-radius: 4px;
  font-size: 0.6875rem;
}
.status-pill {
  font-size: 0.6875rem;
  padding: 2px 6px;
  border-radius: 4px;
  background: #e3e5e7;
}
.status-pill.done {
  background: #d4edda;
  color: #2f9e44;
}
.status-pill.err {
  background: #fce8e6;
  color: #f85f4e;
}
.status-pill.running {
  background: #fff3cd;
  color: #f59f00;
}
.job-target {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.date {
  color: #9499a0;
}
.jobs-panel {
  margin-top: 8px;
}
@media (max-width: 760px) {
  .layout {
    grid-template-columns: 1fr;
  }
  .domain-sidebar {
    position: static;
    flex-direction: row;
    overflow: auto;
  }
  .domain-item {
    white-space: nowrap;
  }
}
.lab-panel {
  padding: 0;
  border: none;
  background: transparent;
}
.filter-input,
.filter-select {
  padding: 7px 10px;
  border: 1px solid #e3e5e7;
  border-radius: 8px;
  font-size: 0.8125rem;
  background: #fff;
  color: #18191c;
}
.filter-input {
  min-width: 140px;
}
.filter-select {
  min-width: 120px;
}
.row {
  display: flex;
  align-items: center;
}
.gap8 {
  gap: 8px;
}
.topup-input {
  width: 70px;
  padding: 5px 8px;
  border: 1px solid #e3e5e7;
  border-radius: 6px;
  font-size: 0.8125rem;
}
.concept-table input[type='checkbox'],
.concept-table input[type='radio'] {
  cursor: pointer;
}
.gap-video-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.gap-video-link {
  color: #2b6cb0;
  text-decoration: none;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 0.75rem;
  margin-right: 6px;
}
.gap-current {
  color: #9499a0;
  font-size: 0.75rem;
}
.gap-reason {
  max-width: 320px;
  color: #5a5f66;
  font-size: 0.75rem;
}

.gap-draft { margin: 16px 0; max-width: 480px; }
.gap-draft fieldset { display: grid; gap: 10px; border: 1px solid #dce5eb; border-radius: 8px; padding: 12px; }
.gap-draft label { display: grid; gap: 4px; }
.gap-draft .gap-check { display: flex; align-items: center; gap: 6px; }
</style>
