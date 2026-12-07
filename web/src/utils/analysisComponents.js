// 结构组件（structure.components）渲染计划构建。
// 权威字段定义见 docs/task-kimi-component-render.md §3–§6。
// 原则：coverage 替换优先——组件带合法 coverage（article-coverage-v1）时，隐藏其覆盖的正文范围，
// 在该位置只渲染组件（组件是这段正文的替身）。新版完整流水线中，可替换关系卡若没有
// coverage 会直接隐藏、保留完整正文，绝不再作为“插入不删正文”的复读卡；历史/backfill
// 检查页仍保留旧插入行为，以便核对识别结果。

import { componentReadingTitle } from './componentReadingTitle.js'
import { renderMarkdownLite } from '@/utils/analysisRender.js'
import { sha256Hex } from '@/utils/sha256.js'

// 从 analyses 行记录里取出可用的组件数组；不满足条件返回 null（调用方走旧渲染兜底）。
export function getStructureComponents(source) {
  const raw = source?.content_json
  if (!raw) return null
  let parsed = raw
  if (typeof raw === 'string') {
    try {
      parsed = JSON.parse(raw)
    } catch {
      return null
    }
  }
  const structure = parsed?.structure
  if (!structure || structure.status !== 'completed') return null
  const components = Array.isArray(structure.components)
    ? structure.components.filter((c) => c && typeof c === 'object')
    : []
  return components.length ? components : null
}

function getStructureInlineQuotes(source) {
  const raw = source?.content_json
  if (!raw) return []
  let parsed = raw
  if (typeof raw === 'string') {
    try { parsed = JSON.parse(raw) } catch { return [] }
  }
  const structure = parsed?.structure
  if (!structure || structure.status !== 'completed') return []
  return Array.isArray(structure.inline_quotes)
    ? structure.inline_quotes.filter((quote) => quote && typeof quote === 'object')
    : []
}

// 第二遍已把金句定位为原文的精确 offsets。这里只在正文片段中补受控 Markdown 标记，
// 不改 source，也不会影响 coverage 的原始坐标。
function decorateInlineQuotes(text, absoluteStart, quotes) {
  if (!quotes.length || !text) return text
  const absoluteEnd = absoluteStart + text.length
  const matches = quotes
    .filter((quote) => {
      const start = quote?.start_offset
      const end = quote?.end_offset
      const excerpt = quote?.excerpt
      return Number.isInteger(start) && Number.isInteger(end)
        && start >= absoluteStart && end <= absoluteEnd && end > start
        && text.slice(start - absoluteStart, end - absoluteStart) === excerpt
    })
    .sort((a, b) => b.start_offset - a.start_offset)
  let result = text
  for (const quote of matches) {
    const start = quote.start_offset - absoluteStart
    const end = quote.end_offset - absoluteStart
    result = `${result.slice(0, start)}==${result.slice(start, end)}==${result.slice(end)}`
  }
  return result
}

function structureMode(source) {
  const raw = source?.content_json
  let parsed = raw
  if (typeof raw === 'string') {
    try { parsed = JSON.parse(raw) } catch { return '' }
  }
  return String(parsed?.structure?.mode || '')
}

const COVERAGE_REPLACEABLE_TYPES = new Set([
  'causal_chain', 'timeline', 'process_steps', 'attribute_matrix', 'role_relation', 'paired_cards',
  'generic_progression', 'generic_parallel', 'generic_contrast', 'insight_card',
])

function hideUncoveredRelationInReading(source, component) {
  // 只收紧明确标记为完整两遍新版的数据；历史记录和 backfill 仍承担“识别检查”用途。
  // insight_card 是轻量强调卡，无 coverage 时仍应按 anchor 插入展示，而不是直接消失。
  return (
    structureMode(source) === 'full_pipeline'
    && COVERAGE_REPLACEABLE_TYPES.has(component?.type)
    && component?.type !== 'insight_card'
  )
}

