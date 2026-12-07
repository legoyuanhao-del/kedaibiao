import FORM_FRAMEWORKS, { COMPATIBLE_FRAMEWORKS } from './motionContentFrameworks.js'
import { videoKey } from './videoLinks.js'
import { validateMotionPresentation } from './motionPresentation.js'
// 分步动画（component-motion）登记册。
//
// 六篇手绘分步动画各绑定一份具体的专题解读（analysis）记录。展示动画的匹配
// 对象是「用户当前正在阅读的那份专题记录」，三层事实全部一致才算有效：
//   1. analysisId —— analyses 记录 id（当前页签实际展示的 source.id）
//   2. articleSha256 —— 该记录 content_markdown 的 SHA-256（utf-8 hex）
//   3. components[].sha256 —— 取材组件的规范化 JSON 指纹（算法见
//      canonicalStringify；登记值用同一函数对生产库组件算得，203 一篇与既有
//      pipeline 的 component_sha256 一致，交叉验证了算法同构）
// 正文哈希或组件指纹任一不符 → 判过期（调用方展示「来源已更新」提示）；
// analysisId 不符（历史版/用户版/同视频另一专题）→ 完全不展示。
//
// 本模块是纯数据 + 纯函数，不 import 任何运行时依赖，不碰 crypto（哈希由
// 调用方用 crypto.subtle 算好传入）；无匹配返回空数组，调用方零渲染。

/**
 * 组件规范化序列化：对象键递归排序（sort() 字典序）、数组保序、忽略 undefined
 * 值的键（数组位退化为 null），等价于「JSON.stringify 排序键」口径。
 * 指纹 = sha256hex(utf8(canonicalStringify(component)))。
 * @param {*} value
 * @returns {string}
 */
export function canonicalStringify(value) {
  if (value === null || typeof value !== 'object') return JSON.stringify(value)
  if (Array.isArray(value)) {
    return '[' + value.map((v) => canonicalStringify(v === undefined ? null : v)).join(',') + ']'
  }
  const keys = Object.keys(value).filter((k) => value[k] !== undefined).sort()
  return '{' + keys.map((k) => JSON.stringify(k) + ':' + canonicalStringify(value[k])).join(',') + '}'
}

/**
 * @typedef {Object} ComponentMotionEntry
 * @property {number} videoId       视频内部 id（只供旧静态登记映射，不生成页面链接）
 * @property {number} analysisId    绑定的 analyses 记录 id
 * @property {string} articleSha256 content_markdown 的 SHA-256 全值
 * @property {{componentId: string, sha256: string}[]} components 取材组件身份与内容指纹
 * @property {string} title         动画标题（切换器/iframe title 用）
 * @property {string} playerPath    根相对嵌入播放页路径（embed=1：无返回栏/标题区）
 * @property {string} status        事实状态：candidate / verified-local / published
 * @property {string} scope         取材范围说明（scope 文档）
 */

// Historical works are data, never bundled into the website's JavaScript.
export async function loadStaticMotionEntries({ videoId, signal } = {}) {
  const key = videoKey(videoId) || (/^[1-9]\d*$/.test(String(videoId)) ? String(videoId) : '')
  if (!key) throw new Error('invalid video key')
  const response = await fetch(`/api/videos/${encodeURIComponent(key)}/static-motions`, { signal, cache: 'no-cache' })
  if (!response.ok) return []
  const value = await response.json()
  if (!Array.isArray(value?.items)) return []
  return value.items.filter(item => Number.isSafeInteger(item?.videoId) && item.videoId > 0
    && Number.isSafeInteger(item.analysisId) && /^[0-9a-f]{64}$/.test(item.articleSha256 || '')
    && ['published','verified-local'].includes(item.status)
    && (item.playerPath === `/component-motion/player.html?article=${item.videoId}&embed=1`
      || item.videoId === 258 && item.playerPath === '/component-motion/standard-player.html?article=258&embed=1')
    && Array.isArray(item.components) && item.components.length > 0
    && item.components.every(c => typeof c?.componentId === 'string' && /^[0-9a-f]{64}$/.test(c.sha256 || '')))
}

/**
 * 某份专题记录登记过的动画（不看来源是否仍有效）。
 * @param {number|string} analysisId
 * @returns {ComponentMotionEntry[]}
 */
export function motionCandidatesFor(analysisId, entries = []) {
  if (analysisId === undefined || analysisId === null) return []
  const id = Number(analysisId)
  return entries.filter((item) => item.analysisId === id)
}

/**
 * 在当前阅读记录的三层事实上匹配动画。支持同一 analysis 多条命中（多动画）。
 *
 * @param {Object} args
 * @param {number|string|undefined} args.analysisId 当前阅读记录 id
 * @param {string|undefined} args.articleSha256 content_markdown 的 sha256 hex
 * @param {Object<string,string>|undefined} args.componentFingerprints
 *        {component_id: 规范化 JSON 指纹}，由调用方对 content_json.structure.components 算好
 * @returns {ComponentMotionEntry[]} 三层事实全部一致的条目；无有效命中返回 []
 */
