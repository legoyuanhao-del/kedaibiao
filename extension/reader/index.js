export { readingGuide } from '../../web/src/utils/readingGuide.js'
export { groupTranscript, readingChapters, searchTranscript, storedReadingChapters, transcriptOriginal, transcriptTime } from '../../web/src/utils/transcriptReading.js'
export { playableMotionCards, createMotionEmbedController } from './motions.js'
// 插件只读阅读入口；不引入展厅样本、网络、账号或业务状态。
import { buildComponentPlan, getStructureComponents } from './component-plan.js'
import { applyNoteInk } from '../../web/src/utils/noteInk.js'
import { renderComponent, bindComponentInteractions } from './component-renderer.js'
import { renderAnalysisRichBody } from './legacy-renderer.js'
import { renderMarkdown as markdown } from './markdown-renderer.js'
export { desktopParagraphOverview } from '../../web/src/utils/paragraphDisplay.js'
const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]))
const wrap = html => `<div class="blih-reading-content"><div class="reading-prose note-reading">${html}</div></div>`
function json(value) { if (typeof value !== 'string') return value; try { return JSON.parse(value) } catch { return null } }
function serialize(value) { const seen = new WeakSet(); try { return JSON.stringify(value, (_, item) => { if (item && typeof item === 'object') { if (seen.has(item)) return '[重复引用]'; seen.add(item) } return item }, 2) ?? '' } catch { return String(value ?? '') } }

function savedStructure(raw) {
  if (raw == null) return ''
  const parsed = json(raw)
  if (parsed && typeof parsed === 'object' && Object.keys(parsed).length === 0) return ''
  const stored = typeof raw === 'string' ? raw : serialize(raw)
  return stored.trim() ? `<details class="original-material" data-reading-original><summary>原始已保存结构</summary><pre class="original-source">${escape(stored)}</pre></details>` : ''
}
export function renderMarkdown(md) { return wrap(markdown(String(md ?? ''))) }
export async function renderAnalysis(analysis) {
  const source = analysis && typeof analysis === 'object' ? analysis : { content_markdown: typeof analysis === 'string' ? analysis : '' }
  const text = String(source.content_markdown || source.content_text || '')
  const normalized = { ...source, content_markdown: text }
  let body = '', plan
  try { plan = await buildComponentPlan(normalized) } catch { plan = null }
  if (plan) {
    if (plan.legacyBody) body = renderAnalysisRichBody(text)
    else if (plan.bodyOnly) body = markdown(plan.markdown || text)
    else body = plan.segments.map(segment => segment.kind === 'md' ? `<div class="markdown-region">${markdown(segment.text)}</div>` : renderComponent(segment.component)).join('')
    if (plan.tail?.length) {
      body += '<aside class="note-appendix" aria-label="笔记附页"><div class="note-divider">笔记附页</div>'
        + plan.tail.map(component => renderComponent(component)).join('') + '</aside>'
    }
    body += (plan.fallbacks || []).map(fallback => `<section class="unresolved-fallback">${fallback.title ? `<h3>${escape(fallback.title)}</h3>` : ''}${fallback.html}</section>`).join('')
  } else if (text.trim()) body = renderAnalysisRichBody(text)
  else {
    const components = getStructureComponents(source)
    body = components ? `<p class="reading-muted">暂无正文，以下为已保存的结构内容。</p>${components.map(component => renderComponent(component)).join('')}` : '<p class="reading-empty">暂无专题解读正文。</p>' + savedStructure(source.content_json)
  }
  if (plan?.ink?.length) {
    const ink = escape(JSON.stringify(plan.ink))
    return wrap(`<div data-note-ink="${ink}">${body}</div>`)
  }
  return wrap(body)
}
const bindings = new WeakMap()
export function bind(root) {
  if (!root?.querySelectorAll) return () => {}
  if (bindings.has(root)) bindings.get(root)()
  const owned = root.matches?.('.blih-reading-content') ? [root] : [...root.querySelectorAll('.blih-reading-content')]
  const cleanups = owned.map(container => {
    container.querySelectorAll('table.md-table').forEach(table => {
      if (table.parentElement?.classList.contains('table-scroll')) return
      const wrapper = table.ownerDocument.createElement('div')
      wrapper.className = 'table-scroll'; wrapper.tabIndex = 0
      wrapper.setAttribute('role', 'region'); wrapper.setAttribute('aria-label', '完整表格，可左右滑动')
      table.before(wrapper); wrapper.append(table)
    })
    container.querySelectorAll('pre.code-block').forEach(pre => { pre.tabIndex = 0; pre.setAttribute('aria-label', '完整代码，可左右滑动') })
    container.querySelectorAll('[data-note-ink]').forEach(page => {
      let ink
      try { ink = JSON.parse(page.dataset.noteInk) } catch { return }
      applyNoteInk(page, ink)
    })
    return bindComponentInteractions(container)
  })
  const cleanup = () => { cleanups.forEach(fn => fn()); if (bindings.get(root) === cleanup) bindings.delete(root) }
  bindings.set(root, cleanup)
  return cleanup
}
