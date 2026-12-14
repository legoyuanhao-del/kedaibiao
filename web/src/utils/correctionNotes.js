export const CORRECTION_NOTES_TYPE = 'correction_notes'
export const CORRECTION_NOTES_TITLE = '校对与纠错'

const labels = { correction: '纠正', uncertain: '待核实' }

function normalizeNotes(notes) {
  if (!Array.isArray(notes)) return []
  return notes
    .filter(note => typeof note?.kind === 'string' && Object.hasOwn(labels, note.kind)
      && typeof note.original === 'string' && note.original.trim()
      && typeof note.explanation === 'string' && note.explanation.trim())
    .slice(0, 3)
    .map(({ kind, original, explanation }) => ({ kind, original: original.trim(), explanation: explanation.trim() }))
}

export function correctionNotesCard(structure) {
  if (structure?.status && !['completed', 'partial'].includes(structure.status)) return null
  const items = normalizeNotes(structure?.correction_notes)
  return items.length ? { type: CORRECTION_NOTES_TYPE, title: CORRECTION_NOTES_TITLE, items } : null
}

function escapeText(value) {
  return value.replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]))
}

// 附注来自字幕和分析输出，只展示纯文本。网页、离线 HTML 和插件共用这一份内容。
export function renderCorrectionNotes(items) {
  const notes = normalizeNotes(items)
  if (!notes.length) return ''
  return `<ul class="correction-notes">${notes.map(({ kind, original, explanation }) => `
    <li class="correction-note">
      <span class="correction-kind correction-kind-${kind === 'uncertain' ? 'uncertain' : 'correction'}">${labels[kind]}</span>
      <dl><dt>字幕原话</dt><dd>${escapeText(original)}</dd><dt>说明</dt><dd>${escapeText(explanation)}</dd></dl>
    </li>`).join('')}</ul>`
}
