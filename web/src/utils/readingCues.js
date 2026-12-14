// 提示只运行一遍；不接管滚动、路由或内容展开状态。
const running = new WeakMap()
const cues = {
  underline: { duration: 240, frames: [{ transform: 'scaleX(0)' }, { transform: 'scaleX(1)' }] },
  locate: { duration: 850, frames: [{ backgroundColor: 'var(--ui-secondary-soft, #e1eee8)', boxShadow: 'inset 3px 0 var(--ui-second, #137566)' }, { backgroundColor: 'transparent', boxShadow: 'inset 0 0 transparent' }] },
  collapse: { duration: 120, frames: [{ opacity: 1 }, { opacity: 0.6 }] },
  fold: { duration: 160, frames: [{ transform: 'rotate(-90deg)' }, { transform: 'rotate(0)' }] },
  reveal: { duration: 210, frames: [{ opacity: 0.65, transform: 'translateY(-3px)' }, { opacity: 1, transform: 'translateY(0)' }] },
  focus: { duration: 800, frames: [{ outline: '2px solid var(--ui-second, #137566)', outlineOffset: '4px' }, { outline: '1px solid transparent', outlineOffset: '2px' }] },
  page: { duration: 380, frames: [{ boxShadow: 'inset 0 2px var(--ui-second, #137566)' }, { boxShadow: 'inset 0 0 transparent' }] },
}
export function stopReadingCue(element) { running.get(element)?.() }
export function readingCue(element, kind) {
  stopReadingCue(element)
  const cue = cues[kind]
  const media = globalThis.matchMedia?.('(prefers-reduced-motion: reduce)')
  if (!element?.isConnected || !element.animate || !cue || media?.matches) return
  const animation = element.animate(cue.frames, { duration: cue.duration, easing: 'ease-out', iterations: 1 })
  const cancel = () => { animation.cancel(); cleanup() }
  function cleanup() {
    media?.removeEventListener?.('change', onPreference)
    if (running.get(element) === cancel) running.delete(element)
  }
  function onPreference(event) { if (event.matches) cancel() }
  running.set(element, cancel)
  media?.addEventListener?.('change', onPreference)
  animation.finished?.then(cleanup, cleanup)
  return cancel
}
