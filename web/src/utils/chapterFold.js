import { readingCue, stopReadingCue } from './readingCues.js'
const pending = new WeakMap()
export function resetChapterFold(button) {
  const timer = pending.get(button)
  if (timer !== undefined) clearTimeout(timer)
  pending.delete(button)
}
export function setChapterExpanded(button, targets, expanded) {
  resetChapterFold(button)
  for (const target of targets) stopReadingCue(target)
  button.setAttribute('aria-expanded', String(expanded))
  button.setAttribute('aria-label', `${expanded ? '收起' : '展开'}本节：${button.dataset.foldTitle || ''}`)
  const icon = button.querySelector('.analysis-fold-icon')
  if (icon) icon.textContent = expanded ? '−' : '+'
  const hide = () => { targets.forEach(node => node.classList.add('analysis-fold-hidden')); pending.delete(button) }
  if (expanded) {
    targets.forEach(node => node.classList.remove('analysis-fold-hidden'))
    readingCue(targets[0], 'reveal')
  } else if (globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches) hide()
  else {
    readingCue(targets[0], 'collapse')
    pending.set(button, setTimeout(hide, 130))
  }
  readingCue(icon, 'fold')
}
