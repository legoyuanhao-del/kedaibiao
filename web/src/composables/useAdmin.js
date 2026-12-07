import { reactive, ref, computed, watch } from 'vue'
import {
  listContentIssues,
  resolveReview,
  setVideoTypeOverride,
  deleteSummaries,
  deleteAnalyses,
  listUsers,
  createUser,
  updateCredits,
  getBatchAnalyzeCandidates,
  getMergeDuplicates,
  runBatchAnalyze,
  getBatchRejudgeCandidates,
  runBatchRejudge,
  listClassificationCandidates,
  rejectClassificationCandidate,
  approveClassificationCandidate,
  listTypeGapObservations,
  dismissTypeGapObservation,
  confirmTypeGapCandidate,
  listTypeGapCandidates,
  reviewTypeGapCandidate,
  switchOfficialAnalyses,
} from '@/api/admin.js'
import { reclassifyCreator } from '@/api/creators.js'
import { getLlmConfig, getPublicConfig, getSystemPrompts, updateLlmConfig, updateSystemPrompts } from '@/api/config.js'
import { listPromptTemplates, updatePromptTemplate, setDefaultTemplate } from '@/api/promptTemplates.js'
import { listJobs, getJob } from '@/api/jobs.js'
import { listCreators, updateCreatorTypePreference } from '@/api/creators.js'

