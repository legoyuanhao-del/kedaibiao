import { SITE_NAME } from '../config/brand.js'
import { CORRECTION_NOTES_TYPE, renderCorrectionNotes } from '@/utils/correctionNotes.js'
import { MATRIX_READING_TITLE, componentReadingTitle } from '@/utils/componentReadingTitle.js'
import { renderMarkdownLite } from '@/utils/analysisRender.js'
import { formatTimestamp } from '@/utils/format.js'
import { buildComponentPlan } from '@/utils/analysisComponents.js'
import { overviewSummaryData } from '@/utils/overview.js'

export const EXPORT_FOOTER_TEXT = `本文件由 ${SITE_NAME} 自动生成`

export const DETAIL_TAB_LABELS = {
  overview: '概览',
  points: '要点速览',
  quick: '分段概要',
  transcript: '字幕',
  formal: '全文梳理',
  analysis: '专题解读',
  related: '相关视频',
}

export const OVERVIEW_EXPORT_TABS = [
  { key: 'points', label: '要点速览' },
  { key: 'quick', label: '分段概要' },
  { key: 'transcript', label: '字幕' },
  { key: 'formal', label: '全文梳理' },
  { key: 'analysis', label: '专题解读' },
]

function escapeHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#039;')
}

const ANALYSIS_COMPONENT_LABELS = {
  insight_card: '核心洞见',
  causal_chain: '因果链',
  timeline: '时间线',
  process_steps: '步骤流程',
  attribute_matrix: MATRIX_READING_TITLE,
  role_relation: '角色职责',
  evidence_check: '证据分级',
  paired_cards: '成对对照',
  concept_collection: '关键概念',
  generic_progression: '递进展开',
  generic_parallel: '并列展开',
  generic_contrast: '对照展开',
  stock_holdings_summary: '股票与投资建议',
}

const ANALYSIS_FIELD_LABELS = {
  statement: '内容',
  label: '标签',
  input_or_cause: '原因 / 输入',
  mechanism: '机制',
  result: '结果',
  time_or_stage: '时间 / 阶段',
  description: '说明',
  step_no: '步骤',
  action: '行动',
  object_name: '对象',
  attributes: '属性',
  role_name: '角色',
  function: '作用',
  relations: '关系',
  claim: '主张',
  status: '状态',
  explanation: '说明',
  left_label: '左侧标签',
  left_content: '左侧内容',
  right_label: '右侧标签',
  right_content: '右侧内容',
  relation: '关系',
  canonical_name: '规范名称',
  context: '上下文',
  importance_reason: '重要性',
  content: '内容',
  fields: '字段',
  stock_name: '标的名称',
  stock_code: '代码',
  sector: '领域',
  investment_logic: '投资逻辑',
  period_change: '周期变化',
  outlook_risk: '展望 / 风险',
}

function parseContentJson(source) {
  const raw = source?.content_json
  if (!raw) return {}
  if (typeof raw === 'object') return raw || {}
  try {
    return JSON.parse(raw)
  } catch {
    return {}
  }
}

function analysisSourceMeta(source) {
  const entries = [
    source?.created_by_display ? `作者：${source.created_by_display}` : '',
    source?.model_name ? `模型：${source.model_name}` : '',
    source?.created_at ? `时间：${source.created_at}` : '',
    source?.prompt_name ? `Prompt：${source.prompt_name}` : '',
    source?.template_name ? `模板：${source.template_name}` : '',
  ].filter(Boolean)
  return entries
}

function renderExportValue(value) {
  if (value === null || value === undefined || value === '') return '<span class="analysis-export-empty">未填写</span>'
  if (Array.isArray(value)) {
    if (!value.length) return '<span class="analysis-export-empty">无</span>'
    return `<ul class="analysis-export-list">${value.map((item) => `<li>${renderExportValue(item)}</li>`).join('')}</ul>`
  }
  if (typeof value === 'object') {
    const fields = Object.entries(value)
    if (!fields.length) return '<span class="analysis-export-empty">无</span>'
    return `<dl class="analysis-export-fields">${fields.map(([key, item]) => `<dt>${escapeHtml(ANALYSIS_FIELD_LABELS[key] || key)}</dt><dd>${renderExportValue(item)}</dd>`).join('')}</dl>`
  }
  return escapeHtml(value)
}

function componentItems(component) {
  return Array.isArray(component?.items) ? component.items.filter((item) => item && typeof item === 'object') : []
}

function text(value) {
  return escapeHtml(value === null || value === undefined ? '' : value)
}

function renderComponentChildren(item) {
  return Array.isArray(item?.children)
    ? item.children.map((child) => renderComponentCardExport(child, true)).join('')
    : ''
}

