// 插件只认当前v2；共享网站来源与声明校验，旧作品不做降级嵌播。
import { canonicalStringify, matchDynamicMotions, verifiedContentForm } from '../../web/src/utils/componentMotionRegistry.js'
import { getStructureComponents } from './component-plan.js'
import { sha256Hex } from './sha256.js'
import { videoKey } from '../../web/src/utils/videoLinks.js'

export async function playableMotionCards(project, dynamic) {
  const analysis = Array.isArray(project?.analyses) ? project.analyses[0] : project?.analysis
  if (!analysis || project?.classification?.knowledge_status === 'non_knowledge'
    || (project?.video?.sub_category === '非知识类' && project?.video?.sub_category_status === 'not_recommended')) return []
  const articleSha256 = await sha256Hex(analysis.content_markdown || '')
  if (!articleSha256) throw new Error('当前环境不能核对动画来源，请到网页查看')
  const components = getStructureComponents(analysis) || []
  const componentFingerprints = Object.create(null)
  for (const component of components) {
    if (!component.component_id || Object.hasOwn(componentFingerprints, component.component_id)) throw new Error('专题组件标识无效')
    componentFingerprints[component.component_id] = await sha256Hex(canonicalStringify(component))
  }
  const binding = { analysisId: analysis.id, articleSha256, componentFingerprints }
  const entries = (Array.isArray(dynamic) ? dynamic : []).filter(item =>
    item?.contentForm?.framework === 'motion-picture-form/v2' && verifiedContentForm(item))
  const key = videoKey(project.video)
  if (!key) return []
  return matchDynamicMotions(entries, binding).map(item => ({
    title: item.title, artifactId: item.artifactId, videoKey: key,
  }))
}

// Own exactly one frame. Invalidating a pending render and destroying an already
// mounted frame are separate duties; callers must do both at every identity boundary.
export function createMotionEmbedController() {
  let frame = null
  function destroy() {
    if (!frame) return
    const old = frame
    frame = null
    old.src = 'about:blank'
    old.removeAttribute('src')
    old.remove()
  }
  return { destroy, mount(container, server, item) {
    destroy()
    if (!container || !videoKey(item?.videoKey) || !/^[0-9a-f]{8}-[0-9a-f-]{27}$/i.test(item?.artifactId || '')) return null
    const base = new URL(server)
    if (!['http:', 'https:'].includes(base.protocol) || base.username || base.password) return null
    const url = new URL(`/embed/motion/${encodeURIComponent(item.videoKey)}`, base.origin)
    url.searchParams.set('mode', 'plugin')
    url.searchParams.set('artifact', item.artifactId)
    const next = container.ownerDocument.createElement('iframe')
    next.title = '重点动画：' + item.title
    next.className = 'blih-motion-embed'
    next.setAttribute('referrerpolicy', 'no-referrer')
    next.setAttribute('sandbox', 'allow-scripts allow-same-origin')
    next.src = url.href
    frame = next
    container.appendChild(next)
    return next
  } }
}
