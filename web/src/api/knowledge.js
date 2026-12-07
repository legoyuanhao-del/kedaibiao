import { get, post } from './client.js'

export function suggestMerge(payload) {
  return post('/merge/suggest', payload)
}

export function commitMerge(payload) {
  return post('/merge/commit', payload)
}

export function declineMerge(bvid) {
  return post('/merge/decline', { bvid })
}

// ===== 知识体系 v2（新分类读取，功能开关 knowledge_v2_read 门控） =====

export function getCreatorDomainProjection(creatorKey) {
  return get(`/knowledge/creators/${creatorKey}/domain-projection`)
}

export function getCreatorDomainFilterOptions(creatorKey) {
  return get(`/knowledge/creators/${creatorKey}/filter-options`)
}

export function getCreatorClassificationMap(creatorKey) {
  return get(`/knowledge/creators/${creatorKey}/classification-map`)
}

// 试运行中的“领域 + 分析类型”分类。页面仅并列展示，不替代既有视频分类标签。
export function getVideoClassification(videoKey) {
  return get(`/knowledge/videos/${encodeURIComponent(videoKey)}/classification`)
}

// 知识地图数据：有视频的学科节点（含聚合视频数/坐标）+ 现行分析类型
export function getMapStats() {
  return get('/knowledge/taxonomy/map-stats')
}

export function lockCreatorDomain(creatorKey, reason) {
  return post(`/admin/knowledge/creators/${creatorKey}/domain-lock`, { reason })
}

export function unlockCreatorDomain(creatorKey) {
  return post(`/admin/knowledge/creators/${creatorKey}/domain-unlock`)
}

// P2 骨架打磨工作台：读某篇新版分析实际保存下来的 Prompt 组合与成品。
export function getSkeletonWorkbenchVideo(videoKey, analysisId = null) {
  const params = analysisId ? { analysis_id: analysisId } : undefined
  return get(`/admin/knowledge/videos/${videoKey}/skeleton-workbench`, params)
}