function renderComponentBody(component) {
  const items = componentItems(component)
  const simpleMeta = (item, entries) => entries
    .filter(([, value]) => value)
    .map(([label, value]) => `<p class="component-meta">${label}：${text(value)}</p>`).join('')
  if (!items.length) return component?.fallback_markdown ? `<div class="cc-fallback">${renderMarkdownLite(component.fallback_markdown)}</div>` : '<p class="analysis-export-empty">该组件没有返回项目内容。</p>'
  if (component.type === 'insight_card') return `<div class="insight-list">${items.map((item) => `<div class="insight-item"><p class="insight-statement">${text(item.statement)}</p>${item.explanation ? `<p class="insight-explanation">${text(item.explanation)}</p>` : ''}${item.conditions ? `<p class="insight-conditions">适用条件：${text(item.conditions)}</p>` : ''}${renderComponentChildren(item)}</div>`).join('')}</div>`
  if (component.type === 'causal_chain') return `<div class="chain">${items.map((item, index) => `<div class="chain-link"><div class="chain-label">${text(item.label)}</div><div class="chain-fields"><div class="chain-field"><span class="chain-tag tag-cause">起因</span><span class="chain-text">${text(item.input_or_cause)}</span></div><div class="chain-field"><span class="chain-tag tag-mech">机制</span><span class="chain-text">${text(item.mechanism)}</span></div><div class="chain-field"><span class="chain-tag tag-result">结果</span><span class="chain-text">${text(item.result)}</span></div>${item.conditions ? `<p class="component-meta">条件：${text(item.conditions)}</p>` : ''}</div>${renderComponentChildren(item)}</div>${index < items.length - 1 ? '<div class="chain-arrow">↓</div>' : ''}`).join('')}</div>`
  if (component.type === 'timeline') return `<div class="tl">${items.map((item) => `<div class="tl-item"><div class="tl-rail"><span class="tl-dot"></span></div><div class="tl-content"><header class="tl-head"><span class="tl-stage">${text(item.time_or_stage)}</span><span class="tl-title">${text(item.title)}</span></header><p class="tl-desc">${text(item.description)}</p>${simpleMeta(item, [['背景', item.background], ['转折', item.turning_point], ['影响', item.impact]])}${renderComponentChildren(item)}</div></div>`).join('')}</div>`
  if (component.type === 'process_steps') return `<div class="steps">${items.map((item) => `<div class="step"><div class="step-num">${text(item.step_no)}</div><div class="step-main"><h4 class="step-title">${text(item.title)}</h4><p class="step-action">${text(item.action)}</p>${simpleMeta(item, [['目标', item.goal], ['产出', item.result], ['注意', item.cautions]])}${renderComponentChildren(item)}</div></div>`).join('')}</div>`
  if (component.type === 'attribute_matrix') {
    const columns = Array.isArray(component.columns) ? component.columns : []
    const cell = (attrs, key) => {
      const entry = Array.isArray(attrs) ? attrs.find((item) => item?.key === key) : null
      const value = Array.isArray(attrs) ? entry?.value ?? entry?.content ?? entry?.text : attrs?.[key]
      return value == null || value === '' ? '—' : value
    }
    return `<div class="matrix-scroll"><table class="matrix"><thead><tr><th>对象</th>${columns.map((column) => `<th>${text(column.label)}</th>`).join('')}</tr></thead><tbody>${items.map((item) => `<tr><th class="matrix-object">${text(item.object_name)}</th>${columns.map((column) => `<td>${escapeHtml(String(cell(item.attributes, column.key)))}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`
  }
  if (component.type === 'role_relation') return `<div class="roles">${items.map((item) => `<div class="role-card"><header class="role-head"><span class="role-name">${text(item.role_name)}</span>${item.identity ? `<span class="role-identity">${text(item.identity)}</span>` : ''}</header><p class="role-function">${text(item.function)}</p>${simpleMeta(item, [['输入', item.inputs], ['输出', item.outputs], ['关系', Array.isArray(item.relations) ? item.relations.map((relation) => `${relation.target_role}：${relation.relation}`).join('；') : item.relations]])}${renderComponentChildren(item)}</div>`).join('')}</div>`
  if (component.type === 'evidence_check') {
    const labels = { verified: '已确证', supported: '有支撑', uncertain: '待核验', disputed: '有争议', opinion: '作者观点' }
    return `<div class="ev-list">${items.map((item) => `<div class="ev-item ev-${escapeHtml(item.status || 'unknown')}"><div class="ev-main"><span class="ev-badge">${text(labels[item.status] || item.status || '未知')}</span><div class="ev-body"><p class="ev-claim">${text(item.claim)}</p><p class="ev-explanation">${text(item.explanation)}</p>${simpleMeta(item, [['证据', item.evidence], ['来源', item.source], ['局限', item.limitations]])}</div></div>${renderComponentChildren(item)}</div>`).join('')}</div>`
  }
  if (component.type === 'paired_cards' || component.type === 'generic_contrast') return `<div class="pairs">${items.map((item) => `<div class="pair-item"><div class="pair-grid"><div class="pair-cell pair-left"><div class="pair-label">${text(item.left_label)}</div><p class="pair-content">${text(item.left_content)}</p></div><div class="pair-relation"><span>${text(item.relation)}</span></div><div class="pair-cell pair-right"><div class="pair-label">${text(item.right_label)}</div><p class="pair-content">${text(item.right_content)}</p></div></div>${renderComponentChildren(item)}</div>`).join('')}</div>`
  if (component.type === 'generic_progression') return `<div class="generic-progression">${items.map((item, index) => `<div class="gp-node"><b>${text(item.title)}</b><span>${text(item.content)}</span></div>${index < items.length - 1 ? '<span class="gp-arrow">→</span>' : ''}`).join('')}</div>`
  if (component.type === 'generic_parallel') return `<div class="generic-parallel">${items.map((item) => `<article class="gpa-object"><h4>${text(item.object_name)}</h4><dl>${(Array.isArray(item.fields) ? item.fields : []).map((field) => `<div class="gpa-field"><dt>${text(field.label)}</dt><dd>${text(field.content)}</dd></div>`).join('')}</dl></article>`).join('')}</div>`
  if (component.type === CORRECTION_NOTES_TYPE) return renderCorrectionNotes(items)
  if (component.type === 'concept_collection') return `<div class="concept-collection"><div class="concept-tabs">${items.map((item, index) => `<button type="button" class="concept-tab${index === 0 ? ' active' : ''}" data-concept-index="${index}">${text(item.canonical_name)}${item.aliases?.length ? `<small>· ${text(item.aliases.join(' / '))}</small>` : ''}</button>`).join('')}</div>${items.map((item, index) => `<section class="concept-panel${index === 0 ? ' active' : ''}" data-concept-panel="${index}"><h4>${text(item.canonical_name)}</h4><p>${text(item.definition_snapshot || item.context || item.importance_reason || '暂未沉淀资料')}</p></section>`).join('')}</div>`
  if (component.type === 'stock_holdings_summary') return `<div class="asset-card-grid">${items.map((item) => `<article class="asset-analysis-card"><header><strong>${text(item.stock_name || '未提供')}</strong><span class="asset-position-badge">${text(item.position_status || '状态未说明')}</span></header><p><b>代码：</b>${text(item.stock_code || '未提供')}</p><p><b>板块：</b>${text(item.sector || '未提供')}</p><p><b>逻辑与估值：</b>${text(item.investment_logic || '未提供')}</p><p><b>本期操作：</b>${text(item.period_change || '未提供')}</p><p><b>预期与风险：</b>${text(item.outlook_risk || '未提供')}</p></article>`).join('')}</div>`
  return `<div class="cc-fallback">${component.fallback_markdown ? renderMarkdownLite(component.fallback_markdown) : '<p>此组件类型暂不支持独立展示。</p>'}</div>`
}

// 独立 HTML 不能挂载 Vue 组件，但复用 ComponentCard 的语义 class 与逐类型 DOM 结构，
// 让导出文档与 StructuredAnalysis 的视觉关系一致。
function renderComponentCardExport(component, nested = false) {
  if (!component || typeof component !== 'object') return ''
  const type = String(component.type || '')
  const title = componentReadingTitle(component, String(component.title || '').trim() || ANALYSIS_COMPONENT_LABELS[type] || type || '结构组件')
  const refs = Array.isArray(component.source_refs) ? component.source_refs.filter((ref) => ref && typeof ref === 'object' && ref.ref) : []
  return `<section class="component-card cc-type-${escapeHtml(type)}${nested ? ' cc-is-nested' : ''}" data-component-type="${escapeHtml(type)}"><header class="cc-head"><span class="cc-title">${escapeHtml(title)}</span></header>${component.intro_markdown ? `<div class="cc-intro">${renderMarkdownLite(component.intro_markdown)}</div>` : ''}${renderComponentBody(component)}${refs.length ? `<footer class="cc-refs">${refs.map((ref) => `<span class="cc-ref-chip">${text(ref.label ? `${ref.label} · ${ref.ref}` : ref.ref)}</span>`).join('')}</footer>` : ''}</section>`
}

/**
 * 同名的分析不可靠：选择状态固定用来源种类 + 后端记录 id，绝不使用显示名称。
 * 当旧数据没有 id 时才退回当前可见位置；它不会触发任何历史版本请求。
 */
export function analysisExportKey(tab, index) {
  const source = tab?.source || {}
  const sourceId = source.id ?? source.analysis_id ?? source.result_id ?? source.prompt_result_id
  return `${tab?.kind || 'analysis'}:${sourceId ?? `visible-${index}`}`
}

export function getAnalysisStructureStatus(tab) {
  const status = parseContentJson(tab?.source)?.structure?.status
  return typeof status === 'string' && status.trim() ? status.trim() : ''
}

async function renderAnalysisExportContent(tab) {
  const source = tab.source || {}
  const markdown = String(tab.content || source.content_markdown || '')
  const status = getAnalysisStructureStatus(tab)
  const contentStatus = ({
    completed: '已完成',
    partial: '部分完成',
    failed: '处理失败',
    running: '处理中',
    queued: '排队中',
    not_started: '尚未开始',
  })[status] || (status ? '状态待确认' : '未记录')
  const meta = analysisSourceMeta(source)
  const plan = await buildComponentPlan(source.content_markdown ? source : { ...source, content_markdown: markdown })
  const appendices = (plan?.tail || []).map((component) => renderComponentCardExport(component)).join('')
  const bodyHtml = plan?.bodyOnly
    ? renderMarkdownLite(plan.markdown || markdown) + appendices
    : plan && !plan.legacyBody
      ? `${plan.segments.map((segment) => segment.kind === 'component' ? renderComponentCardExport(segment.component) : renderMarkdownLite(segment.text)).join('')}${appendices}${plan.fallbacks.map((fallback) => `<div class="cc-unresolved">${fallback.title ? `<p class="cc-unresolved-title">${escapeHtml(fallback.title)}</p>` : ''}${fallback.html}</div>`).join('')}`
      : (markdown.trim() ? renderMarkdownLite(markdown) : '<p class="analysis-export-empty">这份分析尚未返回正文。</p>') + appendices
  return `<div class="analysis-export-meta">
      ${meta.length ? meta.map((line) => `<span>${escapeHtml(line)}</span>`).join('') : '<span>来源信息未记录</span>'}
      <span>内容整理：${escapeHtml(contentStatus)}</span>
    </div>
    <section class="analysis-export-body"><h3>正文</h3>${bodyHtml}</section>`
}

/**
 * 独立 HTML 的所有可选内容都走同一个页签壳。调用方传入的数组即导出范围和顺序，
 * 因此这里不会补齐未勾选项目，也不会请求或推断历史版本。
 */
export function buildExportTabsHtml(tabs) {
  const safeTabs = (tabs || []).filter((tab) => tab && typeof tab.html === 'string' && tab.html)
  if (!safeTabs.length) return ''
  // Radio 是浏览器原生互斥状态，不依赖 Blob 文档是否允许 inline script。
  // 这比把所有 panel 交给一段运行时脚本切 class 更稳，任意时刻只能有一张内容页可见。
  const toggles = safeTabs.map((tab, index) => {
    const id = `export-tab-toggle-${index}`
    return `<input type="radio" name="export-tabs" id="${id}"${index === 0 ? ' checked' : ''} />`
  }).join('')
  const tabButtons = safeTabs.map((tab, index) => {
    const id = `export-tab-toggle-${index}`
    const label = String(tab.label || `内容 ${index + 1}`)
    return `<label for="${id}">${escapeHtml(label)}</label>`
  }).join('')
  const panels = safeTabs.map((tab, index) => {
    const id = `export-tab-${index}`
    const label = String(tab.label || `内容 ${index + 1}`)
    return `<section id="${id}" class="export-tab-panel">
      <h2>${escapeHtml(label)}</h2>
      ${tab.html}
    </section>`
  }).join('')
  const tabRules = safeTabs.map((tab, index) => {
    const toggle = `export-tab-toggle-${index}`
    const panel = `export-tab-${index}`
    return `#${toggle}:checked~.export-tabbar label[for="${toggle}"]{border-color:#fb7299;color:#d9366b;background:#fff5f8}#${toggle}:checked~.export-tab-panels #${panel}{display:block}`
  }).join('')
  return `<div class="analysis-export-tabs">${toggles}<div class="export-tabbar" role="tablist">${tabButtons}</div><div class="export-tab-panels">${panels}</div><style>${tabRules}</style></div>`
}

export async function buildAnalysisTabsHtml(tabs) {
  const safeTabs = (tabs || []).filter((tab) => tab?.source)
  const rendered = await Promise.all(safeTabs.map(async (tab) => ({
    label: tab.label,
    html: await renderAnalysisExportContent(tab),
  })))
  return buildExportTabsHtml(rendered)
}

export function exportDocumentStyle() {
  return `
    html,body{height:100%;}body{font-family:-apple-system,BlinkMacSystemFont,"Noto Sans SC","PingFang SC","Microsoft YaHei",sans-serif;color:#172033;margin:0;line-height:1.85;background:#fff;overflow:hidden;}
    .export-document{box-sizing:border-box;max-width:920px;height:100%;margin:0 auto;padding:28px 34px 18px;display:flex;flex-direction:column;min-height:0;}.export-document-head{flex:0 0 auto;}.markdown{display:flex;flex:1 1 auto;min-height:0;flex-direction:column;overflow:auto;}.export-video-meta{display:flex;flex-wrap:wrap;gap:6px 18px;margin:0 0 14px;}.export-video-meta div{display:flex;gap:5px;font-size:12px;color:#5d6572;}.export-video-meta dt{font-weight:700;color:#7a8391;}.export-video-meta dd{margin:0;color:#374151;}
    h1{font-size:26px;line-height:1.35;margin:0 0 18px;font-weight:800;color:#111827;}
    h2{font-size:20px;border-top:1px solid #e3e6ea;padding-top:16px;margin:30px 0 12px;color:#172033;}
    h3{font-size:16px;margin:20px 0 8px;color:#263244;}
    p,li{font-size:15px;} ul,ol{padding-left:24px;}
    strong{font-weight:800;color:#111827;} em{color:#4b5563;}
    blockquote,.point-quote,.kquote{color:#5a6473;border-left:3px solid #fb7299;background:#fff5f8;padding:9px 14px;margin:12px 0;border-radius:0 8px 8px 0;}
    table{width:100%;border-collapse:collapse;margin:14px 0 18px;font-size:13px;}
    th,td{border:1px solid #d7dbe2;padding:8px 12px;text-align:left;vertical-align:top;}
    th{background:#f6f7f9;color:#111827;font-weight:750;} tr:nth-child(even) td{background:#fbfcfd;}
    code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;background:#f2f3f5;border-radius:4px;padding:2px 5px;color:#d6336c;}
    pre{background:#1f2430;color:#edf2ff;border-radius:10px;padding:14px 16px;overflow:auto;}
    .finance-up{color:#d9363e;font-weight:700;} .finance-down{color:#0f8f4d;font-weight:700;}
    .transcript-row{display:flex;gap:10px;margin:3px 0;} .transcript-time,.summary-time-link{color:#00aeec;}
    .pill,.mini-tag{display:inline-block;border:1px solid #e3e6ea;border-radius:999px;padding:2px 7px;margin:0 4px 4px 0;font-size:12px;color:#4b5563;background:#f8fafc;}
    .export-footer{flex:0 0 auto;margin-top:12px;padding-top:10px;border-top:1px solid #e3e6ea;color:#6b7280;font-size:12px;}
    .analysis-export-tabs{display:flex;flex:1 1 auto;min-height:0;flex-direction:column;}.export-tabbar{flex:0 0 auto;display:flex;gap:8px;flex-wrap:wrap;margin:8px 0 12px;}
    .analysis-export-tabs>input{position:absolute;inline-size:1px;block-size:1px;opacity:0;pointer-events:none;}
    .export-tabbar label{display:inline-block;cursor:pointer;border:1px solid #d7dbe2;background:#fff;border-radius:6px;padding:6px 10px;color:#4b5563;}
    .export-tab-panels{flex:1 1 auto;min-height:0;overflow:auto;padding-right:4px;}.export-tab-panel{display:none;}
    .export-tab-panel.on{display:block;}
    .analysis-export-meta{display:flex;flex-wrap:wrap;gap:6px 12px;margin:0 0 18px;color:#61666d;font-size:12px;}
    .analysis-export-meta span{padding:3px 8px;border-radius:999px;background:#f6f7f9;}
    .correction-notes{list-style:none;margin:0;padding:0;overflow-wrap:anywhere}
    .correction-note{padding:7px 0;margin:0}.correction-note+.correction-note{border-top:1px solid #e6e8ef}
    .correction-kind{display:inline-block;padding:1px 7px;border-radius:5px;background:#e4edf9;color:#365478;font-size:12px;font-weight:700}
    .correction-kind-uncertain{background:#faedce;color:#745416}
    .correction-note dl{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:2px 10px;margin:5px 0 0}
    .correction-note dt{color:#606775;font-size:12px;font-weight:650}.correction-note dd{margin:0;white-space:pre-wrap}
    .analysis-export-body,.analysis-export-components{margin:20px 0;}
    .analysis-export-components>h3,.analysis-export-body>h3{font-size:16px;margin-bottom:10px;}
    .analysis-export-component{border:1px solid #dfe4ea;border-radius:10px;padding:14px 16px;margin:12px 0;background:#fcfdff;}
    .analysis-export-component.nested{margin:12px 0 0;border-style:dashed;background:#fff;}
    .analysis-export-component>header{display:flex;align-items:baseline;justify-content:space-between;gap:8px;padding-bottom:8px;margin-bottom:10px;border-bottom:1px solid #edf0f3;font-weight:750;}
    .analysis-export-component>header small{font-size:12px;color:#6b7280;font-weight:500;}
    .analysis-export-intro,.analysis-export-fallback{color:#4b5563;margin:0 0 10px;}
    .analysis-export-component-item{border-left:3px solid #f6b3c7;padding:6px 0 6px 12px;margin:10px 0;}
    .analysis-export-component-item h5{font-size:13px;margin:0 0 6px;color:#4b5563;}
    .analysis-export-fields{display:grid;grid-template-columns:minmax(88px,auto) 1fr;gap:5px 12px;margin:0;}
    .analysis-export-fields dt{font-size:12px;color:#6b7280;}
    .analysis-export-fields dd{margin:0;min-width:0;}
    .analysis-export-list{margin:0;padding-left:18px;}.analysis-export-list li{font-size:inherit;}
    .analysis-export-empty{color:#6b7280;font-style:italic;}
    .analysis-export-component footer{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px;}
    .analysis-export-component footer span{font-size:11px;color:#6b7280;background:#f2f3f5;border-radius:999px;padding:2px 7px;}
    .component-card{--line:#e3e5e7;--line-2:#f1f2f3;--surface:#fff;--surface-2:#f6f7f8;--t1:#18191c;--t2:#61666d;--t3:#9499a0;--pink:#fb7299;--pink-soft:#ffeef3;--pink-press:#e85d86;--blue:#00aeec;--green:#2f9e44;--amber:#f59f00;--red:#f85f4e;--purple:#8b5cf6;margin:12px 0;border:1px solid var(--line);border-radius:12px;background:var(--surface);padding:18px 22px;min-width:0;}
    .cc-is-nested{margin:10px 0 0;border-radius:8px;padding:12px;}.cc-head{display:flex;align-items:baseline;justify-content:space-between;gap:10px;padding-bottom:11px;margin-bottom:14px;border-bottom:1px solid #f0f1f2;}.cc-title{font-size:17px;font-weight:800;color:var(--t1);}.cc-intro,.cc-fallback{font-size:13px;line-height:1.65;color:var(--t2);margin-bottom:12px;}.cc-refs{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px;}.cc-ref-chip{font-size:11px;color:var(--t3);background:var(--surface-2);border:1px solid var(--line-2);padding:2px 8px;border-radius:999px;}.component-meta{margin:4px 0 0;font-size:12px;line-height:1.6;color:var(--t3);}
    .insight-list,.ev-list,.pairs,.generic-parallel{display:grid;gap:10px;}.insight-item{max-width:min(680px,100%);justify-self:center;padding:14px 20px;border-top:2px solid var(--pink);border-bottom:2px solid #fbc6d5;outline:1px solid #ffd4df;outline-offset:3px;background:#fffdfd;text-align:center;}.insight-statement{margin:0;font-size:15px;font-weight:700;line-height:1.7;}.insight-explanation{margin:6px 0 0;font-size:13px;color:var(--t2);}.insight-conditions{margin:6px 0 0;font-size:12px;color:var(--t3);}
    .chain{display:flex;flex-direction:column;}.chain-link{border:1px solid var(--line);border-left:4px solid var(--pink);border-radius:10px;background:var(--surface);overflow:hidden;}.chain-label{padding:8px 12px;background:var(--pink-soft);border-bottom:1px solid var(--line);font-size:13px;font-weight:700;}.chain-fields{padding:4px 12px 10px;}.chain-field{display:grid;grid-template-columns:44px minmax(0,1fr);gap:10px;align-items:start;padding-top:8px;}.chain-tag{font-size:11px;font-weight:700;text-align:center;padding:2px 0;border-radius:6px;color:#fff;}.tag-cause{background:var(--pink)}.tag-mech{background:#3b82f6}.tag-result{background:#10b981}.chain-text{font-size:13px;line-height:1.65;}.chain-arrow{align-self:center;color:var(--pink);font-size:18px;line-height:1;padding:4px 0;}
    .tl{display:grid;}.tl-item{display:grid;grid-template-columns:20px minmax(0,1fr);}.tl-rail{position:relative;display:flex;justify-content:center;}.tl-rail:before{content:'';position:absolute;top:0;bottom:0;width:2px;background:#dce5e8}.tl-item:first-child .tl-rail:before{top:6px}.tl-item:last-child .tl-rail:before{bottom:calc(100% - 9px)}.tl-dot{position:relative;z-index:1;margin-top:5px;width:9px;height:9px;border-radius:50%;background:var(--blue)}.tl-item:nth-child(even) .tl-dot{background:var(--pink)}.tl-content{padding-bottom:15px}.tl-head{display:flex;flex-wrap:wrap;gap:7px;align-items:baseline}.tl-stage,.tl-title{font-size:13px;font-weight:700}.tl-desc{margin:4px 0 0;font-size:13px;line-height:1.65;}
    .steps{position:relative;display:grid;gap:4px;margin-left:3px}.steps:before{content:'';position:absolute;left:10px;top:16px;bottom:16px;border-left:2px solid #fbc6d5}.step{position:relative;display:grid;grid-template-columns:24px minmax(0,1fr);gap:12px;align-items:start;padding:4px 0 12px}.step-num{z-index:1;display:flex;align-items:center;justify-content:center;width:22px;height:22px;border-radius:50%;background:var(--pink-soft);color:var(--pink-press);font-size:12px;font-weight:900}.step-title{margin:2px 0 4px;font-size:14px}.step-action{margin:0;font-size:13px;line-height:1.65;}
    .matrix-scroll{overflow-x:auto}.matrix{border-collapse:separate;border-spacing:0;width:100%;min-width:320px;font-size:13px;border:1px solid #b8d9e7;border-radius:10px;overflow:hidden}.matrix th,.matrix td{border-right:1px solid #e7eff2;border-bottom:1px solid #e7eff2;padding:10px 12px;text-align:left;line-height:1.6}.matrix tr>*:last-child{border-right:0}.matrix tbody tr:last-child>*{border-bottom:0}.matrix thead th{background:#eaf6fb;font-size:12px;color:#397895;white-space:nowrap}.matrix-object{background:#f3fbfe;color:#216b8d;font-weight:700;white-space:nowrap}
    .roles{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px}.role-card{min-width:0;border:1px solid #cfe4ec;border-radius:8px;background:linear-gradient(135deg,#f5fcff,#fff 68%);padding:13px 14px}.role-head{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}.role-name{font-size:15px;font-weight:700;color:#216b8d}.role-identity{font-size:11px;color:#6366f1;background:#eef2ff;padding:1px 7px;border-radius:999px}.role-function{margin:6px 0 0;font-size:13px;line-height:1.65}.ev-item{--ev-state:#e3e5e7;border-left:7px solid var(--ev-state);background:linear-gradient(90deg,#f8f9fa,#fff 45%);padding:12px 14px}.ev-main{display:grid;grid-template-columns:auto minmax(0,1fr);gap:10px}.ev-badge{font-size:12px;font-weight:800}.ev-claim{margin:2px 0 0;font-size:13px;font-weight:700}.ev-explanation{margin:4px 0 0;font-size:13px;color:var(--t2)}.ev-verified{--ev-state:var(--green)}.ev-supported{--ev-state:var(--blue)}.ev-uncertain{--ev-state:var(--amber)}.ev-disputed{--ev-state:var(--red)}.ev-opinion{--ev-state:var(--purple)}
    .pair-grid{display:grid;grid-template-columns:minmax(0,1fr) minmax(min-content,max-content) minmax(0,1fr);gap:10px;align-items:stretch}.pair-cell{min-width:0;border-top:4px solid var(--pink);background:#fff6f8;padding:10px 12px}.pair-right{border-color:var(--blue);background:#f2fbfe}.pair-label{font-size:13px;font-weight:700;margin-bottom:4px}.pair-content{margin:0;font-size:13px;line-height:1.65;color:var(--t2);overflow-wrap:anywhere}.pair-relation{display:flex;align-items:center;justify-content:center;max-width:24ch}.pair-relation span{font-size:11px;font-weight:700;color:var(--t2);background:var(--surface-2);border:1px solid var(--line);padding:3px 8px;border-radius:999px;text-align:center}.generic-progression{display:flex;align-items:stretch;gap:10px;padding:9px 2px;border-bottom:1px solid #dce5e8}.gp-node{flex:1;min-width:0;font-size:13px;line-height:1.65}.gp-node b{display:block}.gp-node span{color:var(--t2)}.gp-arrow{align-self:center;color:var(--blue);font-size:19px}.gpa-object{display:grid;grid-template-columns:minmax(min-content,max-content) minmax(0,1fr);column-gap:10px;border-top:1px solid var(--line);padding-top:9px}.gpa-object:first-child{border-top:0;padding-top:0}.gpa-object h4{margin:0;max-width:26ch;color:#216b8d;font-size:14px}.gpa-object dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:6px 12px;margin:0}.gpa-field dt{color:var(--t3);font-size:11px;font-weight:700}.gpa-field dd{margin:2px 0 0;color:var(--t2);font-size:13px;overflow-wrap:anywhere}
    .concept-collection{border:1px solid var(--line);border-radius:9px;overflow:hidden}.concept-tabs{display:flex;flex-wrap:wrap;gap:7px;padding:10px;border-bottom:1px solid #edf0f2}.concept-tab{border:1px solid var(--line);border-radius:999px;background:var(--surface);color:var(--t1);padding:6px 11px;font:inherit;font-size:13px;font-weight:700}.concept-tab.active{border-color:var(--pink);background:#fff0f4;color:var(--pink-press)}.concept-panel{display:none;background:#f8fbfc;padding:13px;min-height:96px}.concept-panel.active{display:block}.concept-panel h4{margin:0;font-size:14px}.concept-panel p{margin:5px 0 0;color:var(--t2);font-size:13px;line-height:1.7}.asset-card-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:10px}.asset-analysis-card{border:1px solid var(--line);border-radius:10px;padding:13px;background:#fff}.asset-analysis-card header{display:flex;justify-content:space-between;gap:8px}.asset-analysis-card p{margin:6px 0 0;font-size:12px;line-height:1.6}.asset-position-badge{border-radius:999px;padding:3px 7px;font-size:11px;font-weight:700;background:#f1f2f3;color:#6b7280;white-space:nowrap}.cc-unresolved{margin:12px 0;font-size:13px;line-height:1.7}.cc-unresolved-title{margin:0 0 4px;font-size:12px;font-weight:700;color:var(--t3)}
    @media(max-width:680px){.component-card{padding:14px 16px}.chain-field,.gpa-object,.ev-main{grid-template-columns:1fr;gap:5px}.chain-tag{justify-self:start;padding:2px 8px}.pair-grid{grid-template-columns:1fr}.pair-relation{justify-content:flex-start;max-width:none}.generic-progression{flex-direction:column;gap:6px;border-left:2px solid #dce5e8;border-bottom:0;padding-left:10px}.gp-arrow{align-self:flex-start;transform:rotate(90deg)}.roles{grid-template-columns:1fr}}
    .point-card{border:1px solid #e3e6ea;border-radius:10px;padding:14px 16px;margin:12px 0;background:#fff;}
    .point-head{display:flex;gap:8px;font-size:12px;color:#61666d;margin-bottom:6px;}
    .point-title{font-size:15px;font-weight:700;display:block;margin-bottom:6px;}
    .point-meta{display:flex;flex-wrap:wrap;gap:6px 12px;font-size:12px;color:#61666d;margin-bottom:8px;}
    .point-body{white-space:pre-wrap;margin:0 0 8px;}
    .point-quote{border-left:3px solid #fb7299;background:#fff5f8;padding:8px 12px;margin:8px 0;border-radius:0 8px 8px 0;color:#5a6473;}
    .related-card{display:block;border:1px solid #e3e6ea;border-radius:8px;padding:10px 12px;margin:8px 0;text-decoration:none;color:inherit;}
    .cmp-row{display:flex;align-items:center;gap:8px;border:1px solid #e3e6ea;border-radius:8px;padding:10px 12px;margin:8px 0;background:#fff;}
    .cmp-badge{font-size:11px;border-radius:4px;padding:2px 6px;background:#f2f3f5;}
  `
}

function exportFooterHtml() {
  return `<div class="export-footer">${escapeHtml(EXPORT_FOOTER_TEXT)}</div>`
}

function exportVideoMetaHtml(meta = {}) {
  const rows = [
    ['作者', meta.creator],
    ['发布时间', meta.publishedAt],
    ['分类', meta.category],
  ].filter(([, value]) => String(value || '').trim())
  if (!rows.length) return ''
  return `<dl class="export-video-meta">${rows.map(([label, value]) => `<div><dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value)}</dd></div>`).join('')}</dl>`
}

