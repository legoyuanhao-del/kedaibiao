import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'

const source = await readFile(new URL('../../extension/content.js', import.meta.url), 'utf8')
const getBvidStart = source.indexOf('function getBvid()')
const getBvidEnd = source.indexOf('function getBvidFromText', getBvidStart)
const routeStart = source.indexOf('function isSingleVideoDetailPage()')
const routeEnd = source.indexOf('function getBvid()', routeStart)
assert.ok(getBvidStart >= 0 && getBvidEnd > getBvidStart && routeStart >= 0 && routeEnd > routeStart, '未找到插件数据路由函数')

// Use the production identity comparison; only the DOM update is irrelevant to this routing fixture.
function installCollectionState(context) {
  vm.runInContext('let collectionServerFact = null; function updateCollectionButton() {}', context)
  vm.runInContext(source.slice(source.indexOf('function collectionIdentity()'), source.indexOf('function collectionState()')), context)
}

const requests = []
const location = { pathname: '/search', href: 'https://www.bilibili.com/search' }
let page = 1
const context = vm.createContext({
  location,
  getPageNumber: () => page,
  capturedPlayer: null,
  readerIdentityEpoch: 0,
  formatSeconds: (seconds) => `T${seconds}`,
  getFromServer: async (path) => {
    requests.push(path)
    const [, bvid, requestedPage] = path.match(/by-bvid\/([^/]+)\/detail\?p=(\d+)/)
    return { video: { bvid, page_number: Number(requestedPage) }, quick_summary: { content_markdown: '项目段落' }, formal_summary: { content_markdown: '项目标准化分析' } }
  },
})
installCollectionState(context)
vm.runInContext(source.slice(getBvidStart, getBvidEnd), context)
vm.runInContext(source.slice(routeStart, routeEnd), context)
const { loadProjectDetailForPanel, projectQuickToConclusion } = vm.runInContext('({ loadProjectDetailForPanel, projectQuickToConclusion })', context)

// 多卡片 / 浮窗页面：直接证明项目服务器 URL 一次也没有发出。
await loadProjectDetailForPanel('BV1A12345678')
assert.equal(requests.length, 0)

// 单视频完整面板：段落和标准化分析共享一次 detail 读取，两个 BVID 不共用缓存。
location.pathname = '/video/BV1A12345678'
location.href = 'https://www.bilibili.com/video/BV1A12345678'
const first = await loadProjectDetailForPanel('BV1A12345678')
const again = await loadProjectDetailForPanel('BV1A12345678')
assert.equal(first.quick_summary.content_markdown, '项目段落')
assert.equal(again.formal_summary.content_markdown, '项目标准化分析')
assert.deepEqual(requests, ['/videos/by-bvid/BV1A12345678/detail?p=1&include_motion=true'])

location.pathname = '/video/BV1B12345678'
location.href = 'https://www.bilibili.com/video/BV1B12345678'
await loadProjectDetailForPanel('BV1B12345678')
assert.deepEqual(requests, [
  '/videos/by-bvid/BV1A12345678/detail?p=1&include_motion=true',
  '/videos/by-bvid/BV1B12345678/detail?p=1&include_motion=true',
])

page = 2
location.href += '?p=2'
const secondPart = await loadProjectDetailForPanel('BV1B12345678')
assert.equal(secondPart.video.page_number, 2)
assert.equal(requests.at(-1), '/videos/by-bvid/BV1B12345678/detail?p=2&include_motion=true')
page = 1
location.href = location.href.split('?')[0]
const firstPartAgain = await loadProjectDetailForPanel('BV1B12345678')
assert.equal(firstPartAgain.video.page_number, 1)
assert.equal(requests.length, 3, '切回 P1 直接复用 P1，P2 独立缓存')

