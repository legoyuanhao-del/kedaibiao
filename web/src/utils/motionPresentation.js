// J28：只接收绑定到当前专题的纯文本内容，不从作品窗口读取对象。
const sha = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value)
const text = (value, max, required = false) => typeof value === 'string' && value.length <= max && (!required || !!value.trim()) && !/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/.test(value)
const finite = value => typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 86400
const stableValue = value => value && typeof value === 'object'
  ? Array.isArray(value) ? value.map(stableValue) : Object.fromEntries(Object.keys(value).sort().map(key => [key, stableValue(value[key])]))
  : value
const revisionBinding = value => ({
  analysisId:value?.analysisId, articleSha256:value?.articleSha256,
  components:Array.isArray(value?.components) ? value.components.map(c => ({componentId:c.componentId,sha256:c.sha256})).sort((a,b)=>String(a.componentId).localeCompare(String(b.componentId))) : [],
})
// Poll/focus reparses JSON into new objects. Only verified content/identity changes
// replace the scene; timestamps, object references and JSON key order do not.
export function motionEntryRevision(entry) {
  if (!entry) return ''
  const presentation = validateMotionPresentation(entry.presentation, entry)
  const content = presentation ? {...presentation,binding:revisionBinding(presentation.binding)} : null
  return JSON.stringify(stableValue({
    transport:entry.transport, artifactId:entry.artifactId, playerPath:entry.playerPath,
    contentForm:entry.contentForm || null, packageSha256:entry.packageSha256, binding:revisionBinding(entry), content,
    contentState:presentation ? 'valid' : entry.presentation == null ? 'missing' : 'invalid',
  }))
}
export function sameMotionBinding(binding, entry) {
  if (!binding || binding.analysisId !== entry?.analysisId || binding.articleSha256 !== entry?.articleSha256 || !sha(binding.articleSha256)
    || !Array.isArray(binding.components) || !binding.components.length || binding.components.length !== entry?.components?.length) return false
  const ids = new Set()
  return binding.components.every(c => c && text(c.componentId, 200, true) && sha(c.sha256) && !ids.has(c.componentId)
    && (ids.add(c.componentId), entry.components.some(e => e.componentId === c.componentId && e.sha256 === c.sha256)))
}
export function validateMotionPresentation(value, entry) {
  if (!value || value.schema !== 'motion-presentation/v1' || !sameMotionBinding(value.binding, entry) || !text(value.title, 200, true)
    || !Array.isArray(value.steps) || !value.steps.length || value.steps.length > 256 || !value.capabilities
    || !['inspect', 'theme', 'accent'].every(k => typeof value.capabilities[k] === 'boolean')) return null
  const ids = new Set()
  for (const s of value.steps) {
    if (!s || !text(s.id, 200, true) || ids.has(s.id) || !text(s.title, 500, true) || !text(s.text, 20000, true) || !text(s.sourceQuote, 20000)
      || !Array.isArray(s.fieldPaths) || !s.fieldPaths.length || s.fieldPaths.length > 256 || !s.fieldPaths.every(p => text(p, 500, true))
      || !finite(s.start) || !finite(s.boundaryEnd) || s.boundaryEnd < s.start
      || (s.timeSource === 'unknown' ? s.motionEnd !== null : !['authored', 'timeline'].includes(s.timeSource) || !finite(s.motionEnd) || s.motionEnd < s.start || s.motionEnd > s.boundaryEnd)) return null
    ids.add(s.id)
  }
  // 限定字段拷贝，远端附带的HTML、URL或对象不会参与渲染。
  return { schema: value.schema, binding: { analysisId: value.binding.analysisId, articleSha256: value.binding.articleSha256, components: value.binding.components.map(c => ({componentId:c.componentId,sha256:c.sha256})) }, title: value.title,
    steps: value.steps.map(s => ({ id:s.id,title:s.title,text:s.text,sourceQuote:s.sourceQuote,fieldPaths:[...s.fieldPaths],start:s.start,boundaryEnd:s.boundaryEnd,motionEnd:s.motionEnd,timeSource:s.timeSource })),
    capabilities: {inspect:value.capabilities.inspect,theme:value.capabilities.theme,accent:value.capabilities.accent} }
}
export function staticMotionArticle(entry) {
  const match = /^\/component-motion\/(player\.html|standard-player\.html)\?article=([1-9]\d*)&embed=1$/.exec(entry?.playerPath || '')
  return match && (match[1] === 'player.html' || match[2] === '258') ? match[2] : null
}
export function presentationMatchesMetadata(presentation, metadata) {
  return !!presentation && !!metadata && presentation.steps.length === metadata.steps && presentation.steps.every(s => s.boundaryEnd <= metadata.duration)
    && presentation.steps[metadata.step]?.start === metadata.stepStart && presentation.steps[metadata.step]?.boundaryEnd === metadata.stepEnd
}
export function confirmedPresentationStep(presentation, metadata, state, pending) {
  if (pending || !presentationMatchesMetadata(presentation, metadata) || !state || state.step !== metadata.step) return null
  const s = presentation.steps[metadata.step]
  return s.start === state.start && s.boundaryEnd === state.boundaryEnd && s.motionEnd === state.motionEnd && s.timeSource === state.timeSource ? s : null
}
