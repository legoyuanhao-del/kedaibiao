import { readingCue, stopReadingCue } from '../utils/readingCues.js'
import '../styles/reading-cues.css'
const lines = new WeakMap()
export const vReadingTab = {
  mounted(element, binding) {
    element.classList.add('reading-cue-tab')
    const line = element.ownerDocument.createElement('span')
    line.className = 'reading-cue-underline'
    line.setAttribute('aria-hidden', 'true')
    element.append(line)
    lines.set(element, line)
    line.hidden = !binding.value
  },
  updated(element, binding) {
    const line = lines.get(element)
    if (!line) return
    // Vue 更新按钮文字时可能替换全部子节点。
    if (!element.contains(line)) element.append(line)
    line.hidden = !binding.value
    if (binding.value && !binding.oldValue) readingCue(line, 'underline')
    else if (!binding.value) stopReadingCue(line)
  },
  beforeUnmount(element) { stopReadingCue(lines.get(element)); lines.delete(element) },
}
