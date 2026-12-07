import { get, post, put, del } from './client.js'

// 用户管理
export function listUsers() {
  return get('/admin/users')
}

export function createUser(payload) {
  return post('/admin/users', payload)
}

export function updateCredits(userId, amount) {
  return post(`/admin/users/${userId}/credits`, { amount })
}

// 内容治理
export function listContentIssues() {
  return get('/admin/content-issues')
}

export function resolveReview(reviewId) {
  return post(`/admin/review-items/${reviewId}/resolve`)
}

export function setVideoTypeOverride(videoKey, videoType) {
  return post(`/admin/videos/${encodeURIComponent(videoKey)}/video-type-override`, { video_type: videoType })
}

export function deleteSummaries(payload) {
  return post('/admin/delete-summaries', payload)
}

export function deleteAnalyses(payload) {
  return post('/admin/delete-analyses', payload)
}

// 批量分析
// 批量重判（R1：blueprint §2.12.4，新增二级簇后批量重判待细分视频）
export function getBatchRejudgeCandidates(params) {
  return get('/admin/batch-rejudge/candidates', params)
}

export function runBatchRejudge(payload) {
  return post('/admin/batch-rejudge', payload)
}

// 分类缺口提案（R3）
export function listClassificationCandidates(params) {
  return get('/admin/classification-candidates', params)
}

export function rejectClassificationCandidate(candidateId, payload) {
  return post(`/admin/classification-candidates/${candidateId}/reject`, payload)
}

export function approveClassificationCandidate(candidateId, draft) {
  return post(`/admin/classification-candidates/${candidateId}/approve`, draft)
}

// 骨架「说不」：type_gap 观察聚合 / 多视频确认成候选（管理端）
export function listTypeGapObservations(params) {
  return get('/admin/type-gap-observations', params)
}

export function dismissTypeGapObservation(observationId, payload) {
  return post(`/admin/type-gap-observations/${observationId}/dismiss`, payload || {})
}

export function confirmTypeGapCandidate(payload) {
  return post('/admin/type-gap-observations/confirm', payload)
}

export function listTypeGapCandidates(params) {
  return get('/admin/type-gap-candidates', params)
}

export function reviewTypeGapCandidate(candidateId, payload) {
  return post(`/admin/type-gap-candidates/${candidateId}/review`, payload)
}

// B3：批量切换已验收类型正式版
// B3：批量切换已验收类型正式版
export function switchOfficialAnalyses(payload) {
  return post('/admin/analyses/switch-official', payload)
}
export function getBatchAnalyzeCandidates(params) {
  return get('/admin/batch-analyze/candidates', params)
}

export function runBatchAnalyze(payload) {
  return post('/admin/batch-analyze', payload)
}

// 合并遗留查重
export function getMergeDuplicates() {
  return get('/admin/merge-duplicates')
}

// 对比台（bench）
export function listCompareRuns() {
  return get('/admin/compare/runs')
}

export function getCompareRun(runId) {
  return get(`/admin/compare/runs/${runId}`)
}

export function createCompareRun(payload) {
  return post('/admin/compare/runs', payload)
}

export function annotateCompareRun(runId, payload) {
  return post(`/admin/compare/runs/${runId}/annotations`, payload)
}

export function listCompareDrafts() {
  return get('/admin/compare/drafts')
}

export function promoteCompareDraft(draftId) {
  return post(`/admin/compare/drafts/${draftId}/promote`)
}

export function deleteCompareDraft(draftId) {
  return del(`/admin/compare/drafts/${draftId}`)
}

// 存量补救
export function scanBackfill(payload) {
  return post('/admin/backfill/scan', payload)
}

export function runBackfill(payload) {
  return post('/admin/backfill/run', payload)
}

export function pauseBackfill() {
  return post('/admin/backfill/pause')
}

export function getBackfillStatus() {
  return get('/admin/backfill/status')
}

// 子分类自动分类
export function listSubCategoryUnclassified() {
  return get('/admin/sub-category-unclassified')
}

export function generateSubCategory(parent) {
  return post(`/admin/sub-category-unclassified/${encodeURIComponent(parent)}/generate`)
}

export function listSubCategoryDrafts() {
  return get('/admin/sub-category-drafts')
}

export function promoteSubCategoryDraft(draftId) {
  return post(`/admin/sub-category-drafts/${encodeURIComponent(draftId)}/promote`)
}

export function deleteSubCategoryDraft(draftId) {
  return del(`/admin/sub-category-drafts/${encodeURIComponent(draftId)}`)
}
