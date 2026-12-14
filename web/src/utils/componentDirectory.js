import { CORRECTION_NOTES_TYPE, CORRECTION_NOTES_TITLE } from './correctionNotes.js'

const TYPE_LABELS = {
  insight_card: '核心洞见', causal_chain: '因果链', timeline: '时间线',
  process_steps: '步骤流程', attribute_matrix: '要点对比', role_relation: '人物与立场',
  evidence_check: '证据分级', paired_cards: '对照', concept_collection: '关键概念',
  generic_progression: '递进', generic_parallel: '并列展开', generic_contrast: '对照',
  stock_holdings_summary: '股票与投资建议',
  [CORRECTION_NOTES_TYPE]: CORRECTION_NOTES_TITLE,
}
function shortLabel(value, limit = 22) {
  const text = String(value || '').replace(/\s+/g, ' ').trim().split(/[。！？；\n]/)[0]
  return Array.from(text).length > limit ? Array.from(text).slice(0, limit).join('') + '…' : text
}
export function componentDirectoryTitle(node, sectionTitle = '') {
  const rendered = node.querySelector(':scope > .cc-head .cc-title')?.textContent?.trim() || '结构组件'
  const type = TYPE_LABELS[node.dataset?.componentType] || rendered
  const generic = new Set([...Object.values(TYPE_LABELS), '角色职责', '属性矩阵', '递进', '并列', '对照', '概念集', '结构组件', '递进关系', '并列与要点', '对照关系', '持仓汇总'])
  const normalized = rendered.replace(/[【】\[\]]/g, '').trim()
  let hint = !generic.has(normalized) && normalized !== sectionTitle ? shortLabel(rendered) : ''
  if (!hint) {
    // 只取本组件内的短名称，人物可用前两个人名区分；不抓整段说明或嵌套组件的内容。
    const candidates = [...(node.querySelectorAll?.('.role-name,.concept-tab,h3,h4,h5,.gp-node>b,.gc-row b,.chain-label,.tl-title,.pair-label,.matrix-object,.asset-name strong') || [])]
      .filter(child => child.closest('.component-card') === node)
      .map(child => shortLabel(child.textContent, 18))
      .filter(value => value && value !== sectionTitle && !generic.has(value))
    const unique = [...new Set(candidates)]
    hint = shortLabel((node.dataset?.componentType === 'role_relation' ? unique.slice(0, 2) : unique.slice(0, 1)).join(' / '))
  }
  return hint && hint !== type ? `${type} · ${hint}` : type
}

const TAG_LABELS = { insight_card: '洞见', causal_chain: '因果', timeline: '时间线', process_steps: '步骤', attribute_matrix: '对比', role_relation: '人物', evidence_check: '证据', paired_cards: '对照', concept_collection: '概念', generic_progression: '递进', generic_parallel: '并列', generic_contrast: '对照', stock_holdings_summary: '持仓', [CORRECTION_NOTES_TYPE]: CORRECTION_NOTES_TITLE }

// 目录只认实际渲染节点；不从类型名反查首个组件，也不读取未显示的原始 Markdown。
export function buildComponentDirectory(root, prefix) {
  const nodes = [...root.querySelectorAll('h1,h2,h3,h4,h5,h6,section.component-card,.note-appendix')]
    .filter(node => !node.closest('.raw-md, [data-reading-original], .mobile-original-material'))
    .filter(node => node.matches('section.component-card,.note-appendix') || !node.closest('.component-card'))
  if (!nodes.some(node => node.matches('section.component-card'))) return null
  const headings = nodes.filter(node => /^H[1-6]$/.test(node.tagName))
  const min = headings.length ? Math.min(...headings.map(node => Number(node.tagName.slice(1)))) : 2
  const ids = new Set(), entries = [], elements = []
  let section
  function idFor(node, index) {
    if (!node.id || ids.has(node.id)) node.id = `${prefix}-target-${index}`
    ids.add(node.id); elements.push(node)
    return node.id
  }
  nodes.forEach((node, index) => {
    const id = idFor(node, index)
    if (node.matches('section.component-card')) {
      if (!section) { section = { id: '', title: '正文开篇', depth: 0, children: [] }; entries.push(section) }
      if (node.dataset?.componentType === 'role_relation') {
        const existing = section.children.find(child => child.kind === 'role_relation')
        if (existing) { existing.targets.push(id); return }
      }
      const title = componentDirectoryTitle(node, section.title)
      section.children.push({ id, title: `${section.children.length + 1}. ${title}`, depth: section.depth + 1, component: true, targets: [id], kind: node.dataset?.componentType || title, label: TAG_LABELS[node.dataset?.componentType] || shortLabel(title,4) })
      return
    }
    const appendix = node.matches('.note-appendix')
    const label = node.cloneNode(true)
    label.querySelectorAll('button, [aria-hidden="true"]').forEach(child => child.remove())
    section = { id, title: appendix ? '笔记附页' : label.textContent.trim(), level: appendix ? 2 : Number(node.tagName.slice(1)), depth: appendix ? 0 : Number(node.tagName.slice(1)) - min, children: [] }
    if (section.title) entries.push(section)
  })
  for (const entry of entries) {
    const counts = new Map(), seen = new Map()
    for (const child of entry.children) counts.set(child.label, (counts.get(child.label) || 0) + 1)
    for (const child of entry.children) {
      const label = child.label, number = (seen.get(label) || 0) + 1
      seen.set(label, number)
      if (counts.get(label) > 1) child.label = `${label}${number}`
    }
  }
  return { entries, elements }
}

export function revealDirectoryTarget(root, target, elements) {
  // 折叠使用 class 隐藏正文，组件自身不一定包在 details 内；两种折叠均须展开。
  for (const button of root.querySelectorAll('.analysis-fold-toggle[aria-expanded="false"]')) {
    const heading = button.closest('h2')
    if (!heading || !(heading.compareDocumentPosition(target) & 4)) continue
    const next = elements.find(node => node.tagName === 'H2' && (heading.compareDocumentPosition(node) & 4))
    if (!next || (target.compareDocumentPosition(next) & 4)) button.click()
  }
  for (let parent = target.parentElement; parent && parent !== root; parent = parent.parentElement) {
    if (parent.tagName === 'DETAILS') parent.open = true
  }
}
