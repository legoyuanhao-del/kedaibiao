import { mobileReadingTab, MOBILE_READING_TABS } from '@/utils/topicReadingTabs.js'
import { ref, reactive, computed, watch, nextTick, onMounted, onUnmounted, onActivated, onDeactivated } from 'vue'

// 只管理阅读位置与手机导航，不请求数据、不改变版本的可见范围。
export function useMobileDetailNavigation({ detail, videoKey, route, contentRef, transcriptRef, versionIndex, rootRef }) {
  const isMobile = ref(typeof window !== 'undefined' && window.matchMedia('(max-width: 767px)').matches)
  const menu = ref(false)
  const directory = ref(false)
  const expanded = ref(false)
  const tools = ref(false)
  const compact = ref(false)
  const headings = ref([])
  const bookmark = ref(null)
  const primary = computed(() => ['points', 'quick', 'transcript'].includes(detail.activeTab) ? 'materials' : detail.activeTab)
  let epoch = 0
  let observer
  let resizeObserver
  let media
  let listening = false
  let frame = 0
  const key = () => String(videoKey.value || '')
  const reduced = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches
  function close() { menu.value = false; directory.value = false }
  function outside(event) {
    if (!event.target?.closest?.('[data-mobile-detail-header], .mobile-detail-tabs, [data-mobile-directory]')) close()
  }
  function onKey(event) { if (event.key === 'Escape') close() }
  function onScroll() {
    compact.value = window.scrollY > 80
    // 页内跳转和目录自身滚动均不能收起目录；只收起临时更多菜单。
    menu.value = false
  }
  function updateHeadings() {
    headings.value = [...(contentRef.value?.querySelectorAll('h1,h2,h3,h4,h5') || [])]
      .filter(el => !el.closest('[data-reading-original]') && !el.closest('details:not([open])') && el.getClientRects().length)
      .map((el, index) => ({ element: el, label: el.textContent.trim(), index }))
      .filter(item => item.label)
  }
  function measureChrome() {
    const root = rootRef?.value
    if (!root || !isMobile.value) return
    const selectors = ['[data-mobile-detail-header]', '.mobile-detail-tabs', '.subtab-bar', '.mobile-material-tabs', '.mobile-return-reading']
    const height = selectors.reduce((sum, selector) => {
      const element = root.querySelector(selector)
      return sum + (element?.getClientRects().length ? element.getBoundingClientRect().height : 0)
    }, 12)
    root.style.setProperty('--mobile-reader-offset', `${Math.ceil(height)}px`)
  }
  function observe() {
    observer?.disconnect()
    resizeObserver?.disconnect()
    measureChrome()
    if (rootRef?.value && isMobile.value && typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(measureChrome)
      for (const element of rootRef.value.querySelectorAll('[data-mobile-detail-header], .mobile-detail-tabs, .subtab-bar, .mobile-material-tabs, .mobile-return-reading')) resizeObserver.observe(element)
    }
    if (!contentRef.value || !isMobile.value) return
    updateHeadings()
    observer = new MutationObserver(() => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(updateHeadings)
    })
    observer.observe(contentRef.value, { childList: true, subtree: true, attributes: true, attributeFilter: ['open'] })
  }
  function defaultMobileTab() {
    if (!isMobile.value) return
    const requested = String(route.query.tab || '')
    detail.activeTab = mobileReadingTab(requested)
  }
  function selectTab(tab) {
    epoch += 1
    bookmark.value = null
    close()
    tools.value = false
    detail.activeTab = tab === 'materials' ? 'points' : (isMobile.value ? mobileReadingTab(tab) : tab)
    window.scrollTo({ top: 0, behavior: 'instant' })
  }
  async function visitTranscript(seconds, seek) {
    const current = ++epoch
    const owner = key()
    if (detail.activeTab !== 'transcript') {
      bookmark.value = { key: owner, tab: detail.activeTab, version: versionIndex.value, y: window.scrollY }
    }
    close()
    detail.activeTab = 'transcript'
    await nextTick()
    if (current !== epoch || owner !== key() || !isMobile.value) return
    await seek(seconds)
    if (current !== epoch || owner !== key() || detail.activeTab !== 'transcript') return
    contentRef.value?.scrollIntoView({ block: 'start', behavior: reduced() ? 'instant' : 'smooth' })
  }
  async function returnToReading() {
    const saved = bookmark.value
    if (!saved || saved.key !== key()) return
    const current = ++epoch
    bookmark.value = null
    detail.activeTab = saved.tab
    versionIndex.value = saved.version
    await nextTick()
    await new Promise(resolve => requestAnimationFrame(resolve))
    if (current === epoch && saved.key === key()) window.scrollTo({ top: saved.y, behavior: 'instant' })
  }
  async function openTools() {
    const current = epoch
    const owner = key()
    tools.value = true
    close()
    await nextTick()
    if (current !== epoch || owner !== key()) return
    contentRef.value?.closest('.workspace')?.querySelector('[data-detail-tools]')?.scrollIntoView({ block: 'start', behavior: reduced() ? 'instant' : 'smooth' })
  }
  function goHeading(item) {
    item.element?.setAttribute('tabindex', '-1')
    item.element?.focus({ preventScroll: true })
    item.element?.scrollIntoView({ block: 'start', behavior: reduced() ? 'instant' : 'smooth' })
  }
  function top() { close(); window.scrollTo({ top: 0, behavior: reduced() ? 'instant' : 'smooth' }) }
  function mediaChanged(event) {
    isMobile.value = event.matches
    close()
    if (event.matches && !MOBILE_READING_TABS.includes(detail.activeTab)) defaultMobileTab()
    nextTick(observe)
  }
  function attach() {
    if (listening) return
    listening = true
    media = window.matchMedia('(max-width: 767px)')
    isMobile.value = media.matches
    media.addEventListener('change', mediaChanged)
    window.addEventListener('scroll', onScroll, { passive: true })
    document.addEventListener('pointerdown', outside)
    document.addEventListener('keydown', onKey)
    nextTick(observe)
  }
  function detach() {
    listening = false
    epoch += 1
    close()
    observer?.disconnect()
    resizeObserver?.disconnect()
    cancelAnimationFrame(frame)
    media?.removeEventListener('change', mediaChanged)
    window.removeEventListener('scroll', onScroll)
    document.removeEventListener('pointerdown', outside)
    document.removeEventListener('keydown', onKey)
  }
  watch(videoKey, () => { epoch += 1; bookmark.value = null; tools.value = false; expanded.value = false; close(); defaultMobileTab() }, { immediate: true })
  watch(() => [detail.activeTab, detail.loading, versionIndex.value], () => {
    if (isMobile.value && !MOBILE_READING_TABS.includes(detail.activeTab)) detail.activeTab = 'analysis'
    nextTick(observe)
  }, { flush: 'sync' })
  onMounted(attach)
  onActivated(attach)
  onDeactivated(detach)
  onUnmounted(detach)
  return reactive({ isMobile, menu, directory, expanded, tools, compact, headings, bookmark, primary, selectTab, visitTranscript, returnToReading, goHeading, top, openTools })
}
