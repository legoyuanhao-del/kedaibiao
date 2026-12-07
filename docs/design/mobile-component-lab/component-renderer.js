// 独立手机组件展厅；只读取传入字段，不发请求，不调用生成链。
import { renderMarkdownLite } from './legacy-renderer.js'

const LABELS = {
  insight_card: '核心洞见', causal_chain: '因果链', timeline: '时间线',
  process_steps: '步骤流程', attribute_matrix: '属性矩阵', role_relation: '角色职责',
  evidence_check: '证据分级', paired_cards: '对照', concept_collection: '关键概念',
  generic_progression: '递进', generic_parallel: '并列展开', generic_contrast: '对照',
  stock_holdings_summary: '股票与投资建议',
}
const REQUIRED = {
  insight_card: ['statement'], causal_chain: ['label', 'input_or_cause', 'mechanism', 'result'],
  timeline: ['time_or_stage', 'title', 'description'], process_steps: ['step_no', 'title', 'action'],
  attribute_matrix: ['object_name', 'attributes'], role_relation: ['role_name', 'function'],
  evidence_check: ['claim', 'status', 'explanation'],
  paired_cards: ['left_label', 'left_content', 'right_label', 'right_content', 'relation'],
  concept_collection: ['canonical_name', 'context', 'importance_reason'],
  generic_progression: ['title', 'content'], generic_parallel: ['object_name', 'fields'],
  generic_contrast: ['left_label', 'left_content', 'right_label', 'right_content', 'relation'],
  stock_holdings_summary: ['stock_name', 'stock_code', 'sector', 'investment_logic', 'period_change', 'outlook_risk'],
}
const NESTED_TYPES = new Set(['insight_card', 'causal_chain', 'timeline', 'process_steps', 'attribute_matrix', 'role_relation', 'evidence_check', 'paired_cards'])
const STATUS = {
  verified: ['已确证', 'verified'], supported: ['有支撑', 'supported'], uncertain: ['待核验', 'uncertain'],
  disputed: ['有争议', 'disputed'], opinion: ['作者观点', 'opinion'],
}
let serial = 0
const boundRoots = new WeakSet()
function valueText(value) {
  if (value == null) return ''
  if (typeof value === 'string') return value
  if (typeof value === 'object') { try { return JSON.stringify(value) } catch { return String(value) } }
  return String(value)
}
function esc(value) {
  return valueText(value).replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]))
}
function present(value) { return value != null && (typeof value !== 'string' || value.trim() !== '') }
function textBlock(value, className = '') { return `<div class="cc-text ${className}">${esc(value)}</div>` }
function field(label, value, className = '') { return present(value) ? `<div class="cc-field ${className}"><span class="cc-field-label">${esc(label)}</span>${textBlock(value)}</div>` : '' }
function valid(component) {
  if (!component || typeof component !== 'object' || !Object.hasOwn(REQUIRED, component.type)) return false
  const items = component.items
  if (!Array.isArray(items) || !items.length) return false
  if (component.type === 'attribute_matrix' && (items.length < 2 || !Array.isArray(component.columns) || !component.columns.length || component.columns.some(col => !col?.key || !col?.label))) return false
  if (component.type === 'generic_parallel') return items.length >= 2 && items.every(item => item && typeof item === 'object' && present(item.object_name) && Array.isArray(item.fields) && item.fields.length && item.fields.every(f => f && present(f.label) && present(f.content)))
  return items.every(item => item && typeof item === 'object' && REQUIRED[component.type].every(key => present(item[key])))
}
function cell(attributes, key) {
  if (Array.isArray(attributes)) {
    const match = attributes.find(entry => entry && entry.key === key)
    return match?.value ?? match?.content ?? match?.text ?? ''
  }
  return attributes && typeof attributes === 'object' && Object.hasOwn(attributes, key) ? attributes[key] ?? '' : ''
}
function safeHref(value) {
  try { const url = new URL(valueText(value)); return ['https:', 'http:'].includes(url.protocol) ? esc(url.href) : '' } catch { return '' }
}
function refsHtml(component) {
  const refs = Array.isArray(component.source_refs) ? component.source_refs.filter(r => r && typeof r === 'object' && r.ref) : []
  return refs.length ? `<footer class="cc-refs">${refs.map(r => `<span>${esc(r.label ? `${valueText(r.label)} · ${valueText(r.ref)}` : r.ref)}</span>`).join('')}</footer>` : ''
}
function childHtml(children, owner, options) {
  if (!Array.isArray(children) || !children.length) return ''
  const parentLabel = [options.parentLabel, owner].filter(Boolean).join(' › ')
  return `<div class="cc-child-group" data-parent-label="${esc(parentLabel)}"><div class="cc-child-label">补充 · ${esc(parentLabel)}</div>${children.map(child => renderComponent(child, { ...options, depth: options.depth + 1, parentLabel })).join('')}</div>`
}
function owner(component, item, index) {
  return item.label || item.title || item.object_name || item.role_name || (item.left_label && item.right_label ? `${valueText(item.left_label)} / ${valueText(item.right_label)}` : `${LABELS[component.type] || '内容'} ${index + 1}`)
}
function nested(component, item, index, options) { return NESTED_TYPES.has(component.type) ? childHtml(item.children, owner(component, item, index), options) : '' }
function pairHtml(component, options) {
  return `<div class="cc-pairs">${component.items.map((item, index) => `<article class="cc-pair"><div class="cc-pair-relation"><span class="cc-field-label">关系</span>${textBlock(item.relation)}</div><div class="cc-pair-object cc-pair-left"><h4>${esc(item.left_label)}</h4>${textBlock(item.left_content)}</div><div class="cc-pair-object cc-pair-right"><h4>${esc(item.right_label)}</h4>${textBlock(item.right_content)}</div>${nested(component, item, index, options)}</article>`).join('')}</div>`
}
function matrixHtml(component, options) {
  const id = `cc-matrix-${++serial}`
  const viewFields = component.columns.map(col => `<section class="cc-matrix-field"><h4>${esc(col.label)}</h4><dl>${component.items.map(item => `<div><dt>${esc(item.object_name)}</dt><dd>${textBlock(present(cell(item.attributes, col.key)) ? cell(item.attributes, col.key) : '—')}</dd></div>`).join('')}</dl></section>`).join('')
  const table = `<div class="cc-table-scroll" tabindex="0" role="region" aria-label="属性原表，可左右滑动"><table><thead><tr><th scope="col">对象</th>${component.columns.map(col => `<th scope="col">${esc(col.label)}</th>`).join('')}</tr></thead><tbody>${component.items.map(item => `<tr><th scope="row">${esc(item.object_name)}</th>${component.columns.map(col => `<td>${textBlock(present(cell(item.attributes, col.key)) ? cell(item.attributes, col.key) : '—')}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`
  return `<div class="cc-matrix-controls" aria-label="矩阵展示方式"><button type="button" data-cc-action="matrix" data-view="fields" aria-controls="${id}-fields" aria-pressed="true">字段对照</button><button type="button" data-cc-action="matrix" data-view="table" aria-controls="${id}-table" aria-pressed="false">原表</button></div><div id="${id}-fields" data-cc-view="fields">${viewFields}</div><div id="${id}-table" data-cc-view="table" hidden><p class="cc-scroll-hint">原表可左右滑动，查看全部字段</p>${table}</div>${component.items.map((item, index) => nested(component, item, index, options)).join('')}`
}
function conceptHtml(component) {
  const id = `cc-concepts-${++serial}`
  const buttons = component.items.map((item, index) => `<button type="button" class="cc-concept-button" data-cc-action="concept" data-concept-index="${index}" aria-expanded="false" aria-controls="${id}-${index}">${esc(item.canonical_name)}${Array.isArray(item.aliases) && item.aliases.length ? `<small>${item.aliases.map(esc).join(' / ')}</small>` : ''}</button>`).join('')
  const panels = component.items.map((item, index) => {
    const state = item.definition_status === 'loading' ? 'loading' : valueText(item.definition_snapshot).trim() ? 'loaded' : 'missing'
    const definition = state === 'loading' ? '<p class="cc-concept-status" role="status">正在加载资料</p>' : state === 'loaded' ? textBlock(item.definition_snapshot) : '<p class="cc-concept-status">暂未沉淀资料</p>'
    const href = safeHref(item.definition_source)
    const source = state === 'loaded' ? href ? `<a href="${href}" target="_blank" rel="noopener noreferrer">资料来源</a>` : field('资料来源', present(item.definition_source) ? item.definition_source : '全局概念库') : state === 'missing' ? '<p class="cc-concept-source">来源将在资料入库后显示</p>' : ''
    return `<section id="${id}-${index}" class="cc-concept-panel" data-concept-panel="${index}" data-definition-state="${state}" hidden><h4>${esc(item.canonical_name)}</h4>${Array.isArray(item.aliases) && item.aliases.length ? field('别名', item.aliases.join(' / ')) : ''}${field('文中语境', item.context)}${field('为什么重要', item.importance_reason)}${definition}${source}</section>`
  }).join('')
  return `<div class="cc-concept-buttons" aria-label="关键概念">${buttons}</div>${panels}`
}
function roleRelations(relations) {
  if (!present(relations)) return ''
  if (!Array.isArray(relations)) return field('关系', relations)
  return relations.length ? `<div class="cc-field cc-role-relations"><span class="cc-field-label">关系指向</span><ul>${relations.map(r => r && typeof r === 'object' ? `<li><strong>${esc(r.target_role)}</strong>${textBlock(r.relation)}</li>` : `<li>${esc(r)}</li>`).join('')}</ul></div>` : ''
}
function bodyHtml(component, options) {
  const items = component.items
  switch (component.type) {
    case 'insight_card': return `<div class="cc-insights">${items.map((item, i) => `<article class="cc-insight"><blockquote>${esc(item.statement)}</blockquote>${present(item.explanation) ? textBlock(item.explanation, 'cc-explanation') : ''}${field('适用条件', item.conditions)}${nested(component, item, i, options)}</article>`).join('')}</div>`
    case 'causal_chain': return `<ol class="cc-causal">${items.map((item, i) => `<li><div class="cc-causal-heading"><span class="cc-order">${i + 1}</span><h4>${esc(item.label)}</h4></div><div class="cc-causal-fields">${field('起因', item.input_or_cause)}<span class="cc-direction" aria-label="因果方向向下">↓</span>${field('机制', item.mechanism)}<span class="cc-direction" aria-label="因果方向向下">↓</span>${field('结果', item.result)}${field('成立条件', item.conditions)}</div>${nested(component, item, i, options)}</li>`).join('')}</ol>`
    case 'timeline': return `<ol class="cc-timeline">${items.map((item, i) => `<li><div class="cc-time-rail" aria-hidden="true"></div><div class="cc-time-content"><div class="cc-time-stage">${esc(item.time_or_stage)}</div><h4>${esc(item.title)}</h4>${textBlock(item.description)}${field('背景', item.background)}${field('转折', item.turning_point)}${field('影响', item.impact)}</div>${nested(component, item, i, options)}</li>`).join('')}</ol>`
    case 'process_steps': return `<ol class="cc-steps">${items.map((item, i) => `<li><span class="cc-step-number">${esc(item.step_no)}</span><div class="cc-step-body"><h4>${esc(item.title)}</h4>${textBlock(item.action)}${field('目标', item.goal)}${field('产出', item.result)}${field('注意', item.cautions, 'cc-caution')}</div>${nested(component, item, i, options)}</li>`).join('')}</ol>`
    case 'attribute_matrix': return matrixHtml(component, options)
    case 'role_relation': return `<div class="cc-roles">${items.map((item, i) => `<article class="cc-role"><header><h4>${esc(item.role_name)}</h4>${present(item.identity) ? `<span class="cc-role-identity">${esc(item.identity)}</span>` : ''}</header>${field('职责', item.function)}${field('输入', item.inputs)}${field('输出', item.outputs)}${roleRelations(item.relations)}${nested(component, item, i, options)}</article>`).join('')}</div>`
    case 'evidence_check': return `<div class="cc-evidence-list">${items.map((item, i) => { const [label, kind] = STATUS[valueText(item.status).trim()] || [valueText(item.status) || '未知', 'unknown']; return `<article class="cc-evidence cc-evidence-${kind}"><span class="cc-evidence-state">${esc(label)}</span><h4>${esc(item.claim)}</h4>${field('依据与说明', item.explanation)}${field('证据', item.evidence)}${field('来源', item.source)}${field('局限', item.limitations)}${nested(component, item, i, options)}</article>` }).join('')}</div>`
    case 'paired_cards': case 'generic_contrast': return pairHtml(component, options)
    case 'concept_collection': return conceptHtml(component)
    case 'generic_progression': return `<ol class="cc-progression">${items.map((item, i) => `<li><span class="cc-progression-order">${i + 1}</span><div><h4>${esc(item.title)}</h4>${textBlock(item.content)}</div></li>`).join('')}</ol>`
    case 'generic_parallel': return `<div class="cc-parallel">${items.map(item => `<article><h4>${esc(item.object_name)}</h4><dl>${item.fields.map(f => `<div><dt>${esc(f.label)}</dt><dd>${textBlock(f.content)}</dd></div>`).join('')}</dl></article>`).join('')}</div>`
    case 'stock_holdings_summary': return `<div class="cc-assets">${items.map(item => { const state = item.position_status === '持仓/已操作' ? ['持仓/已操作', 'holding'] : item.position_status === '非持仓建议' ? ['非持仓建议', 'recommendation'] : [present(item.position_status) ? valueText(item.position_status) : '状态未说明', 'unknown']; return `<article class="cc-asset"><header><h4>${esc(item.stock_name)}</h4><span class="cc-position cc-position-${state[1]}">${esc(state[0])}</span></header>${field('代码', item.stock_code)}${field('板块', item.sector)}${field('逻辑与估值', item.investment_logic)}${field('本期操作', item.period_change)}${field('预期与风险', item.outlook_risk)}</article>` }).join('')}</div>`
    default: return ''
  }
}

export function renderComponent(component, options = {}) {
  if (!component || typeof component !== 'object' || Array.isArray(component)) return ''
  const depth = Number.isFinite(options.depth) ? options.depth : 0
  const path = options._path || new Set()
  const canRender = valid(component) && !path.has(component)
  const title = present(component.title) ? component.title : LABELS[component.type] || '内容'
  const intro = present(component.intro_markdown) ? `<div class="cc-intro">${renderMarkdownLite(valueText(component.intro_markdown))}</div>` : ''
  path.add(component)
  const body = canRender ? bodyHtml(component, { ...options, depth, _path: path }) : `<div class="cc-fallback">${renderMarkdownLite(valueText(component.fallback_markdown))}</div>`
  path.delete(component)
  return `<section class="component-card cc-type-${esc(component.type)}${depth ? ' cc-nested' : ''}" data-component-type="${esc(component.type)}" data-component-id="${esc(component.component_id || '')}" data-depth="${depth}" data-render-path="${canRender ? 'body' : 'fallback'}"><header class="cc-head"><h3>${esc(title)}</h3></header>${intro}${body}${refsHtml(component)}</section>`
}

export function bindComponentInteractions(root) {
  if (!root?.addEventListener || boundRoots.has(root)) return () => {}
  const owned = (card, selector) => [...card.querySelectorAll(selector)].filter(el => el.closest('.component-card') === card)
  const onClick = event => {
    const button = event.target.closest?.('button[data-cc-action]')
    if (!button || !root.contains(button)) return
    const card = button.closest('.component-card')
    if (!card) return
    if (button.dataset.ccAction === 'matrix') {
      owned(card, '[data-cc-view]').forEach(panel => { panel.hidden = panel.dataset.ccView !== button.dataset.view })
      owned(card, '[data-cc-action="matrix"]').forEach(b => b.setAttribute('aria-pressed', String(b === button)))
    } else if (button.dataset.ccAction === 'concept') {
      const expanded = button.getAttribute('aria-expanded') !== 'true'
      owned(card, '[data-concept-panel]').forEach(panel => { panel.hidden = !expanded || panel.dataset.conceptPanel !== button.dataset.conceptIndex })
      owned(card, '[data-cc-action="concept"]').forEach(b => b.setAttribute('aria-expanded', String(expanded && b === button)))
    }
  }
  root.addEventListener('click', onClick)
  boundRoots.add(root)
  return () => { root.removeEventListener('click', onClick); boundRoots.delete(root) }
}
