import { parseSummaryJson } from './overview.js'

// 仅桌面展示整理，保留保存的原文；只剥开头通用标题，正文与真实章节不动。
export function stripParagraphLead(markdown) {
  const raw = String(markdown || '')
  const notice = raw.match(/^> 时间定位由系统[^\n]*\n\s*/)?.[0] || ''
  const body = raw.slice(notice.length).replace(/^(?:\s*#{1,6}\s*(?:分段概要|B站官方摘要|B站官方段落摘要|分析站模拟段落摘要|模拟B站段落摘要|站内整理(?:段落摘要)?|段落总结|概要|摘要)\s*#*\s*(?:\n|$))+/, '').trim()
  return notice + body
}
export function paragraphOrigin(source, markdown, fallback = '已保存内容', contentJson = null) {
  if (source === 'bilibili' || source === 'bilibili-official') {
    const saved = parseSummaryJson(contentJson)
    const officialSource = ['bilibili-official', 'bilibili-official-browser', 'page-hook-response'].includes(saved?.source)
    if (officialSource && saved?.raw?.model_result) return 'B站官方'
  }
  if (/(?:分析站模拟段落摘要|模拟B站段落摘要|站内模拟段落摘要)/.test(String(markdown || ''))) return '站内整理/模拟段落摘要'
  if (source === 'bilibili' || source === 'bilibili-official') return 'B站官方'
  if (source === 'project') return '站内整理'
  return fallback
}
export function legacyParagraphDisplay(markdown, provider) {
  return `# 分段概要\n\n来源：${paragraphOrigin(provider, markdown, '站内整理')}\n\n${stripParagraphLead(markdown)}`
}

export function extractParagraphOverview(markdown) {
  const lines = String(markdown || '').split(/\r?\n/)
  let start = -1
  let level = 0
  let fence = ''
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index]
    const fenced = line.match(/^\s*(`{3,}|~{3,})/)
    if (fenced) {
      if (!fence) fence = fenced[1][0]
      else if (fence === fenced[1][0]) fence = ''
      continue
    }
    if (fence) continue
    const atx = line.match(/^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/)
    const setext = index + 1 < lines.length && /^\s*(?:=+|-+)\s*$/.test(lines[index + 1]) && line.trim()
    const heading = atx ? { level: atx[1].length, text: atx[2], next: index + 1 }
      : setext ? { level: lines[index + 1].trim()[0] === '=' ? 1 : 2, text: line.trim(), next: index + 2 } : null
    if (!heading) continue
    if (start >= 0 && heading.level <= level) return lines.slice(start, index).join('\n').trim()
    const title = heading.text.replace(/[*_`]/g, '').trim()
    if (start < 0 && /^(?:总体)?(?:概要|摘要)(?:\s*[（(].*[）)])?$/.test(title)) {
      start = heading.next
      level = heading.level
      index = heading.next - 1
    }
  }
  return start >= 0 ? lines.slice(start).join('\n').trim() : ''
}

export function desktopParagraphOverview(paragraph, original, outlineSummary) {
  if (!paragraph?.outline?.length) return stripParagraphLead(original)
  const overview = paragraph.overview
  const sameRecord = overview?.id != null && overview.id === paragraph.outline_summary?.id
  if (!sameRecord && original !== outlineSummary) return stripParagraphLead(original)

  // 同一份保存记录已用结构化时间轴展示。总体摘要只取实际的概要文字。
  const parsed = parseSummaryJson(overview?.content_json)
  const summary = [parsed?.summary, parsed?.raw?.model_result?.summary]
    .find((value) => typeof value === 'string' && value.trim())
  return summary?.trim() || extractParagraphOverview(original)
}
