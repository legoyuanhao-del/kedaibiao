// 专题和彩色笔记共享原文。只使用已确认的短句和概念，不把模型输出当 HTML 或 CSS。
const labels = { thesis: '全文主旨', summary: '段落小结', key: '重要信息', term: '核心概念' }
const ranks = ['thesis', 'summary', 'key', 'term']

export function resolveNoteInk(source, markdown, components) {
  let json = source?.content_json
  if (typeof json === 'string') {
    try { json = JSON.parse(json) } catch { return [] }
  }
  const st = json?.structure
  if (st?.status !== 'completed' || !Array.isArray(st.note_marks)) return []
  const lines = markdown.replaceAll('**', '')
  const ink = []
  for (const kind of ranks.slice(0, 3)) {
    for (const mark of st.note_marks.slice(0, 64)) {
      const text = mark?.excerpt
      if (mark?.kind !== kind || typeof text !== 'string' || text.length < 8 || text.length > 128
          || !lines.includes(text) || lines.indexOf(text) !== lines.lastIndexOf(text)
          || ink.some(item => item.excerpt === text)) continue
      ink.push({ kind, excerpt: text })
    }
  }
  for (const c of components || []) {
    if (c.type !== 'concept_collection' || !Array.isArray(c.items)) continue
    for (const item of c.items) {
      const text = item?.canonical_name
      if (typeof text === 'string' && text.trim().length >= 2 && text.length <= 30 &&
          lines.includes(text) && !ink.some(x => x.excerpt === text)) ink.push({ kind: 'term', excerpt: text })
    }
  }
  return ink.slice(0, 64)
}

// 用渲染后的纯文本定位。粗体分隔的一句话可以跨多个文字节点，无需重写标签、事件或链接。
export function applyNoteInk(root, ink) {
  if (!root?.ownerDocument || !Array.isArray(ink) || !ink.length) return
  if (root.querySelector('.note-ink')) return
  const doc = root.ownerDocument
  const blocks = root.querySelectorAll('h3, h4, p, li, dd, .cc-text, .gp-node, .gc-row > div, .ev-claim, blockquote')
  const used = new Map()
  for (const block of blocks) {
    if (block.closest('.note-appendix, .cc-head, .cc-type-evidence_check, pre, button, .cc-fallback') ||
        block.querySelector('p, li, dd, .cc-text, button, code, a, .time-link')) continue
    const text = block.textContent
    const ranges = []
    for (const { kind, excerpt } of ink) {
      if (!ranks.includes(kind) || !excerpt || (used.get(excerpt) || 0) >= (kind === 'term' ? 3 : 1)) continue
      const start = text.indexOf(excerpt)
      if (start < 0) continue
      const end = start + excerpt.length
      if (ranges.some(r => r.start < end && start < r.end)) continue
      used.set(excerpt, (used.get(excerpt) || 0) + 1)
      ranges.push({ start, end, kind })
    }
    if (!ranges.length) continue
    const walker = doc.createTreeWalker(block, 4) // SHOW_TEXT
    let offset = 0
    const nodes = []
    while (walker.nextNode()) {
      const node = walker.currentNode
      nodes.push({ node, offset, end: offset + node.length })
      offset += node.length
    }
    ranges.sort((a, b) => b.start - a.start)
    for (const entry of nodes) {
      for (const r of ranges) {
        const start = Math.max(entry.offset, r.start)
        const end = Math.min(entry.end, r.end)
        if (start >= end) continue
        const slice = entry.node.splitText(start - entry.offset)
        slice.splitText(end - start)
        const span = doc.createElement('span')
        span.className = 'note-ink ink-' + r.kind + (start === r.start ? ' ink-first' : '')
        span.title = labels[r.kind]
        slice.replaceWith(span)
        span.append(slice)
      }
    }
  }
}