const background = await readFile(new URL('../../extension/background.js', import.meta.url), 'utf8')
const videoPage = background.slice(background.indexOf('function videoPage('), background.indexOf('async function fetchVideoConclusion('))
const videoPayload = background.slice(background.indexOf('async function loadVideoPayload('), background.indexOf('chrome.runtime.onMessage.addListener'))
const metadata = { cid: 11, videos: 2, pages: [{ page: 2, cid: 22 }, { page: 1, cid: 11 }] }
const subtitleRequests = []
const backgroundContext = vm.createContext({
  fetchJson: async () => ({ code: 0, data: metadata }),
  fetchSubtitleTracks: async ({ cid }) => { subtitleRequests.push(cid); return { tracks: [{ subtitle_url: 'https://example.test/22' }] } },
  loadFirstValidSubtitle: async tracks => ({ track: tracks[0], body: [{ content: 'P2 字幕' }] }),
})
vm.runInContext(videoPage + videoPayload, backgroundContext)
const loadVideoPayload = vm.runInContext('loadVideoPayload', backgroundContext)
const part = await loadVideoPayload('BV1A12345678', 2)
assert.equal(part.page_number, 2)
assert.equal(part.cid, 22)
assert.equal(part.metadata.cid, 22)
assert.equal(part.metadata.total_pages, 2)
for (const invalid of [0, 1.5, 3]) {
  await assert.rejects(loadVideoPayload('BV1A12345678', invalid), /分P/)
}
assert.deepEqual(subtitleRequests, [22], '非法 P 不下载 P1 的字幕')

const projectQuick = projectQuickToConclusion(null, { model_provider: 'mimo', content_markdown: '项目正文' }, 'BV1B12345678')
assert.equal(projectQuick.source, 'library-project')
assert.equal(projectQuick.summary_source, 'project')
const combinedParagraph = projectQuickToConclusion({
  overview: { content_markdown: 'B站总体摘要' }, overview_source: 'bilibili',
  outline: [{ timestamp: 70, title: '项目章节', part_outline: [{ timestamp: 95, content: '章节细节' }] }],
  outline_source: 'project', has_outline: true,
}, null, 'BV1B12345678')
assert.equal(combinedParagraph.source, 'library-project')
assert.match(combinedParagraph.content_markdown, /总体摘要（来源：B站官方）/)
assert.match(combinedParagraph.content_markdown, /时间章节（来源：项目生成）/)

function makeConclusionContext({ pathname = '/video/BV1A12345678', project = {}, projectError = null } = {}) {
  const calls = { project: [], bili: 0 }
  const pageLocation = { pathname, href: `https://www.bilibili.com${pathname}` }
  const ctx = vm.createContext({
    location: pageLocation,
    getPageNumber: () => 1,
    capturedPlayer: null,
    readerIdentityEpoch: 0,
    rememberOfficialCollection: () => {},
    getFromServer: async (path) => {
      calls.project.push(path)
      if (projectError) throw projectError
      return project
    },
    bestCapturedConclusion: () => null,
    requestDomConclusion: () => {},
    delay: async () => {},
    requestPageConclusion: async () => {
      calls.bili += 1
      return { has_conclusion: true, summary: 'B站临时摘要', outline: [] }
    },
    conclusionDiagnostics: () => [],
    chrome: { runtime: { sendMessage: async () => ({ ok: true, payload: { has_conclusion: false } }) } },
    formatSeconds: (seconds) => `T${seconds}`,
  })
  installCollectionState(ctx)
  vm.runInContext(source.slice(getBvidStart, getBvidEnd), ctx)
  vm.runInContext(source.slice(routeStart, routeEnd), ctx)
  const conclusionStart = source.indexOf('async function loadOfficialConclusionByBvid')
  const conclusionEnd = source.indexOf('function requestPageConclusion', conclusionStart)
  vm.runInContext(source.slice(conclusionStart, conclusionEnd), ctx)
  return { calls, load: vm.runInContext('loadOfficialConclusionByBvid', ctx) }
}

// 单视频三项全有：段落优先项目，不重复触发 B 站摘要；标准化分析也只读同一 detail 响应。
const allSaved = makeConclusionContext({ project: {
  paragraph_summary: { overview: { content_markdown: 'B站总体摘要' }, overview_source: 'bilibili', outline: [{ timestamp: 70, title: '项目章节' }], outline_source: 'project', has_outline: true },
  quick_summary: { model_provider: 'mimo', content_markdown: '项目段落' },
  formal_summary: { content_markdown: '项目标准化分析' },
} })
const allSavedResult = await allSaved.load('BV1A12345678', { useProject: true })
assert.equal(allSavedResult.source, 'library-project')
assert.deepEqual(allSaved.calls.project, ['/videos/by-bvid/BV1A12345678/detail?p=1&include_motion=true'])
assert.equal(allSaved.calls.bili, 0)

const onlyParagraph = makeConclusionContext({ project: {
  quick_summary: { model_provider: 'mimo', content_markdown: '只有项目段落' },
} })
const onlyParagraphResult = await onlyParagraph.load('BV1A12345678', { useProject: true })
assert.equal(onlyParagraphResult.source, 'library-project')
assert.equal(onlyParagraph.calls.bili, 0)