export function matchAnalysisMotions({ analysisId, articleSha256, componentFingerprints } = {}, entries = []) {
  if (!articleSha256 || !componentFingerprints) return []
  return motionCandidatesFor(analysisId, entries).filter((item) => {
    if (item.articleSha256 !== articleSha256) return false
    return item.components.every((c) => componentFingerprints[c.componentId] === c.sha256)
  })
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const SHA256 = /^[0-9a-f]{64}$/
export function verifiedContentForm(item) {
  const f = item?.contentForm
  return !!f && f.schema === 'motion-content-form/v1' && Object.hasOwn(FORM_FRAMEWORKS,f.framework)
    && COMPATIBLE_FRAMEWORKS[f.framework]?.includes(f.frameworkSha256) && f.slotsPath === 'assets/content-slots.json'
    && SHA256.test(f.slotsSha256 || '') && !!validateMotionPresentation(item.presentation,item)
}


export function invalidDeclaredContentForm(items, analysisId, articleSha256) {
  return Array.isArray(items) && items.some(item => item && item.analysisId === Number(analysisId)
    && item.articleSha256 === articleSha256 && Object.hasOwn(item,'contentForm') && !verifiedContentForm(item))
}

// No arbitrary URLs, empty component bindings or duplicate identities from a remote list.
export function dynamicMotionCandidates(items, analysisId) {
  if (!Array.isArray(items) || items.length > 100) return []
  const seen = new Set()
  return items.filter(item => {
    if (!item || item.transport !== 'isolated' || !UUID.test(item.artifactId || '')
      || !Number.isSafeInteger(item.analysisId) || item.analysisId <= 0 || item.analysisId !== Number(analysisId)
      || !SHA256.test(item.articleSha256 || '')
      || item.playerPath !== `/api/motion-player/${item.artifactId}`
      || typeof item.title !== 'string' || !item.title.trim() || item.title.length > 200
      || !Array.isArray(item.components) || !item.components.length || item.components.length > 256
      || (item.packageSha256 !== undefined && !SHA256.test(item.packageSha256))
      // Older persisted artifacts serialize their absent optional presentation as
      // null. Treat that exactly like omission; non-null malformed data still fails.
      || (item.presentation != null && !validateMotionPresentation(item.presentation, item))
      || (Object.hasOwn(item,'contentForm') && !verifiedContentForm(item))
      || seen.has(item.artifactId)) return false
    const ids = new Set()
    for (const component of item.components) {
      if (!component || typeof component.componentId !== 'string' || !component.componentId
        || component.componentId.length > 200 || !SHA256.test(component.sha256 || '')
        || ids.has(component.componentId)) return false
      ids.add(component.componentId)
    }
    seen.add(item.artifactId)
    return true
  }).map(({ artifactId, analysisId, articleSha256, components, title, playerPath, transport, presentation, packageSha256, contentForm }) => ({
    ...(contentForm ? {contentForm} : {}),
    artifactId, analysisId, articleSha256, components: components.map(c => ({ componentId: c.componentId, sha256: c.sha256 })), title, playerPath, transport, ...(packageSha256 ? { packageSha256 } : {}), ...(presentation ? { presentation: validateMotionPresentation(presentation, { analysisId, articleSha256, components }) } : {}),
  }))
}

export function matchDynamicMotions(items, { analysisId, articleSha256, componentFingerprints } = {}) {
  if (!articleSha256 || !componentFingerprints) return []
  return dynamicMotionCandidates(items, analysisId).filter(item => item.articleSha256 === articleSha256
    && item.components.every(c => Object.hasOwn(componentFingerprints, c.componentId) && componentFingerprints[c.componentId] === c.sha256))
}

// The sender window and nonce are checked separately by the mounted frame. Only these
// small scalar envelopes are accepted; no nested payload, URLs or rendered HTML.
export function validDynamicMotionMessage(data) {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return false
  const fields = {
    ready: ['duration'], info: ['duration'], time: ['t', 'playing'],
    seeked: ['t'], playing: ['a', 'b'], stopped: [], failure: [],
  }
  if (!Object.hasOwn(fields, data.cm) || typeof data.nonce !== 'string' || !/^[a-f0-9]{32}$/.test(data.nonce)) return false
  const allowed = ['cm', 'nonce', ...fields[data.cm]]
  if (Object.keys(data).length !== allowed.length || Object.keys(data).some(k => !allowed.includes(k))) return false
  for (const key of fields[data.cm]) {
    if (key === 'playing') { if (typeof data[key] !== 'boolean') return false }
    else if (!Number.isFinite(data[key]) || data[key] < 0 || data[key] > 86400) return false
  }
  return !['ready', 'info'].includes(data.cm) || data.duration > 0
}
