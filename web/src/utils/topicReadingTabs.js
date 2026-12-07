// 沿675既有资格：明确current，发布为published或真实NULL；缺字段不能猜成当前。
// 不增加正文长度或结构完成门，较新试验/失败记录不能取代当前正式版。
export function currentOfficialAnalysis(analyses = []) {
  return analyses.filter(a => Number(a?.is_official) === 1
    && a.version_status === 'current'
    && (a.publication_status === null || a.publication_status === 'published'))
    .sort((a, b) => Number(b.id) - Number(a.id))[0] || null
}

export function officialTopicLabel(source) {
  return source?.video_type || source?.template_name || '官方专题解读'
}

export function preserveReadingIndex(tabs, previous, selectedIndex) {
  const selected = previous?.[selectedIndex]
  if (!selected || selectedIndex === 0) return 0
  const index = tabs.findIndex(tab => tab.kind === selected.kind && tab.source?.id === selected.source?.id)
  return index >= 0 ? index : 0
}

export const MOBILE_READING_TABS = ['points', 'quick', 'transcript', 'formal', 'analysis', 'motion']

export function mobileReadingTab(tab) {
  return MOBILE_READING_TABS.includes(tab) ? tab : 'points'
}

// 这是展示范围，后端身份/原料/计费校验仍是最终授权。
export function canOfferMissingAnalysis({ loggedIn, hasContent, running, blocked, hasInput }) {
  return Boolean(loggedIn && !hasContent && !running && !blocked && hasInput)
}