export function buildStandaloneHtml(title, innerHtml, meta = {}) {
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8" /><title>${escapeHtml(title)}</title><style>${exportDocumentStyle()}</style></head><body><main class="export-document"><header class="export-document-head"><h1>${escapeHtml(title)}</h1>${exportVideoMetaHtml(meta)}</header><div class="markdown">${innerHtml}</div>${exportFooterHtml()}</main></body></html>`
}

export function downloadText(filename, text, mime = 'text/plain;charset=utf-8') {
  const blob = new Blob([text], { type: mime })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(a.href), 1500)
}

export async function copyShareUrl(url) {
  try {
    await navigator.clipboard.writeText(url)
    return true
  } catch (_error) {
    // ignore
  }
  try {
    const input = document.createElement('input')
    input.value = url
    input.setAttribute('readonly', 'readonly')
    input.style.position = 'fixed'
    input.style.left = '-9999px'
    document.body.appendChild(input)
    input.select()
    const ok = document.execCommand('copy')
    input.remove()
    if (ok) return true
  } catch (_error) {
    // ignore
  }
  window.prompt('当前浏览器不允许自动复制，请手动复制：', url)
  return false
}

export function openStandaloneHtml(title, innerHtml) {
  openHtmlDocument(buildStandaloneHtml(title, innerHtml))
}

