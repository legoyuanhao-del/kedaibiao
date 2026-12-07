// 概览页内容解析：从旧站 app_detail.js 迁移为纯函数

export function parseSummaryJson(value) {
  if (!value) return null
  if (typeof value === 'object') return value
  try {
    return JSON.parse(value)
  } catch {
    return null
  }
}

export function stripCodeFences(md) {
  const s = String(md || '').trim()
  const m = s.match(/^```[a-zA-Z]*\s*\n([\s\S]*?)\n```$/)
  return m ? m[1].trim() : s
}

export function overviewSummaryData(formalSummary) {
  const data = parseSummaryJson(formalSummary?.content_json)
  return data?.['标准总结'] || data || {}
}

export function overviewCleanLine(value) {
  return String(value || '')
    .replace(/^#{1,6}\s*/, '')
    .replace(/^\s*(?:[-*]\s*|\d+[.)、]\s*)/, '')
    .replace(/\*\*/g, '')
    .trim()
}

export function overviewLines(value, limit = 6) {
  if (Array.isArray(value)) {
    return value.flatMap((item) => overviewLines(item, limit)).slice(0, limit)
  }
  if (value && typeof value === 'object') {
    return Object.entries(value)
      .map(([key, val]) =>
        overviewCleanLine(`${key}：${typeof val === 'string' ? val : JSON.stringify(val)}`),
      )
      .filter(Boolean)
      .slice(0, limit)
  }
  return String(value || '')
    .split(/\r?\n|；|;/)
    .map(overviewCleanLine)
    .filter(Boolean)
    .slice(0, limit)
}

export function overviewFirstSentence(value) {
  const text = overviewCleanLine(String(value || '').replace(/\s+/g, ' '))
  return (text.split(/[。！？!?]/).find(Boolean) || text).slice(0, 150)
}

export function overviewQuickTheme(quickSummary) {
  const lines = overviewLines(quickSummary?.content_markdown || '', 8)
  return (
    lines.find(
      (line) =>
        !/^概要$|^章节$|^B站官方摘要$|^B站官方段落摘要$|^分析站模拟段落摘要$|^模拟B站段落摘要$/.test(line) &&
        !/\d{1,2}:\d{2}/.test(line),
    ) || ''
  )
}

export function overviewQuickChapters(quickSummary) {
  const lines = String(quickSummary?.content_markdown || '').split(/\r?\n/)
  const chapters = []
  lines.forEach((line) => {
    const raw = String(line || '').trim()
    const clean = overviewCleanLine(line)
    if (
      !clean ||
      /^概要$|^B站官方摘要$|^B站官方段落摘要$|^分析站模拟段落摘要$|^模拟B站段落摘要$|^章节$/.test(clean)
    )
      return
    if (/^[-*]\s+/.test(raw)) return
    if (/^(?:\d{1,2}:)?\d{1,2}:\d{2}/.test(clean) || /^#{1,4}\s+/.test(raw)) {
      chapters.push(clean)
    }
  })
  return chapters.slice(0, 6)
}

export function extractSectionLines(markdown, headingRe, limit = 6) {
  const lines = String(markdown || '').split(/\r?\n/)
  let inside = false
  const picked = []
  for (const line of lines) {
    const heading = line.match(/^\s*(#{1,6})\s+(.+)/)
    if (heading) {
      if (headingRe.test(heading[2])) {
        inside = true
        continue
      }
      if (inside && heading[1].length <= 2) break
    }
    if (inside) {
      const clean = overviewCleanLine(line)
      if (clean) picked.push(clean)
      if (picked.length >= limit) break
    }
  }
  return picked
}

export function overviewTranscriptLines(transcript) {
  const text = transcript?.content_text || ''
  return overviewLines(text, 6).map((line) => (line.length > 42 ? `${line.slice(0, 42)}…` : line))
}

export function overviewAnalysisTitles(analysis) {
  const md = stripCodeFences(analysis?.content_markdown || '')
  const lines = md.split(/\r?\n/)
  let complexStarted = false
  const picked = []
  lines.forEach((line) => {
    const clean = overviewCleanLine(line)
    if (/复杂分析|重点阐述|深度分析|核心分析/.test(clean)) complexStarted = true
    const heading = line.match(/^\s*#{2,4}\s+(.+)/)
    if (heading && (complexStarted || picked.length < 6)) {
      const title = overviewCleanLine(heading[1])
      if (title && !/复杂分析|重点阐述/.test(title)) picked.push(title)
    }
  })
  return picked.slice(0, 6)
}
