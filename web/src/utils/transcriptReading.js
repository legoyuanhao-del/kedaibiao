import { parseSummaryJson } from './overview.js'

export function transcriptTime(value) {
  if (typeof value === 'string') {
    const time = value.trim()
    if (/^\d+(?::[0-5]\d){1,2}(?:\.\d+)?$/.test(time)) {
      return time.split(':').reduce((seconds, piece) => seconds * 60 + Number(piece), 0)
    }
    if (time) value = Number(time)
  }
  return Number.isFinite(value) && value >= 0 ? value : null
}

export function readingChapters(...outlines) {
  for (const outline of outlines) {
    if (!Array.isArray(outline)) continue
    const chapters = outline.filter(chapter => chapter && (chapter.title || chapter.part_outline?.length))
      .map(chapter => ({ ...chapter, timestamp: transcriptTime(chapter.timestamp) }))
    if (chapters.length) return chapters
  }
  return []
}

export function storedReadingChapters(paragraph, quick) {
  const data = parseSummaryJson(quick?.content_json)
  return readingChapters(paragraph?.outline, data?.outline, data?.raw?.model_result?.outline)
}

export function groupTranscript(segments, chapters = [], parts = []) {
  const offsets = parts.map(part => transcriptTime(part.time_offset_sec))
  const partAt = time => time === null ? -1 : offsets.findLastIndex(offset => offset !== null && offset <= time)
  const chaptersByPart = new Map()
  for (const chapter of chapters) {
    if (chapter.timestamp === null) continue
    const part = partAt(chapter.timestamp)
    if (!chaptersByPart.has(part)) chaptersByPart.set(part, [])
    chaptersByPart.get(part).push(chapter)
  }
  for (const entries of chaptersByPart.values()) entries.sort((a, b) => a.timestamp - b.timestamp)

  const groups = []
  segments.forEach((segment, index) => {
    const text = segment?.text ?? segment?.content
    if (typeof text !== 'string' || !text.trim()) return
    const time = transcriptTime(segment.from ?? segment.start ?? segment.timestamp)
    const part = partAt(time)
    const sourceStart = transcriptTime(parts[part]?.src_from_sec) ?? 0
    const sourceTime = part < 0 ? time : time - offsets[part] + sourceStart
    const entries = chaptersByPart.get(part)
    // 首个分钟内已有正式章节时，片头零散原话跟随首章。保留真正的长序言和各分 P 的边界。
    const first = entries?.[0]
    const opening = first && first.timestamp - (offsets[part] ?? 0) < 60 ? first : undefined
    const chapter = time === null ? null : entries?.findLast(entry => entry.timestamp <= time) ?? opening
    const minute = sourceTime === null ? null : Math.floor(sourceTime / 60)
    let group = groups.at(-1)
    if (!group || group.part !== part || group.chapter !== chapter || (!chapter && group.minute !== minute)) {
      const start = chapter ? Math.min(chapter.timestamp, time) : time
      group = {
        id: index,
        title: chapter ? (chapter.title || '未命名章节') : minute === null ? '无时间标记的字幕' : `第 ${minute + 1} 分钟`,
        chapter,
        minute,
        part,
        partLabel: parts[part]?.page_number != null ? `原 P${parts[part].page_number}` : '',
        start,
        sourceStart: part < 0 ? start : start - offsets[part] + sourceStart,
        rows: [],
      }
      groups.push(group)
    }
    group.rows.push({ index, text, time, sourceTime })
  })
  return groups
}

export function transcriptOriginal(groups, text) {
  if (typeof text !== 'string' || !text.trim()) return ''
  const joined = groups.flatMap(group => group.rows.map(row => row.text)).join('\n')
  return joined === text ? '' : text
}

export function searchTranscript(groups, original, query) {
  const term = query.trim().toLowerCase()
  const visible = term ? groups.map(group => ({ ...group, rows: group.rows.filter(row => row.text.toLowerCase().includes(term)) }))
    .filter(group => group.rows.length) : groups
  const count = visible.reduce((total, group) => total + group.rows.length, 0)
  return {
    groups: visible,
    original: term ? original.split('\n').filter(line => line.toLowerCase().includes(term)).join('\n') : original,
    count,
    // 查询范围很大时只预览命中的章节和条数，打开章节再加载原话行。
    expand: Boolean(term && count <= 300),
  }
}