// article_sha256 与当前正文不符 → 组件已过期，整批不渲染（任务书 §5 红线）。
// Web Crypto 不可用（无法校验）时放行：组件是增强，宁可挂载也不空白。
async function verifyArticleHash(markdown, components) {
  const hashes = components.map((c) => c?.anchor?.article_sha256).filter(Boolean)
  if (!hashes.length) return true
  const actual = await sha256Hex(markdown)
  if (!actual) return true
  return hashes.every((h) => h === actual)
}

const HEADING_LINE_RE = /^(#{1,6})\s+(.*?)\s*$/

// 行级扫描 markdown 标题，返回 [{ text, level, lineStart }]（char offset）。
function scanHeadings(md) {
  const headings = []
  let offset = 0
  let inCode = false
  for (const line of md.split('\n')) {
    const trimmed = line.trim()
    if (trimmed.startsWith('```')) inCode = !inCode
    if (!inCode) {
      const m = HEADING_LINE_RE.exec(trimmed)
      if (m) headings.push({ text: m[2].replace(/\s*#+\s*$/, '').trim(), level: m[1].length, lineStart: offset })
    }
    offset += line.length + 1
  }
  return headings
}

// excerpt 命中文本点后，挂载到该段落结束之后（下一个空行前）。
function paragraphEnd(md, pos) {
  const rest = md.slice(pos)
  const m = /\n[ \t]*\n/.exec(rest)
  return m ? pos + m.index : md.length
}

// 定位优先级：excerpt 精确点 → start/end_offset（需与 excerpt 逐字一致才采信）→ heading_path 章节末尾。
function resolveAnchorPosition(md, component, headings) {
  const anchor = component?.anchor
  if (!anchor || typeof anchor !== 'object') return null

  const excerpt = typeof anchor.excerpt === 'string' && anchor.excerpt ? anchor.excerpt : ''
  if (excerpt) {
    const idx = md.indexOf(excerpt)
    if (idx >= 0) return paragraphEnd(md, idx + excerpt.length)
  }

  const start = anchor.start_offset
  const end = anchor.end_offset
  if (Number.isInteger(start) && Number.isInteger(end) && end > start && end <= md.length) {
    if (!excerpt || md.slice(start, end) === excerpt) return paragraphEnd(md, end)
  }

  const path = Array.isArray(anchor.heading_path) ? anchor.heading_path : []
  const last = String(path[path.length - 1] || '').trim()
  if (last) {
    const occ = Number.isInteger(anchor.heading_occurrence) && anchor.heading_occurrence > 0 ? anchor.heading_occurrence : 1
    const matches = headings.filter((h) => h.text === last)
    const target = matches[occ - 1] || matches[0]
    if (target) {
      const next = headings.find((h) => h.lineStart > target.lineStart && h.level <= target.level)
      return next ? next.lineStart : md.length
    }
  }
  return null
}

// 防御性复核单个组件的 coverage 是否前端可采信（后端已验过，前端不盲信）。
// 采信返回 { start, end }；任何一项不符返回 null（组件降级为普通插入模式）。
async function resolveCoverage(md, component) {
  const cov = component?.coverage
  if (!cov || typeof cov !== 'object') return null
  if (cov.schema_version !== 'article-coverage-v1' || cov.mode !== 'replace') return null
  const start = cov.start_offset
  const end = cov.end_offset
  if (!Number.isInteger(start) || !Number.isInteger(end)) return null
  if (!(start >= 0 && start < end && end <= md.length)) return null
  if (md.slice(start, end) !== cov.excerpt) return null
  // article_sha256 非空且 Web Crypto 可算时必须一致；算不出则放行（与 verifyArticleHash 同策略）
  if (typeof cov.article_sha256 === 'string' && cov.article_sha256) {
    const actual = await sha256Hex(md)
    if (actual && cov.article_sha256 !== actual) return null
  }
  return { start, end }
}

// 构建渲染计划：
//   null              → 无组件可用，调用方走旧 renderAnalysisRichBody 兜底
//   { bodyOnly: true }→ 组件过期（sha 不符），只渲正文（纯 Markdown，不动正文一字）
//   { segments, tail, fallbacks } → 正文段与组件卡片交替；带合法 coverage 的组件替换其覆盖正文；
//                                    tail=concept_collection / stock_holdings_summary 固定末尾；
//                                    fallbacks=anchor 对不上的组件降级文本（普通段落，追加末尾）
export async function buildComponentPlan(source) {
  const md = String(source?.content_markdown || '')
  if (!md.trim()) return null
  const components = getStructureComponents(source)
  const inlineQuotes = getStructureInlineQuotes(source)
  if (!components && !inlineQuotes.length) return null
  if (components && !(await verifyArticleHash(md, components))) {
    return { bodyOnly: true, markdown: decorateInlineQuotes(md, 0, inlineQuotes) }
  }

  // 只有金句、没有关系组件的文章，也使用分段渲染，确保行内样式一致。
  if (!components) {
    return { segments: [{ kind: 'md', text: decorateInlineQuotes(md, 0, inlineQuotes) }], tail: [], fallbacks: [] }
  }

  const headings = scanHeadings(md)
  const mounts = []
  const tail = []
  const fallbacks = []

  // 先逐个复核 coverage（异步：可能要算 sha256），再做范围冲突检查。
  const entries = []
  for (let index = 0; index < components.length; index += 1) {
    const component = components[index]
    // 两类附加组件都不替换正文：概念集是全文词典，持仓汇总是全文索引。
    // 后者没有正文 anchor 是设计使然，不能因此降级成普通 Markdown。
    if (component.type === 'concept_collection' || component.type === 'stock_holdings_summary') {
      tail.push(component)
      continue
    }
    const coverage = await resolveCoverage(md, component)
    entries.push({ component, index, coverage, hidden: !coverage && hideUncoveredRelationInReading(source, component) })
  }

  // 冲突检查：按 start_offset 排序，凡与已采信范围重叠的 coverage 一律作废，
  // 该组件降级为普通插入模式（走现有 anchor 逻辑），不报错。
  const acceptedRanges = []
  const byStart = entries.filter((e) => e.coverage).sort((a, b) => a.coverage.start - b.coverage.start || a.index - b.index)
  let maxEnd = -1
  for (const entry of byStart) {
    if (entry.coverage.start < maxEnd) {
      entry.coverage = null
      entry.hidden = hideUncoveredRelationInReading(source, entry.component)
      continue
    }
    maxEnd = entry.coverage.end
    acceptedRanges.push(entry.coverage)
  }

  for (const entry of entries) {
    if (entry.coverage) {
      // 替换模式：正文只保留到 start，组件段落在该位置，cursor 直接跳到 end；不再按 anchor 重复插入。
      mounts.push({ position: entry.coverage.start, end: entry.coverage.end, component: entry.component, index: entry.index })
      continue
    }
    // coverage 缺失/非法时，新版阅读端保留原文、隐去关系卡，避免“正文 + 卡片”复读。
    if (entry.hidden) continue
    let position = resolveAnchorPosition(md, entry.component, headings)
    if (position === null) {
      fallbacks.push({
        title: componentReadingTitle(entry.component, String(entry.component.title || '')),
        html: renderMarkdownLite(entry.component.fallback_markdown || ''),
      })
      continue
    }
    // 插入点落在被替换范围内 → 挪到该范围末尾，避免卡片插进已隐藏文本。
    for (const range of acceptedRanges) {
      if (position >= range.start && position < range.end) {
        position = range.end
        break
      }
    }
    mounts.push({ position, component: entry.component, index: entry.index })
  }

  mounts.sort((a, b) => a.position - b.position || a.index - b.index)

  const segments = []
  let cursor = 0
  for (const mount of mounts) {
    const pos = Math.max(cursor, Math.min(mount.position, md.length))
    const text = decorateInlineQuotes(md.slice(cursor, pos), cursor, inlineQuotes)
    if (text.trim()) segments.push({ kind: 'md', text })
    segments.push({ kind: 'component', component: mount.component })
    // 替换模式跳过被隐藏的正文范围；普通插入模式行为不变
    cursor = Number.isInteger(mount.end) ? Math.max(pos, mount.end) : pos
  }
  const rest = decorateInlineQuotes(md.slice(cursor), cursor, inlineQuotes)
  if (rest.trim()) segments.push({ kind: 'md', text: rest })

  return { segments, tail, fallbacks: fallbacks.filter((f) => f.html.trim()) }
}
