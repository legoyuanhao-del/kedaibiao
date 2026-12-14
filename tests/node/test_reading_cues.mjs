import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readingCue, stopReadingCue } from '../../web/src/utils/readingCues.js'

function fixture(reduced = false) {
  const listeners = new Set()
  const media = { matches: reduced, addEventListener: (_type, fn) => listeners.add(fn), removeEventListener: (_type, fn) => listeners.delete(fn) }
  const calls = []
  const element = { isConnected: true, animate(frames, options) {
    const animation = { cancelled: false, cancel() { this.cancelled = true }, finished: new Promise(() => {}) }
    calls.push({ frames, options, animation }); return animation
  } }
  return { element, calls, media, listeners }
}

test('重复定位取消旧提示，每次只运行一遍且不接管滚动', () => {
  const saved = globalThis.matchMedia
  const f = fixture(); globalThis.matchMedia = () => f.media
  try {
    readingCue(f.element, 'locate'); readingCue(f.element, 'locate')
    assert.equal(f.calls.length, 2)
    assert.equal(f.calls[0].animation.cancelled, true)
    assert.equal(f.calls[1].options.iterations, 1)
    assert.equal(f.listeners.size, 1)
    stopReadingCue(f.element)
    assert.equal(f.calls[1].animation.cancelled, true)
    assert.equal(f.listeners.size, 0)
  } finally { globalThis.matchMedia = saved }
})
test('减少动态效果：默认不启动，系统中途开启也立即取消', () => {
  const saved = globalThis.matchMedia
  const f = fixture(true); globalThis.matchMedia = () => f.media
  try {
    readingCue(f.element, 'reveal'); assert.equal(f.calls.length, 0)
    f.media.matches = false
    readingCue(f.element, 'page'); assert.equal(f.calls.length, 1)
    for (const fn of [...f.listeners]) fn({ matches: true })
    assert.equal(f.calls[0].animation.cancelled, true)
    assert.equal(f.listeners.size, 0)
    f.element.isConnected = false
    readingCue(f.element, 'reveal'); assert.equal(f.calls.length, 1)
  } finally { globalThis.matchMedia = saved }
})
