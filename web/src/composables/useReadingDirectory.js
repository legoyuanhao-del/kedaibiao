import { ref, watch, nextTick, onMounted, onUnmounted, onActivated, onDeactivated, getCurrentInstance } from 'vue'

// 从已渲染正文取标题，兼容 Markdown 与组件化专题；不解析或改写文章源。
export function useReadingDirectory({ contentRef, enabled, sourceKey }) {
  const entries = ref([])
  const currentId = ref('')
  const prefix = `reading-${getCurrentInstance()?.uid || 0}`
  let observer, resizeObserver, frame = 0, listening = false, generation = 0
  let elements = []

  function offset() {
    const mobile = window.matchMedia('(max-width: 767px)').matches
    const selectors = mobile ? ['[data-mobile-detail-header]', '.mobile-detail-tabs'] : ['.nav', '.sticky-head']
    return selectors.reduce((bottom, selector) => {
      const element = document.querySelector(selector)
      if (!element?.getClientRects().length) return bottom
      // 页面顶部尚未吸顶时会有额外文档间距；定位按吸顶后的top+高度计算。
      const top = Number.parseFloat(getComputedStyle(element).top) || 0
      return Math.max(bottom, top + element.getBoundingClientRect().height)
    }, 0) + 16
  }
  function updateCurrent() {
    const visible = elements.filter(element => element.getClientRects().length)
    const before = visible.filter(element => element.getBoundingClientRect().top <= offset() + 8)
    currentId.value = (before.at(-1) || visible[0])?.id || ''
  }
  function read() {
    elements = enabled.value ? [...(contentRef.value?.querySelectorAll('h1,h2,h3,h4,h5,h6') || [])]
      .filter(element => !element.closest('.raw-md, [data-reading-original], .mobile-original-material')) : []
    const minLevel = Math.min(...elements.map(element => Number(element.tagName.slice(1))))
    const usedIds = new Set()
    entries.value = elements.map((element, index) => {
      const label = element.cloneNode(true)
      label.querySelectorAll('button, [aria-hidden="true"]').forEach(node => node.remove())
      // 重复标题按正文位置得到不同锚点，重新渲染后不保留旧节点。
      if (!element.id || usedIds.has(element.id)) element.id = `${prefix}-${index}`
      usedIds.add(element.id)
      return { id: element.id, title: label.textContent.trim(), level: Number(element.tagName.slice(1)), depth: Number(element.tagName.slice(1)) - minLevel }
    }).filter(item => item.title)
    updateCurrent()
  }
  function schedule() {
    cancelAnimationFrame(frame)
    frame = requestAnimationFrame(read)
  }
  async function observe() {
    const visit = ++generation
    observer?.disconnect()
    resizeObserver?.disconnect()
    elements = []
    entries.value = []
    currentId.value = ''
    await nextTick()
    if (visit !== generation || !listening) return
    read()
    if (!contentRef.value || !enabled.value) return
    observer = new MutationObserver(schedule)
    observer.observe(contentRef.value, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['class', 'open'] })
    resizeObserver = new ResizeObserver(updateCurrent)
    resizeObserver.observe(contentRef.value)
  }
  async function navigate(id) {
    const visit = generation
    const target = elements.find(element => element.id === id)
    if (!target || !contentRef.value?.contains(target)) return
    // 章节折起时先展开所属的一级章节，再定位小节。
    for (const button of contentRef.value.querySelectorAll('.analysis-fold-toggle[aria-expanded="false"]')) {
      const heading = button.closest('h2')
      if (!heading || !(heading.compareDocumentPosition(target) & Node.DOCUMENT_POSITION_FOLLOWING)) continue
      const next = elements.find(element => element.tagName === 'H2' && (heading.compareDocumentPosition(element) & Node.DOCUMENT_POSITION_FOLLOWING))
      if (!next || (target.compareDocumentPosition(next) & Node.DOCUMENT_POSITION_FOLLOWING)) button.click()
    }
    for (let parent = target.parentElement; parent && parent !== contentRef.value; parent = parent.parentElement) {
      if (parent.tagName === 'DETAILS') parent.open = true
    }
    await nextTick()
    if (visit !== generation || !enabled.value || !contentRef.value?.contains(target)) return
    target.tabIndex = -1
    target.focus({ preventScroll: true })
    window.scrollTo({ top: Math.max(0, window.scrollY + target.getBoundingClientRect().top - offset()), behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' })
    currentId.value = id
  }
  function start() {
    if (listening) return
    listening = true
    window.addEventListener('scroll', updateCurrent, { passive: true })
    window.addEventListener('resize', schedule)
    observe()
  }
  function stop() {
    listening = false
    generation++
    observer?.disconnect()
    resizeObserver?.disconnect()
    cancelAnimationFrame(frame)
    window.removeEventListener('scroll', updateCurrent)
    window.removeEventListener('resize', schedule)
  }
  watch([contentRef, enabled, sourceKey], observe, { flush: 'post' })
  onMounted(start)
  onActivated(start)
  onDeactivated(stop)
  onUnmounted(stop)
  return { entries, currentId, navigate, refresh: read }
}
