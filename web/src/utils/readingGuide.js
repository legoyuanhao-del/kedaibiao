import { overviewSummaryData, parseSummaryJson } from './overview.js'

// 只在当前正文和当前字幕可以核对时显示链接。时间永远取自字幕。
function locateQuotes(segments) {
  let source = ''
  const ranges = []
  for (const seg of segments) {
    const text = String(seg?.text ?? seg?.content ?? '').replace(/\s/g, '')
    if (!text) continue
    ranges.push({ offset: source.length, start: seg.start ?? seg.from })
    source += text
  }
  return quote => {
    if (typeof quote !== 'string' || quote.length < 6 || quote.length > 48) return null
    const offset = source.indexOf(quote)
    if (offset < 0 || source.lastIndexOf(quote) !== offset) return null
    const value = ranges.findLast(item => item.offset <= offset)?.start
    return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null
  }
}

export function readingGuide(summary, transcript, merged = false) {
  const data = overviewSummaryData(summary)
  const guide = data?.reading_guide
  const md = String(summary?.content_markdown || '').trim()
  if (!Array.isArray(guide?.titles) || !md.startsWith('## ') || /^\s*(?:```|~~~)/m.test(md)) return null
  if (['主题','视频结构','逻辑来源','核心论点'].some(k => typeof data[k] !== 'string' || !data[k].trim())) return null
  const headings = [...md.matchAll(/^##[ \t]+([^\r\n]+)/gm)]
  if (!headings.length || headings.length !== guide.titles.length ||
      headings.some((h,i) => h[1].trim() !== guide.titles[i])) return null
  const segments = parseSummaryJson(transcript?.segments_json)
  const changed = transcript?.content_hash && summary.source_transcript_hash &&
    transcript.content_hash !== summary.source_transcript_hash
  const locate = locateQuotes(!changed && !merged && Array.isArray(segments) ? segments : [])
  const sections = headings.map((h,i) => {
    const quotes = guide.sources?.[i]
    const times = Array.isArray(quotes) ? quotes.slice(0,3).map(locate).filter(Number.isFinite) : []
    return { title: h[1].trim(), body: md.slice(h.index + h[0].length, headings[i+1]?.index).trim(),
      times: [...new Set(times)].sort((a,b) => a-b) }
  })
  if (sections.some(s => !s.body)) return null
  const split = (key, sep) => data[key].split(sep).map(x => x.trim()).filter(Boolean)
  const labels = split('视频结构', '→')
  const lines = split('核心论点', /\r?\n/)
  const structure = labels.map((text, i) => ({ text,
    time: guide.structure?.length === labels.length ? locate(guide.structure[i]) : null }))
  const claims = lines.map((text, i) => {
    const target = guide.claims?.length === lines.length ? guide.claims[i] : null
    return { text, target: Number.isInteger(target) && sections[target] ? target : null }
  })
  return { theme: data.主题, logic: data.逻辑来源, structure, claims, sections }
}