/** 打开调用方已经构建好的完整 HTML，保证预览和下载可以使用同一份字节内容。 */
export function openHtmlDocument(fullHtml) {
  if (!fullHtml) return
  const url = URL.createObjectURL(new Blob([fullHtml], { type: 'text/html;charset=utf-8' }))
  window.open(url, '_blank')
  setTimeout(() => URL.revokeObjectURL(url), 60000)
}

export function getActivePanelHtml(contentRef) {
  if (!contentRef) return ''
  const panel = contentRef.querySelector('.panel')
  if (!panel) return ''
  if (panel.querySelector?.('.guide, .timeline')) {
    // 导出保留完整笔记和时间文字，移除只能在阅读器中使用的按钮。
    const copy = panel.cloneNode(true)
    copy.querySelectorAll('.timeline details').forEach(row => { row.open = true })
    copy.querySelectorAll('.timeline header button').forEach(button => button.remove())
    copy.querySelectorAll('.guide button, .timeline button').forEach(button => {
      button.replaceWith(button.textContent.replace(/ ↗$/, '') + ' ')
    })
    return copy.innerHTML
  }
  return panel.innerHTML
}

export function safeBaseName(title) {
  return String(title || '导出').slice(0, 60).replace(/[/\\:*?"<>|]/g, '_')
}

function renderRelatedHtml(videos) {
  if (!videos?.length) return '<p>暂无相关视频</p>'
  return videos
    .map(
      (v) =>
        `<div class="related-card"><strong>${escapeHtml(v.title)}</strong><br/><span>${escapeHtml(v.creator_name || '未知 UP 主')}</span></div>`,
    )
    .join('')
}

// 与 StructuredSummary 的七字段保持一致，只导出已有要点，不从正文补造。
const SUMMARY_POINT_FIELDS = ['主题', '背景', '视频结构', '逻辑来源', '核心论点', '例子细节', '视频关键论点']

function hasReadableSummaryPoint(value) {
  if (typeof value === 'string') return Boolean(value.trim())
  if (Array.isArray(value)) return value.some(hasReadableSummaryPoint)
  if (value && typeof value === 'object') {
    return Object.entries(value).some(([key, item]) => Boolean(key.trim()) && hasReadableSummaryPoint(item))
  }
  return false
}

function summaryPointSections(d) {
  const data = overviewSummaryData(d.formalSummary)
  if (!data || typeof data !== 'object' || Array.isArray(data)) return []
  return SUMMARY_POINT_FIELDS.map((label) => {
    const value = data[label]
    const lines = Array.isArray(value)
      ? value.filter(hasReadableSummaryPoint)
      : typeof value === 'string'
        ? value.split(/\n/).map((line) => line.trim()).filter(Boolean)
        : value && typeof value === 'object'
          ? Object.entries(value).filter(([key, item]) => Boolean(key.trim()) && hasReadableSummaryPoint(item)).map(([key, item]) => `${key}：${typeof item === 'string' ? item : JSON.stringify(item)}`)
          : []
    return { label, lines }
  }).filter((section) => section.lines.length > 0)
}

export function buildTabHtml(key, d) {
  if (key === 'overview') {
    // 概览中的专题解读需要异步构建锚点计划；详情页导出入口会直接调用
    // buildOverviewExportTabsHtml，避免在这个旧同步兜底里把 Promise 当作正文。
    return ''
  }
  if (key === 'points') {
    const sections = summaryPointSections(d)
    return sections.length
      ? sections.map(({ label, lines }) => `<section><h3>${escapeHtml(label)}</h3>${lines.map((line) => `<p>${escapeHtml(typeof line === 'object' ? JSON.stringify(line) : String(line))}</p>`).join('')}</section>`).join('')
      : '<p>尚未生成要点速览，需先完成全文梳理。</p>'
  }
  if (key === 'quick') {
    const md = d.paragraphSummaryMarkdown || d.paragraphSummary?.content_markdown || d.quickSummary?.content_markdown || ''
    return md ? renderMarkdownLite(md) : '<p>暂无分段概要</p>'
  }
  if (key === 'formal') {
    const md = d.formalSummary?.content_markdown || d.formalSummary?.content_text || ''
    return md ? renderMarkdownLite(md) : '<p>暂无全文梳理</p>'
  }
  if (key === 'analysis') {
    const md = d.currentAnalysis?.content_markdown || ''
    return md ? renderMarkdownLite(md) : '<p>暂无专题解读</p>'
  }
  if (key === 'transcript') {
    if (d.transcriptSegments?.length) {
      return d.transcriptSegments
        .map(
          (seg) =>
            `<div class="transcript-row"><span class="transcript-time">${escapeHtml(formatTimestamp(seg.from ?? seg.start ?? 0))}</span><span>${escapeHtml(seg.text || seg.content || '')}</span></div>`,
        )
        .join('')
    }
    const text = d.transcript?.content_text
    return text ? `<pre>${escapeHtml(text)}</pre>` : '<p>暂无字幕</p>'
  }
  if (key === 'related') {
    return renderRelatedHtml(d.relatedVideos)
  }
  return '<p>暂无内容</p>'
}

export function getOverviewSelectedTabs(selected, d) {
  const requested = new Set(selected || [])
  return OVERVIEW_EXPORT_TABS
    .map((tab) => tab.key)
    .filter((key) => requested.has(key) && isOverviewExportAvailable(key, d))
}

/** 概览只以当前内存中可见的资料判断；专题解读绝不回退或展开 analyses 历史列表。 */
export function isOverviewExportAvailable(key, d) {
  if (key === 'points') return summaryPointSections(d).length > 0
  if (key === 'quick') return Boolean(d.paragraphSummaryMarkdown || d.paragraphSummary?.overview || d.quickSummary)
  if (key === 'formal') return Boolean(d.formalSummary)
  if (key === 'analysis') return Boolean(d.currentAnalysis)
  if (key === 'transcript') return Boolean(d.transcript || d.transcriptSegments?.length)
  return false
}

/**
 * 概览页的内容统一使用页签外壳。专题解读只取正在阅读的 currentAnalysis，
 * 以同一份正文、来源、结构状态和组件导出，不访问 d.analyses 历史版本。
 */
export async function buildOverviewExportTabsHtml(selected, d) {
  const tabs = (await Promise.all(getOverviewSelectedTabs(selected, d).map(async (key) => {
    const option = OVERVIEW_EXPORT_TABS.find((item) => item.key === key)
    if (key === 'analysis') {
      const current = d.currentAnalysis
      if (!current) return null
      return {
        label: option?.label || DETAIL_TAB_LABELS.analysis,
        html: await renderAnalysisExportContent({
          label: option?.label || DETAIL_TAB_LABELS.analysis,
          content: current.content_markdown || '',
          source: current,
        }),
      }
    }
    return {
      label: option?.label || DETAIL_TAB_LABELS[key] || key,
      html: buildTabHtml(key, d),
    }
  }))).filter(Boolean)
  return buildExportTabsHtml(tabs)
}

export function currentExportHtml(contentRef, activeTab, d) {
  if (activeTab === 'overview') return ''
  const panelHtml = getActivePanelHtml(contentRef)
  if (panelHtml) return panelHtml
  return buildTabHtml(activeTab, d)
}
