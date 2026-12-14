import { renderMarkdown } from './renderMarkdown.js'

const headingLevel = (node) => /^H[1-5]$/.test(node.tagName) ? Number(node.tagName.slice(1)) : 0
const normalizeSpace = (text) => text.replace(/\s+/gu, ' ').trim()

export function legacySections(blocks) {
  const sections = []
  let section = null
  for (const block of blocks) {
    const level = headingLevel(block)
    if (level) {
      section = { index: sections.length, level, title: block.textContent.trim(), blocks: [] }
      sections.push(section)
    } else if (section && block.matches('p, ul, ol')) {
      // 整段逐字核对。分开的段落、列表项和代码不拼起来碰运气。
      const paragraphs = block.matches('p') ? [block] : [...block.children]
      for (const paragraph of paragraphs) {
        if (!paragraph.querySelector('code')) section.blocks.push(normalizeSpace(paragraph.textContent))
      }
    }
  }

  // 文章首行一级标题下还有分节时，将其视作总标题。保留原位置以对应实际渲染节点。
  const hasArticleTitle = headingLevel(blocks[0] || {}) === 1 && sections[1]?.level > 1
  if (hasArticleTitle) sections.shift()
  const base = Math.min(...sections.map(({ level }) => level))
  return sections.filter(({ title }) => title).map(section => ({
    ...section, depth: section.level - base,
  }))
}

export function legacyArticleSections(markdown, root) {
  // 旧稿若含围栏，整篇沿用常规阅读。旧渲染器对围栏的处理不足以作为定位依据。
  if (!markdown || /^\s*(?:```|~~~)/m.test(markdown)) return []
  if (root) return legacySections(root.children)
  const doc = new DOMParser().parseFromString(renderMarkdown(markdown), 'text/html')
  return legacySections(doc.body.children)
}

const overviewFields = ['主题', '视频主题', '背景', '视频结构', '逻辑来源', '核心论点', '核心观点', '例子细节', '视频关键论点', '关键论点', '要点速览']
const overviewHeading = new RegExp(
  `^(?:${overviewFields.join('|')})(?:[（(][^）)]*[）)]|[：:]|摘要|速览|总览|一览)*$`,
)
const fieldPrefix = /^(?:[第（(]?[一二三四五六七八九十]+[、.）)节章]|\d+[.、)）])\s*/u
const normalizeLine = (text) => normalizeSpace(
  text.trim().replace(/^(?:[-*]\s+|\d+[.)]\s+|\d+、\s*)/u, '').replace(/\*\*([^*]+)\*\*/g, '$1'),
)
const hasContext = (block, overviewLines) => {
  const extra = overviewLines.reduce((remaining, line) => remaining.replaceAll(line, ''), block)
  return (extra.match(/[\p{L}\p{N}]/gu) || []).length >= 16
}

export function fieldLines(value) {
  if (Array.isArray(value)) return value.filter(Boolean)
  if (typeof value === 'string') return value.split(/\n/).map(line => line.trim()).filter(Boolean)
  if (value && typeof value === 'object') {
    return Object.entries(value).map(([key, item]) => `${key}：${typeof item === 'string' ? item : JSON.stringify(item)}`)
  }
  return []
}

export function legacyClaimTargets(fields, sections) {
  const targets = new Map()
  if (!sections.length) return targets
  const overviewLines = overviewFields.flatMap(key => fieldLines(fields[key]))
    .filter(line => typeof line === 'string')
    .map(normalizeLine).filter(line => line.length >= 6)
    .sort((left, right) => right.length - left.length)

  for (const line of fieldLines(fields['核心论点'])) {
    if (typeof line !== 'string') continue
    const needle = normalizeLine(line)
    if ([...needle].length < 16) continue
    const matches = sections.filter(({ blocks }) => blocks.some(block => block.includes(needle)))
    if (matches.length !== 1) continue
    const target = matches[0]
    const title = target.title.replace(fieldPrefix, '').replace(/\s+/gu, '')
    if (overviewHeading.test(title)) continue
    if (target.blocks.some(block => hasContext(block, overviewLines))) targets.set(line, target)
  }
  return targets
}
