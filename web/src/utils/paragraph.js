import { formatTimestamp } from './format.js'

function parseSummaryTranscriptSegments(transcript) {
  if (!transcript?.segments_json) return []
  let raw = []
  try {
    raw = typeof transcript.segments_json === 'string' ? JSON.parse(transcript.segments_json) : transcript.segments_json
  } catch (_e) {
    raw = []
  }
  if (!Array.isArray(raw)) return []
  return raw
    .map((item) => ({
      start: Number(item.start ?? item.from ?? 0) || 0,
      text: String(item.text || item.content || '').trim(),
    }))
    .filter((item) => item.text)
}

function summaryMatchGrams(text) {
  const cleaned = String(text || '')
    .replace(/<[^>]+>|[*_`#>\[\](){}]/g, '')
    .replace(/^\s*(?:[-+]\s+|\d+[.)]\s+)/, '')
    .replace(/[\s\p{P}\p{S}]+/gu, '')
    .toLowerCase()
  const ignored = new Set([
    '视频', '这个', '内容', '通过', '进行', '可以', '一个', '以及', '主要', '问题', '分析', '核心', '总结', '认为', '指出',
  ])
  const grams = new Set()
  for (let index = 0; index < cleaned.length - 1; index++) {
    const gram = cleaned.slice(index, index + 2)
    if (!ignored.has(gram) && !/^\d+$/.test(gram)) grams.add(gram)
  }
  return grams
}

function buildSummaryTranscriptWindows(segments) {
  return segments.map((item, startIndex) => {
    const windowText = []
    for (let offset = 0; startIndex + offset < segments.length && offset < 24; offset++) {
      const segment = segments[startIndex + offset]
      if (segment.start - item.start > 75) break
      windowText.push(segment.text)
    }
    return { start: item.start, grams: summaryMatchGrams(windowText.join('')) }
  })
}

function findSummaryTimestamp(text, windows) {
  const queryGrams = summaryMatchGrams(text)
  if (queryGrams.size < 3 || !windows.length) return null
  let best = null
  windows.forEach((window) => {
    let hits = 0
    queryGrams.forEach((gram) => {
      if (window.grams.has(gram)) hits++
    })
    const score = hits / queryGrams.size
    if (!best || score > best.score) best = { start: window.start, hits, score }
  })
  if (!best || best.hits < 3 || best.score < 0.08) return null
  return best.start
}

export function addSystemSummaryTimestamps(markdown, transcript) {
  const segments = parseSummaryTranscriptSegments(transcript)
  if (!segments.length) return String(markdown || '')
  const windows = buildSummaryTranscriptWindows(segments)
  let added = 0
  const timestampPattern = /(?:^|[^\d])(?:\d{1,2}:)?\d{1,2}:\d{2}(?=\s|[：:]|$)/
  const lines = String(markdown || '')
    .split(/\r?\n/)
    .map((line) => {
      const trimmed = line.trim()
      if (!trimmed || /^#{1,6}\s/.test(trimmed) || /^\*\*[^*]+\*\*[：:]?\s*$/.test(trimmed) || timestampPattern.test(trimmed)) {
        return line
      }
      const plainText = trimmed.replace(/^\s*(?:[-+]\s+|\d+[.)]\s+)/, '')
      if (plainText.length < 12) return line
      const seconds = findSummaryTimestamp(plainText, windows)
      if (seconds === null) return line
      added++
      const marker = `约 ${formatTimestamp(seconds)} · `
      const ordered = line.match(/^(\s*\d+[.)]\s+)(.*)$/)
      if (ordered) return `${ordered[1]}${marker}${ordered[2]}`
      const unordered = line.match(/^(\s*[-+]\s+)(.*)$/)
      if (unordered) return `${unordered[1]}${marker}${unordered[2]}`
      return `${marker}${line}`
    })
  if (!added) return String(markdown || '')
  return `> 时间定位由系统根据字幕内容自动匹配，仅用于快速跳转。\n\n${lines.join('\n')}`
}

export function normalizeParagraphSummaryTitle(markdown, quickSummary) {
  const isOfficial = quickSummary?.model_provider === 'bilibili-official'
  const title = isOfficial ? 'B站官方段落摘要' : '模拟B站段落摘要'
  const content = String(markdown || '')
  if (/^#\s*(?:B站官方摘要|B站官方段落摘要|分析站模拟段落摘要|模拟B站段落摘要)\s*$/m.test(content)) {
    return content.replace(/^#\s*(?:B站官方摘要|B站官方段落摘要|分析站模拟段落摘要|模拟B站段落摘要)\s*$/m, '# ' + title)
  }
  return '# ' + title + '\n\n' + content
}

function _shiftTimestampText(text, offsetSec) {
  // 兼容两种格式：有秒（H:MM:SS）或 无秒（MM:SS）。
  const tsRe = /(?<!\d)(\d{1,2}):(\d{2})(?::(\d{2}))?(?!\d)/g
  return text.replace(tsRe, (match, a, b, c) => {
    let total
    if (c !== undefined) {
      // H:MM:SS
      total = parseInt(a, 10) * 3600 + parseInt(b, 10) * 60 + parseInt(c, 10)
    } else {
      // MM:SS
      total = parseInt(a, 10) * 60 + parseInt(b, 10)
    }
    return formatTimestamp(total + offsetSec)
  })
}

export function normalizeMergedQuickSummary(markdown, mergeMap) {
  if (!markdown || !mergeMap?.length) return markdown || ''
  // 后端 merge_commit 已平移并加了 `## 原 P{n}（... 起）` 标题，不再重复处理
  if (/##\s+原\s+P\d+/.test(markdown)) return markdown

  // 旧数据未平移时，按重复出现的段落摘要标题拆成源分P 块，再逐块加时偏移
  const headingCandidates = [
    '# B站官方摘要',
    '# 分析站模拟段落摘要',
    '# 模拟B站段落摘要',
    '# B站官方段落摘要',
  ]
  let splitHeading = ''
  for (const h of headingCandidates) {
    const regex = new RegExp('^' + h.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '\\s*$', 'gm')
    if ((markdown.match(regex) || []).length > 1) {
      splitHeading = h
      break
    }
  }
  if (!splitHeading) return markdown

  const splitRe = new RegExp('(?=^' + splitHeading.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '\\s*$)', 'gm')
  const blocks = markdown
    .split(splitRe)
    .map((s) => s.trim())
    .filter(Boolean)
    // 7A：合并 markdown 首行可能是说明行（“本主题单元由原分P 合成…”，不是标题），
    // 会让拆块数比 mergeMap 多 1 → 旧数据兼容层直接 return 不平移（实测倒流根因之一）。
    // 只保留以段落摘要标题开头的块，再与 mergeMap 对齐。
    .filter((block) => new RegExp('^' + splitHeading.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '\\s*$', 'm').test(block))
  if (blocks.length !== mergeMap.length) return markdown

  return blocks
    .map((block, idx) => {
      const offset = Number(mergeMap[idx]?.time_offset_sec || 0)
      if (!offset) return block
      return _shiftTimestampText(block, offset)
    })
    .join('\n\n')
}
