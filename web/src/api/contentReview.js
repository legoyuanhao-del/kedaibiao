import { get, post } from './client.js'

// 内容核查提示（功能开关 prompt_v2_shadow 门控）
// 后端契约见 GET /api/knowledge/videos/{key}/review-items
export function getVideoReviewItems(videoKey) {
  return get(`/knowledge/videos/${encodeURIComponent(videoKey)}/review-items`)
}

// choice: 'A' 分析正确 / 'B' 原始材料正确 / 'C' 都不对，需管理员核查
export function voteReviewItem(videoKey, itemId, choice) {
  return post(`/knowledge/videos/${encodeURIComponent(videoKey)}/review-items/${itemId}/vote`, { choice })
}

// 管理员：内容核查待办
// status: 'open' | 'escalated' | 'resolved'
export function listAdminContentReview(status) {
  return get('/admin/content-review', status ? { status } : undefined)
}

// action: 'manual_edit' | 'rerun_model' | 'keep_analysis' | 'material_flagged' | 'closed'
export function resolveContentReviewItem(itemId, payload) {
  return post(`/admin/content-review/${itemId}/resolve`, payload)
}
