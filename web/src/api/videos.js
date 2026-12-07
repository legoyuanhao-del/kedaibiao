import { get, post, put, del } from './client.js'

export function getDashboard() {
  return get('/dashboard')
}

export function listVideos(params) {
  return get('/videos', params)
}

export function getVideo(videoKey) {
  return get(`/videos/${videoKey}`)
}

export function getVideoByBvid(bvid, page) {
  if (page !== undefined && (!/^[1-9]\d*$/.test(String(page)) || Array.isArray(page))) {
    return Promise.reject(new Error('无效的分P编号'))
  }
  return get(`/videos/by-bvid/${bvid}/detail`, page !== undefined ? { p: page } : undefined)
}

// 18B/E5-3：管理员只读版本链（当前正式版 + 系统历史版本 + 用户自制/其它）
export function getOfficialVersionChain(videoKey) {
  return get(`/videos/${videoKey}/official-version-chain`)
}

// 新旧对比页（PRD v7 §3.4）——18B/E5-3 起仅管理员可用
// 全部 analyses 版本（含非官方槽位）
export function getAnalysisVersions(videoKey) {
  return get(`/videos/${videoKey}/analysis-versions`)
}

export function getSubCategories(videoType) {
  return get('/videos/sub-categories', { video_type: videoType })
}

export function checkVideoExists(bvid) {
  return post('/videos/exists', { bvid })
}

export function captureVideo(payload) {
  return post('/videos/capture', payload)
}

export function saveTranscript(payload) {
  return post('/videos/transcript', payload)
}

export function summarizeVideo(payload) {
  return post('/videos/summary', payload)
}

export function saveVideo(payload) {
  return post('/videos/save', payload)
}

export function saveVideoAsync(payload) {
  return post('/videos/save-async', payload)
}

export function generateAsync(videoKey, artifact, force = false) {
  return post(`/videos/${videoKey}/generate-async/${artifact}?force=${force ? 'true' : 'false'}`)
}

// U12/J13：详情页只触发一条后端前向链，不能由前端把旧 job 串起来。
export function startStandardizeAnalysisChain(videoKey, quoteKey) {
  return post(`/videos/${videoKey}/analysis-chain/standardize-async`, { quote_key: quoteKey })
}

export function startTypedAnalysisChain(videoKey, quoteKey) {
  return post(`/videos/${videoKey}/analysis-chain/typed-async`, { quote_key: quoteKey })
}

export function getAnalysisChainQuote(videoId, scope = 'both') {
  return get(`/videos/${videoId}/analysis-chain/quote`, { scope })
}

export function getAnalysisChainStatus(videoKey) {
  return get(`/videos/${videoKey}/analysis-chain`)
}

export function reanalyzeVideo(videoKey) {
  return post(`/videos/${videoKey}/reanalyze-async`)
}

// 一键重判：清空旧判定状态(含 not_recommended/pending) → 走依赖链重判(含反抽兜底)。
// 与 reanalyze 的区别：reanalyze 不清 not_recommended 会被判定跳过；rejudge 先清后判，能救误判视频。
export function rejudgeVideo(videoKey) {
  return post(`/admin/videos/${videoKey}/rejudge`)
}

export function deleteVideo(videoKey) {
  return del(`/videos/${videoKey}`)
}

export function getVideoVersions(videoKey, kind) {
  return get(`/videos/${videoKey}/versions`, { kind })
}

export function setDefaultVersion(videoKey, payload) {
  return post(`/videos/${videoKey}/set-default-version`, payload)
}

export function deleteAnalysisData(videoKey) {
  return del(`/admin/videos/${videoKey}/analysis-data`)
}

export function setVideoSubCategory(videoKey, subCategory) {
  return put(`/admin/videos/${videoKey}/sub-category`, { sub_category: subCategory })
}

export function resetVideoSubCategory(videoKey) {
  return post(`/admin/videos/${videoKey}/reset-sub-category`)
}

export function generateOfficialPromptAsync(videoKey, replaceExisting = false) {
  return post(`/admin/videos/${videoKey}/generate-official-prompt-async?replace_existing=${replaceExisting ? 'true' : 'false'}`)
}

export function declineMerge(bvid) {
  return post('/merge/decline', { bvid })
}

export function suggestMerge(bvid, pageNumbers) {
  return post('/merge/suggest', { bvid, page_numbers: pageNumbers })
}

export function commitMerge(bvid, topics, unselectedAction = null) {
  // 18A：未纳入主题单元的分P 必须显式给归宿（discard），服务端强制校验
  return post('/merge/commit', { bvid, topics, unselected_action: unselectedAction })
}

// 9A 用户自制分析
// 段落总结：服务端已有内容时返回 existing，绝不覆盖；无内容时才按字幕生成。
export function generateParagraphSummary(videoKey) {
  return post(`/videos/${videoKey}/paragraph-summary`)
}

export function getParagraphSummaryQuote(videoKey) {
  return get('/videos/' + videoKey + '/paragraph-summary/quote')
}

export function startParagraphSummary(videoKey, quoteKey) {
  return post('/videos/' + videoKey + '/paragraph-summary-async', { quote_key: quoteKey })
}

// J21：已有用户分析只重抽审核草稿；不重新生成整篇分析，也不调用候选补充接口。
// 11A ③ 人工翻案：admin 推翻非知识判定并触发真实重判（走完整依赖链，不是只改状态字段）
export function overrideNonKnowledge(videoKey, note = '') {
  return post(`/admin/videos/${videoKey}/override-non-knowledge`, { note })
}