// 只有字幕 / 只有标准化分析 / 项目接口失败：段落都回退 B 站，且没有第二个项目兜底 URL。
for (const scenario of [
  { name: '只有字幕', project: { transcript: { content_text: '字幕' } } },
  { name: '只有标准化分析', project: { formal_summary: { content_markdown: '正式内容' } } },
]) {
  const item = makeConclusionContext(scenario)
  const result = await item.load('BV1A12345678', { useProject: true })
  assert.equal(result.summary, 'B站临时摘要', scenario.name)
  assert.equal(item.calls.bili, 1, scenario.name)
  assert.equal(item.calls.project.length, 1, scenario.name)
}

// 本轮服务器错误必须保留错误，不自动抓B站装缺失。
const failedProject = makeConclusionContext({ projectError: new Error('offline') })
await assert.rejects(failedProject.load('BV1A12345678', { useProject: true }), /offline/)
assert.equal(failedProject.calls.bili, 0)

// 多卡片浮窗明确 useProject:false：项目 URL 为零；B 站读取仍会发生。
const hover = makeConclusionContext({ pathname: '/search' })
await hover.load('BV1A12345678', { useProject: false })
assert.equal(hover.calls.project.length, 0)
assert.equal(hover.calls.bili, 1)

// 字幕函数中没有项目请求/项目字幕回退；项目读取失败时段落总结会继续 B 站读取。
const subtitleBody = source.slice(source.indexOf('async function getVideoData()'), source.indexOf('async function postToServer('))
assert.doesNotMatch(subtitleBody, /getFromServer\(|loadSubtitleFromLocalServer\(/)
assert.match(subtitleBody, /type:\s*"LOAD_BILI_VIDEO"/)
assert.match(subtitleBody, /不会用项目服务器字幕替代本次读取/)
const conclusionBody = source.slice(source.indexOf('async function loadOfficialConclusionByBvid'), source.indexOf('function requestPageConclusion'))
assert.match(conclusionBody, /loadProjectDetailForPanel/)
assert.doesNotMatch(conclusionBody, /getFromServer\(`\/bilibili\/conclusion/)
assert.match(source, /loadOfficialConclusionByBvid\(bvid, \{ useProject: false \}\)/)
const modelBody = source.slice(source.indexOf('async function renderModelSummaryTab'), source.indexOf('async function openLoginModal'))
assert.match(modelBody, /loadProjectDetailForPanel\(getBvid\(\)\)/)
assert.doesNotMatch(modelBody, /\/model-summary/)
assert.doesNotMatch(modelBody, /localModelResults/)

let storedHtml = ''
let storedPage = 1
const storedClicks = new Map()
const storedDownloads = []
const storedContext = vm.createContext({
  renderMarkdownHtml: (value) => value,
  readerMarkdown: (value) => value,
  readingMeta: () => "站内全文梳理",
  setBodyHtml: (html) => { storedHtml = html; return true },
  getBvid: () => 'BV1A12345678',
  getPageNumber: () => storedPage,
  escapeHtml: (value) => value,
  downloadTextFile: (name) => storedDownloads.push(name),
  panel: { querySelector: (selector) => ({ addEventListener: (_event, handler) => storedClicks.set(selector, handler) }) },
})
const storedStart = source.indexOf('function renderStoredModelSummary')
const storedEnd = source.indexOf('async function renderModelSummaryTab', storedStart)
vm.runInContext(source.slice(storedStart, storedEnd), storedContext)
vm.runInContext("renderStoredModelSummary({ analysis: { content_markdown: '服务器正式正文' } })", storedContext)
assert.doesNotMatch(storedHtml, /blih-reader-meta/)
assert.match(storedHtml, /服务器正式正文/)
assert.match(storedHtml, /保存MD/)
assert.doesNotMatch(storedHtml, /重生成|自有 API|blih-run-/)
for (const page of [1, 2]) {
  storedPage = page
  vm.runInContext("renderStoredModelSummary({ analysis: { content_markdown: '服务器正式正文' } })", storedContext)
  storedClicks.get('#blih-save-model-md')()
  storedClicks.get('#blih-save-model-html')()
}
assert.deepEqual(storedDownloads, [
  'BV1A12345678_p1-全文梳理.md', 'BV1A12345678_p1-全文梳理.html',
  'BV1A12345678_p2-全文梳理.md', 'BV1A12345678_p2-全文梳理.html',
])

console.log('插件单视频 / 多卡片数据路由与请求计数：通过')