export function useAdmin() {
  const loading = ref(false)
  const error = ref('')
  const activeTab = ref('content')

  const contentIssues = ref(null)
  const users = ref([])
  const llmConfig = ref(null)
  const publicConfig = ref(null)
  const systemPrompts = ref(null)
  const templates = ref([])
  const jobs = ref([])
  const batchCandidates = ref([])
  const batchCreators = ref([])
  const batchVideoType = ref('')
  const batchCreatorId = ref('')
  const creators = ref([])
  const creatorSearch = ref('')
  const mergeDuplicates = ref([])
  const selectedBatchIds = ref(new Set())
  const batchRunning = ref(false)
  // 批量结果展示（B1）：提交后轮询批次 job，逐条展示结果
  const batchJobId = ref('')
  const batchJobStatus = ref('')       // queued/running/succeeded/failed
  const batchSummary = ref(null)       // {total, done_count, completed_count, failed_count, batch_status}
  const batchResults = ref([])         // 逐条结果
  const batchRequestedIds = ref([])    // 本次提交的完整 video_id 列表（用于计算未处理项）
  let batchPollTimer = null

  async function loadContentIssues() {
    try {
      contentIssues.value = await listContentIssues()
    } catch (e) {
      console.error(e)
      contentIssues.value = null
    }
  }

  async function resolve(id) {
    await resolveReview(id)
    await loadContentIssues()
  }

  async function overrideVideoType(videoKey, videoType) {
    const res = await setVideoTypeOverride(videoKey, videoType)
    await loadContentIssues()
    return res
  }

  async function removeSummaries(summaryIds) {
    if (!summaryIds?.length) return { deleted_count: 0 }
    const res = await deleteSummaries({ summary_ids: summaryIds })
    await loadContentIssues()
    return res
  }

  async function removeAnalyses(analysisIds) {
    if (!analysisIds?.length) return { deleted_count: 0 }
    const res = await deleteAnalyses({ analysis_ids: analysisIds })
    await loadContentIssues()
    return res
  }

  async function reclassifyCreatorById(creatorId) {
    const res = await reclassifyCreator(creatorId)
    await loadContentIssues()
    return res
  }

  async function loadUsers() {
    try {
      users.value = await listUsers()
    } catch (e) {
      users.value = []
    }
  }

  async function loadConfigs() {
    try {
      const [llm, pub, sys, tpl] = await Promise.all([
        getLlmConfig(),
        getPublicConfig(),
        getSystemPrompts(),
        listPromptTemplates(),
      ])
      llmConfig.value = llm
      publicConfig.value = pub
      systemPrompts.value = sys
      templates.value = tpl || []
    } catch (e) {
      console.error(e)
    }
  }

  async function saveLlmConfig(config) {
    await updateLlmConfig(config)
    await loadConfigs()
  }

  async function saveSystemPrompts(prompts) {
    await updateSystemPrompts(prompts)
    await loadConfigs()
  }

  async function savePromptTemplate(id, payload) {
    await updatePromptTemplate(id, payload)
    await loadConfigs()
  }

  async function setPromptDefault(id) {
    await setDefaultTemplate(id)
    await loadConfigs()
  }

  async function loadJobs() {
    try {
      jobs.value = await listJobs(50)
    } catch (e) {
      jobs.value = []
    }
  }

  async function loadBatchCandidates() {
    try {
      const params = {}
      if (batchVideoType.value) params.video_type = batchVideoType.value
      if (batchCreatorId.value) params.creator_id = batchCreatorId.value
      const data = await getBatchAnalyzeCandidates(params)
      batchCandidates.value = data.videos || []
      batchCreators.value = data.creators || []
    } catch (e) {
      batchCandidates.value = []
      batchCreators.value = []
    }
  }

  async function loadCreators() {
    try {
      creators.value = await listCreators({ limit: 200 })
    } catch (e) {
      creators.value = []
    }
  }

  async function setCreatorTypePreference(creatorId, videoType) {
    await updateCreatorTypePreference(creatorId, videoType)
    await loadCreators()
  }

  async function loadMergeDuplicates() {
    try {
      const data = await getMergeDuplicates()
      mergeDuplicates.value = data.items || []
    } catch (e) {
      mergeDuplicates.value = []
    }
  }

  function toggleBatch(id) {
    const s = selectedBatchIds.value
    if (s.has(id)) s.delete(id)
    else s.add(id)
  }

  function setBatchSelection(ids) {
    selectedBatchIds.value = new Set(ids)
  }

  async function submitBatch() {
    const ids = Array.from(selectedBatchIds.value)
    if (!ids.length) return
    batchRunning.value = true
    try {
      const res = await runBatchAnalyze({ video_ids: ids })
      if (res.job_id) {
        batchJobId.value = res.job_id
        batchRequestedIds.value = ids
        batchResults.value = []
        batchSummary.value = null
        startBatchPolling()
      }
      selectedBatchIds.value.clear()
    } catch (e) {
      console.error(e)
      throw e
    } finally {
      batchRunning.value = false
    }
  }

  function startBatchPolling() {
    stopBatchPolling()
    pollBatchJob()
    batchPollTimer = setInterval(pollBatchJob, 5000)
  }

  function stopBatchPolling() {
    if (batchPollTimer) {
      clearInterval(batchPollTimer)
      batchPollTimer = null
    }
  }

  async function pollBatchJob() {
    if (!batchJobId.value) return
    try {
      const job = await getJob(batchJobId.value)
      batchJobStatus.value = job.status || ''
      const r = job.result || {}
      if (r.batch_status) batchSummary.value = r
      if (Array.isArray(r.items) && r.items.length) batchResults.value = r.items
      if (['succeeded', 'failed'].includes(job.status)) {
        stopBatchPolling()
        loadBatchCandidates()
      }
    } catch (e) {
      // 服务可能正在重启；保留现有结果，等待下一轮轮询
      console.error('batch poll error', e)
    }
  }

  function batchIncompleteIds() {
    // 未完成 = 本次提交里：没有逐条结果（未处理）或结果不是 completed
    const doneIds = new Set(
      batchResults.value.filter((it) => it.status === 'completed').map((it) => it.video_id),
    )
    return batchRequestedIds.value.filter((id) => !doneIds.has(id))
  }

  async function retryIncomplete() {
    const ids = batchIncompleteIds()
    if (!ids.length) return
    selectedBatchIds.value = new Set(ids)
    try {
      await submitBatch()
    } catch (e) {
      alert('重试提交失败：' + e.message)
    }
  }

  // ---- R1/R2：批量重判（新增二级簇后重判待细分视频）----
  const rejudgeCandidates = ref([])
  const rejudgeCreators = ref([])
  const rejudgeVideoType = ref('')
  const rejudgeCreatorId = ref('')
  const rejudgePendingOnly = ref(true)   // 默认只筛待细分（depth==1）
  const rejudgeL1Name = ref('')          // K4：按一级学科过滤（待细分筛选）
  const rejudgeL1Options = ref([])       // 候选中出现过的一级学科名
  const rejudgeSelected = ref(new Set())
  const rejudgeRunning = ref(false)
  const rejudgeJobId = ref('')
  const rejudgeJobStatus = ref('')
  const rejudgeSummary = ref(null)
  const rejudgeResults = ref([])
  const rejudgeRequestedIds = ref([])
  let rejudgePollTimer = null

  async function loadRejudgeCandidates() {
    try {
      const params = { pending_subdivision: rejudgePendingOnly.value ? '1' : '' }
      if (rejudgeVideoType.value) params.video_type = rejudgeVideoType.value
      if (rejudgeCreatorId.value) params.creator_id = rejudgeCreatorId.value
      if (rejudgeL1Name.value) params.l1_name = rejudgeL1Name.value
      const data = await getBatchRejudgeCandidates(params)
      rejudgeCandidates.value = data.videos || []
      rejudgeCreators.value = data.creators || []
      // 一级学科下拉选项：后端按全部有一级分类的学科下发（含无待细分的），不受当前过滤影响
      rejudgeL1Options.value = (data.l1_options || []).slice()
    } catch (e) {
      rejudgeCandidates.value = []
      rejudgeCreators.value = []
    }
  }

  function toggleRejudge(id) {
    const s = rejudgeSelected.value
    if (s.has(id)) s.delete(id)
    else s.add(id)
  }

  function setRejudgeSelection(ids) {
    rejudgeSelected.value = new Set(ids)
  }

  async function submitRejudgeBatch() {
    const ids = Array.from(rejudgeSelected.value)
    if (!ids.length) return
    rejudgeRunning.value = true
    try {
      const res = await runBatchRejudge({ video_ids: ids })
      if (res.job_id) {
        rejudgeJobId.value = res.job_id
        rejudgeRequestedIds.value = ids
        rejudgeResults.value = []
        rejudgeSummary.value = null
        startRejudgePolling()
      }
      rejudgeSelected.value.clear()
    } catch (e) {
      console.error(e)
      throw e
    } finally {
      rejudgeRunning.value = false
    }
  }

  function startRejudgePolling() {
    stopRejudgePolling()
    pollRejudgeJob()
    rejudgePollTimer = setInterval(pollRejudgeJob, 4000)
  }

  function stopRejudgePolling() {
    if (rejudgePollTimer) {
      clearInterval(rejudgePollTimer)
      rejudgePollTimer = null
    }
  }

  async function pollRejudgeJob() {
    if (!rejudgeJobId.value) return
    try {
      const job = await getJob(rejudgeJobId.value)
      rejudgeJobStatus.value = job.status || ''
      const r = job.result || {}
      if (r.batch_status) rejudgeSummary.value = r
      if (Array.isArray(r.items) && r.items.length) rejudgeResults.value = r.items
      if (['succeeded', 'failed'].includes(job.status)) {
        stopRejudgePolling()
        loadRejudgeCandidates()
      }
    } catch (e) {
      console.error('rejudge poll error', e)
    }
  }

  function rejudgeIncompleteIds() {
    const doneIds = new Set(
      rejudgeResults.value.filter((it) => it.status === 'completed').map((it) => it.video_id),
    )
    return rejudgeRequestedIds.value.filter((id) => !doneIds.has(id))
  }

  async function retryRejudgeIncomplete() {
    const ids = rejudgeIncompleteIds()
    if (!ids.length) return
    rejudgeSelected.value = new Set(ids)
    try {
      await submitRejudgeBatch()
    } catch (e) {
      alert('重试提交失败：' + e.message)
    }
  }

  watch([rejudgeVideoType, rejudgeCreatorId, rejudgePendingOnly, rejudgeL1Name], () => {
    rejudgeSelected.value.clear()
    loadRejudgeCandidates()
  })

  // ---- R3：分类缺口提案池 ----
  const gapCandidates = ref([])

  async function loadGapCandidates() {
    try {
      const data = await listClassificationCandidates({ status: 'pending' })
      gapCandidates.value = data.items || []
    } catch (e) {
      gapCandidates.value = []
    }
  }

  async function rejectGapCandidate(candidateId, note) {
    await rejectClassificationCandidate(candidateId, { admin_note: note })
    await loadGapCandidates()
  }

  async function approveGapCandidate(candidateId, draft) {
    const res = await approveClassificationCandidate(candidateId, draft)
    await loadGapCandidates()
    return res
  }

  // ---- 骨架「说不」：type_gap 观察 + 已确认候选（管理端） ----
  const typeGapObservations = ref([])
  const typeGapCandidates = ref([])
  const typeGapMsg = ref('')
  const typeGapErr = ref('')

  async function loadTypeGapObservations(status = 'pending') {
    try {
      const data = await listTypeGapObservations({ status })
      typeGapObservations.value = data.items || []
    } catch (e) {
      typeGapObservations.value = []
      typeGapErr.value = '加载观察失败：' + e.message
    }
  }

  async function loadTypeGapCandidates(status = 'pending') {
    try {
      const data = await listTypeGapCandidates({ status })
      typeGapCandidates.value = data.items || []
    } catch (e) {
      typeGapCandidates.value = []
      typeGapErr.value = '加载候选失败：' + e.message
    }
  }

  async function confirmTypeGap(payload) {
    typeGapMsg.value = ''
    typeGapErr.value = ''
    const res = await confirmTypeGapCandidate(payload)
    await loadTypeGapObservations('pending')
    await loadTypeGapCandidates('pending')
    return res
  }

  async function dismissTypeGap(observationId, note = '') {
    typeGapMsg.value = ''
    typeGapErr.value = ''
    await dismissTypeGapObservation(observationId, { note })
    await loadTypeGapObservations('pending')
  }

  async function reviewTypeGap(candidateId, payload) {
    await reviewTypeGapCandidate(candidateId, payload)
    await loadTypeGapCandidates('pending')
  }

  // ---- B3：正式版切换（7 类已验收）----
  const switchOfficial = reactive({ running: false, message: '', error: '', items: [] })

  async function runSwitchOfficial(dryRun) {
    switchOfficial.running = true
    switchOfficial.message = ''
    switchOfficial.error = ''
    switchOfficial.items = []
    try {
      const res = await switchOfficialAnalyses({ dry_run: !!dryRun })
      switchOfficial.message = `${dryRun ? '预览' : '切换'}完成：${res.total_targets} 条目标，${res.switched} 条切换，${res.already} 条已是新版`
      switchOfficial.items = res.items || []
      return res
    } catch (e) {
      switchOfficial.error = '切换失败：' + e.message
      throw e
    } finally {
      switchOfficial.running = false
    }
  }

  watch([batchVideoType, batchCreatorId], () => {
    selectedBatchIds.value.clear()
    loadBatchCandidates()
  })

  async function loadAll() {
    loading.value = true
    error.value = ''
    try {
      await Promise.all([
        loadContentIssues(),
        loadUsers(),
        loadConfigs(),
        loadJobs(),
        loadBatchCandidates(),
        loadCreators(),
        loadMergeDuplicates(),
        loadRejudgeCandidates(),
        loadGapCandidates(),
        loadTypeGapObservations(),
        loadTypeGapCandidates(),
      ])
    } catch (e) {
      error.value = e.message
    } finally {
      loading.value = false
    }
  }

  async function createUserAccount(payload) {
    const res = await createUser(payload)
    await loadUsers()
    return res
  }

  async function topUpUser(userId, amount) {
    const res = await updateCredits(userId, amount)
    await loadUsers()
    return res
  }

  loadAll()

  return reactive({
    loading,
    error,
    activeTab,
    contentIssues,
    users,
    llmConfig,
    publicConfig,
    systemPrompts,
    templates,
    jobs,
    batchCandidates,
    batchCreators,
    batchVideoType,
    batchCreatorId,
    creators,
    creatorSearch,
    mergeDuplicates,
    selectedBatchIds,
    batchRunning,
    batchJobId,
    batchJobStatus,
    batchSummary,
    batchResults,
    batchRequestedIds,
    loadAll,
    setCreatorTypePreference,
    resolve,
    overrideVideoType,
    toggleBatch,
    setBatchSelection,
    submitBatch,
    batchIncompleteIds,
    retryIncomplete,
    rejudgeCandidates,
    rejudgeCreators,
    rejudgeVideoType,
    rejudgeCreatorId,
    rejudgePendingOnly,
    rejudgeL1Name,
    rejudgeL1Options,
    rejudgeSelected,
    rejudgeRunning,
    rejudgeJobId,
    rejudgeJobStatus,
    rejudgeSummary,
    rejudgeResults,
    rejudgeRequestedIds,
    loadRejudgeCandidates,
    toggleRejudge,
    setRejudgeSelection,
    submitRejudgeBatch,
    rejudgeIncompleteIds,
    retryRejudgeIncomplete,
    gapCandidates,
    loadGapCandidates,
    rejectGapCandidate,
    approveGapCandidate,
    typeGapObservations,
    typeGapCandidates,
    typeGapMsg,
    typeGapErr,
    loadTypeGapObservations,
    loadTypeGapCandidates,
    confirmTypeGap,
    dismissTypeGap,
    reviewTypeGap,
    switchOfficial,
    runSwitchOfficial,
    createUserAccount,
    topUpUser,
    saveLlmConfig,
    saveSystemPrompts,
    savePromptTemplate,
    setPromptDefault,
    removeSummaries,
    removeAnalyses,
    reclassifyCreatorById,
  })
}
