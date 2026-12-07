<script setup>
import { staticMotionArticle, validateMotionPresentation, presentationMatchesMetadata, confirmedPresentationStep, motionEntryRevision } from '@/utils/motionPresentation.js'
import { videoKey } from '@/utils/videoLinks.js'
import { PANZOOM_FRAMEWORKS } from '@/utils/motionContentFrameworks.js'
import { verifiedContentForm } from '@/utils/componentMotionRegistry.js'
import { computed, onBeforeUnmount, onMounted, ref, watch, nextTick } from 'vue'
import { dynamicMotionCandidates, validDynamicMotionMessage } from '@/utils/componentMotionRegistry.js'
import { validMotionExtra, matchesMotionStep, motionProgress, initialPreparationProfile } from '@/utils/motionPlayerProtocol.js'

const props = defineProps({ entry: { type: Object, required: true }, sourceKey: { type: String, required: true }, active: { type: Boolean, default: true }, pilot69: { type:Boolean, default:false }, mode: {type:String,default:'full'}, pluginVideoKey: {type:String,default:''}, allowSectionJump:{type:Boolean,default:false} })
const singleRowPilot = computed(() => (props.pilot69 && props.entry.videoId === 69 && props.entry.analysisId === 477) || verifiedContentForm(props.entry))
const pictureV2 = computed(() => verifiedContentForm(props.entry) && props.entry.contentForm.framework === 'motion-picture-form/v2')
const panzoom2d = computed(() => pictureV2.value && props.entry.presentation?.capabilities?.inspect === false && PANZOOM_FRAMEWORKS.includes(props.entry.contentForm.frameworkSha256))
const emit = defineEmits(['display-state','jump-section'])
const frame = ref(null)
const nonce = ref('')
const ready = ref(false)
const initializing = ref(true)
const failed = ref(false)
const failureCode = ref('')
let started = false, queuedStep = null, runActive = false, initialStep = 0
const completedHold = ref(false)
const duration = ref(0)
const time = ref(0)
const playing = ref(false)
const presentation = ref(null)
const presentationStatus = ref('loading')
let presentationEpoch = 0, presentationAbort
const metadata = ref(null)
const stepState = ref(null)
// 页面内页签/路由决定暂停。浏览器可见性只观察，不能把瞬时可见性扰动当用户离开。
const visible = computed(() => props.active)
const inspectAvailable = ref(false), inspectEnabled = ref(false)
const pauseSync = ref(''), movePending = ref('')
let seekTarget = null, seekDesired = null, pauseTimer, moveTimer
const canvas = ref(null)
const layoutViewport = ref(null)
const sceneViewport = ref(null)
const controlDock = ref(null)
const controlInsetBottom = ref(0)
const sceneSize = ref({ width: 0, height: 0 })
const mountLayout = ref('')
const canvasSize = ref({ width: 0, height: 0 })
const hostWidth = ref(0)
const compact = computed(() => (hostWidth.value || window.innerWidth) < 720)
const compactPilotControls = computed(() => (hostWidth.value || window.innerWidth) < 560)
const stepCount = computed(() => metadata.value?.steps || 0)
const step = computed(() => metadata.value?.step || 0)
const stepStart = computed(() => stepCount.value ? metadata.value.stepStart : 0)
const timing = computed(() => motionProgress(matchesMotionStep(stepState.value, metadata.value) ? stepState.value : null, time.value))
const stepLength = computed(() => timing.value.length)
const displayLength = computed(() => timing.value.known ? stepLength.value : 0)
const stepProgress = computed(() => initializing.value || movePending.value.endsWith('step') ? 0 : timing.value.known ? (stepLength.value ? timing.value.value : completedHold.value ? 1 : 0) : undefined)
const busy = computed(() => initializing.value || !!pauseSync.value || !!movePending.value || pendingStep !== null)
// 只发出当前实例的公开协议事实；诊断监听方可区分错误入口，无作品对象或凭据。
function diagnostic(kind, details = {}) {
  const boundary = kind === 'failure' || kind === 'send' && ['step', 'seek', 'finishStep', 'suspend', 'stop'].includes(details.cm)
    || kind === 'engine' && ['seek-start', 'seek-resolve', 'seek-reject'].includes(details.phase)
    || kind === 'receive' && ['ready', 'seeked', 'playing'].includes(details.cm)
  let display
  if (boundary) {
    const element = frame.value, rect = element?.getBoundingClientRect?.()
    const css = element && typeof getComputedStyle === 'function' ? getComputedStyle(element) : null
    const center = rect && document.elementFromPoint?.(rect.x + rect.width / 2, rect.y + rect.height / 2)
    display = {
      visibility: document.visibilityState, focused: document.hasFocus?.() ?? null, active: props.active,
      rect: rect ? { x: rect.x, y: rect.y, width: rect.width, height: rect.height } : null,
      cssDisplay: css?.display ?? null, cssVisibility: css?.visibility ?? null,
      centerUncovered: center ? center === element : null,
      onScreen: rect ? rect.width > 0 && rect.height > 0 && rect.right > 0 && rect.bottom > 0 && rect.left < window.innerWidth && rect.top < window.innerHeight : false,
    }
  }
  window.dispatchEvent(new CustomEvent('motion-player:diagnostic', { detail: { kind, artifactId: props.entry?.artifactId, hostAt: performance.now(), nonce: nonce.value, pause: pauseSync.value, move: movePending.value, step: step.value, ...details, ...(display ? { display } : {}) } }))
}
function startWhenComplete() {
  if (started || !visible.value || !ready.value || !metadata.value) return
  started = true
  if (stepCount.value) changeStep(initialStep, true)
  else { initializing.value = false; clearTimeout(timer); play(0) }
}

// 原生设计尺寸在隔离层内渲染，外层按剩余视区整体适配；首帧必须先完成测量。
const canvasStyle = computed(() => ({ width: '100%', height: '100%' }))
const validEntry = computed(() => props.entry?.transport === 'isolated' ? dynamicMotionCandidates([props.entry], props.entry?.analysisId)[0] : staticMotionArticle(props.entry) ? props.entry : null)
// Article 284 has a reviewed root SVG. Scroll that SVG inside the
// trusted player, keeping both iframe viewports fully visible during animation.
const nativeSvgViewport = computed(() => staticMotionArticle(props.entry) === '284' && !!presentation.value)
const contentCompatible = computed(() => presentationMatchesMetadata(presentation.value, metadata.value))
const currentContent = computed(() => confirmedPresentationStep(presentation.value, metadata.value, stepState.value, busy.value || failed.value || !ready.value))
// Older opaque/full-layout works retain their one authored copy until an exact
// presentation adapter is available; never inspect their sandbox or add a copy.
const sharedCopy = computed(() => !singleRowPilot.value && contentCompatible.value && (props.entry.transport === 'isolated' || ['258', '284'].includes(staticMotionArticle(props.entry))))
const supplementaryCopy = computed(() => !singleRowPilot.value && contentCompatible.value && !sharedCopy.value && staticMotionArticle(props.entry) !== '69')
const quoteRepeatsText = computed(() => {
  const content = currentContent.value
  const normalize = value => String(value || '').trim()
  return !!content?.sourceQuote && normalize(content.text) === normalize(content.sourceQuote)
})
const inlineQuote = computed(() => {
  const content = currentContent.value
  const quote = content?.sourceQuote?.trim()
  const at = quote ? content.text.indexOf(quote) : -1
  return at < 0 ? null : { before:content.text.slice(0,at), quote, after:content.text.slice(at + quote.length) }
})
async function loadPresentation() {
  const epoch = ++presentationEpoch
  presentationAbort?.abort()
  presentation.value = null
  presentationStatus.value = 'loading'
  const entry = props.entry
  if (entry.transport === 'isolated') {
    presentation.value = validateMotionPresentation(entry.presentation, entry)
    presentationStatus.value = presentation.value ? 'ready' : 'missing'
    return
  }
  const article = staticMotionArticle(entry)
  if (!article) { presentationStatus.value = 'missing'; return }
  presentationAbort = new AbortController()
  try {
    const response = await fetch(`/component-motion/presentations/${article}.json`, {signal:presentationAbort.signal, credentials:'omit', redirect:'error'})
    if (!response.ok || Number(response.headers.get('content-length')) > 2097152) throw new Error('missing')
    const body = await response.text()
    if (body.length > 2097152) throw new Error('oversize')
    const result = validateMotionPresentation(JSON.parse(body), entry)
    if (epoch !== presentationEpoch) return
    presentation.value = result
    presentationStatus.value = result ? 'ready' : 'invalid'
  } catch (error) { if (epoch === presentationEpoch && error.name !== 'AbortError') presentationStatus.value = 'missing' }
}

const paintedBounds = computed(() => {
  const size = sceneSize.value
  const portrait = mountLayout.value === 'portrait'
  const w = metadata.value?.width || (portrait ? 720 : 1120)
  const h = metadata.value?.height || (portrait ? 1120 : 720)
  const fit = Math.max(0, Math.min(size.width / w, size.height / h))
  // Only fixed, non-inspectable diagrams get native scrolling on narrow hosts.
  // Three.js keeps its existing resize and camera gesture contract.
  const readableMinimum = compact.value && ready.value && !initializing.value && nativeSvgViewport.value && !inspectAvailable.value ? .8 : 0
  const scale = fit > 0 ? Math.max(fit, readableMinimum) : 0
  return { w, h, scale, width: w * scale, height: h * scale, left: Math.max(0, (size.width - w * scale) / 2), top: Math.max(0, (size.height - h * scale) / 2) }
})
const frameStyle = computed(() => {
  if (nativeSvgViewport.value || pictureV2.value) return { width: sceneSize.value.width + 'px', height: sceneSize.value.height + 'px', transform: 'none' }
  const r = paintedBounds.value
  return { width: r.w + 'px', height: r.h + 'px', transform: `scale(${r.scale})` }
})
const surfaceStyle = computed(() => nativeSvgViewport.value || pictureV2.value
  ? { width: sceneSize.value.width + 'px', height: sceneSize.value.height + 'px' }
  : { width: paintedBounds.value.width + 'px', height: paintedBounds.value.height + 'px', marginLeft: paintedBounds.value.left + 'px', marginTop: paintedBounds.value.top + 'px' })
const sceneScrollable = computed(() => compact.value && !inspectAvailable.value && (paintedBounds.value.width > sceneSize.value.width + 1 || paintedBounds.value.height > sceneSize.value.height + 1))
const dockStyle = computed(() => ({ maxWidth: Math.max(0, canvasSize.value.width - 128) + 'px' }))
const viewportLayout = computed(() => canvasSize.value.width > 0 && canvasSize.value.height > 0 ? (canvasSize.value.width > canvasSize.value.height ? 'landscape' : 'portrait') : '')
// Dedicated plugin transport is derived locally, never supplied as an arbitrary URL.
const playerPath = computed(() => pictureV2.value && props.mode === 'plugin' && videoKey(props.pluginVideoKey) === props.pluginVideoKey && props.pluginVideoKey
  ? `/embed/motion-player/${encodeURIComponent(props.pluginVideoKey)}/${props.entry.artifactId}` : validEntry.value?.playerPath)
const src = computed(() => validEntry.value && nonce.value && mountLayout.value && viewportLayout.value && sceneSize.value.width > 0 && sceneSize.value.height > 0 && !(staticMotionArticle(props.entry) === '284' && presentationStatus.value === 'loading') ? `${playerPath.value}#cmNonce=${nonce.value}&cmLayout=${mountLayout.value}${nativeSvgViewport.value ? '&cmSceneOnly=1' : ''}${props.pilot69 ? '&cmPilot=69' : ''}${pictureV2.value && props.mode === 'plugin' ? '&cmMode=plugin' : ''}${pictureV2.value && props.allowSectionJump && props.mode !== 'plugin' ? '&cmJump=1' : ''}` : '')
let viewportTimer, sentViewport = ''
let timer, poll, observer, rateStart = 0, rateCount = 0
let mounted = true, loopArmed = false, pendingStep = null, stepSeekConfirmed = false
let diagnosticSeq = -1, diagnosticCount = 0, pointerStart = null, suspended = false
let initialCommandEpoch = null, initialSeekId = null, initialResolved = false
let initialProfile = null, initialProfileSeen = false, initialPrepared = false, initialSentAt = null
function receiveInitialProfile(data) {
  diagnostic('runtime-profile', data)
  if (!initializing.value || movePending.value !== 'initial-step' || initialProfileSeen || initialSeekId !== null || data.commandEpoch !== initialCommandEpoch) return
  initialProfileSeen = true
  initialProfile = initialPreparationProfile(data, initialSentAt, performance.now(), performance.timeOrigin)
}
function coordinateInitialSeek(data) {
  if (!initializing.value || movePending.value !== 'initial-step') return
  if (data.phase === 'command-dispatch' && initialCommandEpoch === null && data.step === pendingStep) initialCommandEpoch = data.commandEpoch
  if (data.commandEpoch !== initialCommandEpoch) return
  if (data.phase === 'command-reject' || data.phase === 'command-stale') { fail(data.phase === 'command-stale' ? 'initial-command-stale' : 'initial-seek-rejected'); return }
  if (data.phase === 'seek-start' && data.seekId > 0 && initialSeekId === null) {
    initialSeekId = data.seekId
    if (initialProfile?.seekId === data.seekId) {
      initialPrepared = true
      const remaining = initialProfile.deadline - performance.now()
      clearTimeout(timer)
      if (remaining <= 0) { fail('initial-preparation-timeout'); return }
      timer = setTimeout(() => fail('initial-preparation-timeout'), remaining)
      diagnostic('startup-budget', { scope: 'engine-preparation', deadline: initialProfile.deadline, remainingMs: remaining, seekId: initialSeekId, commandEpoch: initialCommandEpoch })
    }
  }
  if (data.seekId !== initialSeekId) return
  if (data.phase === 'seek-reject') { fail('initial-seek-rejected'); return }
  if (data.phase === 'seek-resolve' && initialPrepared && !initialResolved) {
    const completedAt = initialProfile.start + data.elapsed
    if (completedAt > initialProfile.deadline) { fail('initial-preparation-timeout'); return }
    const confirmationDeadline = completedAt + 12000
    const remaining = confirmationDeadline - performance.now()
    if (remaining <= 0) { fail('initial-confirmation-timeout'); return }
    initialResolved = true
    clearTimeout(timer)
    timer = setTimeout(() => fail('initial-confirmation-timeout'), remaining)
    diagnostic('startup-budget', { scope: 'seek-confirmation', deadline: confirmationDeadline, remainingMs: remaining, seekId: initialSeekId, commandEpoch: initialCommandEpoch })
  }
}
// 实际CSS画布尺寸单向发给作品；metadata是作品原生尺寸，不能反过来改宿主slot。
function sendViewport() {
  if (!mounted || !ready.value || failed.value) return
  const { width, height } = sceneSize.value
  if (![width, height].every(n => Number.isFinite(n) && n > 0 && n <= 8192)) return
  const inset = stepState.value ? controlInsetBottom.value : null
  const key = `${nonce.value}:${width}:${height}:${inset}`
  if (key === sentViewport) return
  sentViewport = key
  send('viewport', { width, height, ...(inset === null ? {} : { controlInsetBottom: inset }) })
}
function scheduleViewport() {
  clearTimeout(viewportTimer)
  viewportTimer = setTimeout(sendViewport, 80)
}
function measureCanvas() {
  if (!visible.value) return
  // 相机dock由宿主占位，不再作为作品内部遮挡重复扣高；只保留实际叠在画布内的导航。
  const controlHeights = [...(canvas.value?.querySelectorAll?.('.step-nav') || [])].map(el => el.getBoundingClientRect().height)
  controlInsetBottom.value = controlHeights.length ? Math.min(512, Math.ceil(Math.max(0, ...controlHeights) + 8)) : 0
  if (canvas.value) canvasSize.value = { width: canvas.value.clientWidth, height: canvas.value.clientHeight }
  if (sceneViewport.value) {
    const size = { width: sceneViewport.value.clientWidth, height: sceneViewport.value.clientHeight }
    sceneSize.value = size
    // 方向取完整宿主视区；目录/当前步文字占高变化只缩放画布，不能反向触发重挂载。
    const host = layoutViewport.value
    if (host?.clientWidth > 0 && host.clientHeight > 0) {
      hostWidth.value = host.clientWidth
      const layout = host.clientWidth > host.clientHeight ? 'landscape' : 'portrait'
      if (!mountLayout.value) mountLayout.value = layout
      else if (layout !== mountLayout.value) { reset(step.value); return }
    }
  }
  scheduleViewport()
}

function send(cm, fields = {}) {
  // Only the fixed server-owned wrapper receives same-origin permission. Uploaded
  // HTML lives in its separate opaque inner sandbox; neither side exposes its objects.
  diagnostic('send', { cm, ...fields })
  frame.value?.contentWindow?.postMessage({ cm, nonce: nonce.value, ...fields }, window.location.origin)
}
function fail(reason = 'frame-error') {
  presentationAbort?.abort()
  failureCode.value = typeof reason === 'string' ? reason : 'frame-error'
  diagnostic('failure', { reason: failureCode.value })
  loopArmed = false; pendingStep = null; queuedStep = null
  clearTimeout(timer); clearTimeout(pauseTimer); clearTimeout(moveTimer)
  failed.value = true; ready.value = false; playing.value = false
  emit('display-state', { canTheme:false, canAccent:false, theme:'light', accent:0 })
}
function reset(resumeStep = 0) {
  initialStep = Number.isInteger(resumeStep) && resumeStep >= 0 ? resumeStep : 0
  loopArmed = false; pendingStep = null; queuedStep = null; stepSeekConfirmed = false; started = false; initializing.value = true; completedHold.value = false; runActive = false
  clearTimeout(viewportTimer); sentViewport = ''
  send('stop')
  clearTimeout(timer); clearTimeout(pauseTimer); clearTimeout(moveTimer)
  ready.value = false; failed.value = false; failureCode.value = ''; duration.value = 0; time.value = 0; playing.value = false
  emit('display-state', { canTheme:false, canAccent:false, theme:'light', accent:0 })
  suspended = false
  initialCommandEpoch = null; initialSeekId = null; initialResolved = false
  initialProfile = null; initialProfileSeen = false; initialPrepared = false; initialSentAt = null
  loadPresentation()
  metadata.value = null; stepState.value = null; diagnosticSeq = -1; diagnosticCount = 0
  inspectAvailable.value = false; inspectEnabled.value = false
  mountLayout.value = ''; sceneSize.value = { width: 0, height: 0 }
  pauseSync.value = ''; movePending.value = ''; seekTarget = seekDesired = null
  rateStart = 0; rateCount = 0
  const bytes = new Uint8Array(16)
  crypto.getRandomValues(bytes)
  nonce.value = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
  timer = setTimeout(() => fail(ready.value ? (metadata.value ? 'initial-frame-timeout' : 'metadata-timeout') : 'ready-timeout'), 12000)
  nextTick(measureCanvas)
}
function play(from = time.value) {
  if (!visible.value || initializing.value || !metadata.value) return
  const start = stepCount.value ? metadata.value.stepStart : 0
  const end = timing.value.known ? stepState.value.motionEnd : stepCount.value ? metadata.value.stepEnd : duration.value
  if (ready.value && !pauseSync.value && !movePending.value && end > start) send('playRange', { a: completedHold.value || from < start || from >= end - .001 ? start : from, b: end })
}
function beginSeek(t) { seekTarget = t; movePending.value = 'seek'; clearTimeout(moveTimer); moveTimer = setTimeout(() => fail('seek-timeout'), 5000); send('seek', { t }) }
function desiredSeekIsEnd() {
  return timing.value.known && Number.isFinite(seekDesired) && Math.abs(seekDesired - stepState.value.motionEnd) <= 1e-9
}
function flushDesiredSeek() {
  if (desiredSeekIsEnd()) {
    clearTimeout(moveTimer)
    seekTarget = seekDesired = null
    movePending.value = ''
    finishStep(true) // 已由可见页面发起的末端请求，排队后仍使用相同完成语义。
  } else beginSeek(seekDesired)
}
function seek(event) {
  const relative = Number(event.target.value)
  if (!visible.value || !ready.value || busy.value && !movePending.value.startsWith('seek') || !timing.value.known || !Number.isFinite(relative) || relative < 0 || relative > stepLength.value) return
  const t = stepState.value.start + relative
  completedHold.value = false; runActive = false; loopArmed = false
  seekDesired = t
  if (!movePending.value) flushDesiredSeek()
}
function finishStep(continuation = false) {
  if ((!visible.value && continuation !== true) || !ready.value || busy.value || !timing.value.known) return
  loopArmed = false; completedHold.value = false; movePending.value = 'finish'
  diagnostic('finish-request', { target: stepState.value.motionEnd })
  // 不给finish另造时限；完成只由真实seeked+stepState确认。
  send('finishStep')
}
function canvasPointerDown(event) {
  if (event.button !== 0 || event.isPrimary === false || !['dynamic-canvas', 'scene-viewport'].some(name => event.target?.classList?.contains(name))) { pointerStart = null; return }
  pointerStart = { id: event.pointerId, x: event.clientX, y: event.clientY, at: performance.now() }
  try { event.currentTarget?.setPointerCapture?.(event.pointerId) } catch { /* 指针已取消。 */ }
}
function canvasPointerMove(event) {
  if (pointerStart && (event.pointerId !== pointerStart.id || Math.hypot(pointerStart.x - event.clientX, pointerStart.y - event.clientY) > 6)) pointerStart = null
}
function canvasPointerCancel() { pointerStart = null }
function canvasPointerUp(event) {
  const start = pointerStart; pointerStart = null
  try { if (event.currentTarget?.hasPointerCapture?.(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId) } catch { /* 指针已释放。 */ }
  if (!start || start.id !== event.pointerId || event.isPrimary === false || performance.now() - start.at > 500 || Math.hypot(start.x - event.clientX, start.y - event.clientY) > 6) return
  const selection = document.getSelection?.() || window.getSelection?.()
  if (selection && !selection.isCollapsed && String(selection).length) return
  const target = document.elementFromPoint?.(event.clientX, event.clientY) || event.target
  if (['dynamic-canvas', 'scene-viewport'].some(name => target?.classList?.contains(name))) finishStep()
}
function suspend() {
  if (suspended || !ready.value || initializing.value || movePending.value || pauseSync.value) return
  suspended = true
  loopArmed = false; runActive = false
  pauseSync.value = 'waiting-stop'
  pauseTimer = setTimeout(() => fail(pauseSync.value === 'waiting-stop' ? 'pause-stopped-timeout' : 'pause-time-timeout'), 5000)
  send(stepState.value ? 'suspend' : 'stop')
}
function visibilityChanged() { diagnostic('visibility', { visibility: document.visibilityState, focused: document.hasFocus?.() ?? null }) }
function changeStep(index, initial = false) {
  if (!mounted || !visible.value || !ready.value || (!initial && initializing.value) || index < 0 || index >= stepCount.value) return
  if (pauseSync.value) { queuedStep = index; return }
  if (movePending.value || pendingStep !== null) return
  completedHold.value = false; runActive = false
  loopArmed = false; pendingStep = index; stepSeekConfirmed = false
  movePending.value = initial ? 'initial-step' : 'step'
  clearTimeout(moveTimer)
  if (initial) initialSentAt = performance.now()
  send('step', { index })
}
function emitDisplayState() {
  const m = metadata.value
  emit('display-state', { canTheme: !!m?.canTheme && presentation.value?.capabilities.theme !== false, canAccent: !!m?.canAccent && presentation.value?.capabilities.accent !== false, theme: m?.theme || 'light', accent: m?.accent || 0 })
}
function toggleTheme() { if (ready.value && metadata.value?.canTheme) send('theme', { theme: metadata.value.theme === 'dark' ? 'light' : 'dark' }) }
function cycleAccent() { if (ready.value && metadata.value?.canAccent) send('accent', { accent: (metadata.value.accent + 1) % 3 }) }
function replay() {
  if (!ready.value || busy.value) return
  if (stepCount.value) changeStep(step.value)
  else play(0)
}
defineExpose({ toggleTheme, cycleAccent })
function receive(event) {
  if (!mounted || failed.value || !frame.value || event.source !== frame.value.contentWindow || event.origin !== window.location.origin
    || event.data?.nonce !== nonce.value || !(validDynamicMotionMessage(event.data) || validMotionExtra(event.data))) return
  const data = event.data
  if (data.cm === 'jumpSection') { if (props.active && pictureV2.value && props.allowSectionJump && props.mode !== 'plugin') emit('jump-section', data.section); return }
  if (data.cm === 'runtimeProfile') { receiveInitialProfile(data); return }
  if (data.cm === 'diagnostic') {
    if (data.seq <= diagnosticSeq || diagnosticCount >= 2000) return
    diagnosticSeq = data.seq; diagnosticCount += 1
    diagnostic('engine', { ...data, sourceAt: data.at })
    coordinateInitialSeek(data)
    return
  }
  const now = performance.now()
  if (now - rateStart >= 1000) { rateStart = now; rateCount = 0 }
  if (++rateCount > 60) { if (rateCount === 61) diagnostic('drop', { reason: 'message-rate', cm: event.data.cm }); return }
  diagnostic('receive', { cm: data.cm, t: data.t, playing: data.playing, receivedStep: data.step, stepStart: data.stepStart, stepEnd: data.stepEnd, a: data.a, b: data.b })
  if (data.cm === 'failure') { fail('scene-failure'); return }
  if (data.cm === 'inspect') { inspectAvailable.value = data.available && presentation.value?.capabilities.inspect !== false; inspectEnabled.value = data.enabled; if (data.enabled) { runActive = false; playing.value = false } return }
  if (data.cm === 'stepState') {
    if (!matchesMotionStep(data, metadata.value) || pendingStep !== null && data.step !== pendingStep) return
    stepState.value = data
    nextTick(measureCanvas)
    completedHold.value = data.held
    if (data.held) { loopArmed = false; playing.value = false; runActive = false }
    if (movePending.value === 'finish' && data.held && data.holdReason === 'finish' && Math.abs(time.value - data.motionEnd) <= .0001) movePending.value = ''
    diagnostic('step-state', { ...data, actualTime: time.value })
    return
  }
  if (data.cm === 'metadata') {
    if (movePending.value === 'seek-metadata' && data.steps && (seekTarget < data.stepStart || seekTarget > data.stepEnd)) return
    if (pendingStep !== null && data.steps && data.step !== pendingStep) return
    if (movePending.value.startsWith('seek') && metadata.value?.steps && data.step !== metadata.value.step) return
    if (nativeSvgViewport.value && !presentationMatchesMetadata(presentation.value, data)) { fail('presentation-mismatch'); return }
    if (stepState.value && !matchesMotionStep(stepState.value, data)) stepState.value = null
    metadata.value = data; duration.value = data.duration
    emitDisplayState()
    nextTick(measureCanvas)
    if (movePending.value === 'seek-metadata') {
      if (desiredSeekIsEnd() || Math.abs(seekDesired - seekTarget) > 1e-9) { flushDesiredSeek(); return }
      movePending.value = ''; seekTarget = seekDesired = null; clearTimeout(moveTimer)
    }
    startWhenComplete()
  } else if (data.cm === 'ready' || data.cm === 'info') {
    duration.value = data.duration; ready.value = true
    sendViewport()
    startWhenComplete()
  } else if (ready.value) {
    if (data.cm === 'seeked' && movePending.value === 'seek') {
      if (Math.abs(data.t - seekTarget) > .001) return
      time.value = data.t; playing.value = false
      if (stepCount.value) movePending.value = 'seek-metadata'
      else if (desiredSeekIsEnd() || Math.abs(seekDesired - seekTarget) > 1e-9) flushDesiredSeek()
      else { movePending.value = ''; seekTarget = seekDesired = null; clearTimeout(moveTimer) }
      return
    }
    if ((data.cm === 'time' || data.cm === 'seeked') && data.t <= duration.value) {
      if (movePending.value && data.cm === 'time') return
      if (stepCount.value && (data.t < stepStart.value || data.t > metadata.value.stepEnd)) return
      time.value = data.t
      if (movePending.value === 'finish' && data.cm === 'seeked' && stepState.value?.held && stepState.value.holdReason === 'finish' && Math.abs(data.t - stepState.value.motionEnd) <= .0001) movePending.value = ''
      if (!pauseSync.value) playing.value = data.cm === 'time' ? data.playing : false
      if (data.cm === 'time' && pauseSync.value === 'waiting-time' && !data.playing) { pauseSync.value = ''; playing.value = false; clearTimeout(pauseTimer); if (queuedStep !== null) { const next = queuedStep; queuedStep = null; changeStep(next) } }
      if (data.cm === 'seeked' && pendingStep === step.value && data.t === metadata.value?.stepStart) { stepSeekConfirmed = true; completedHold.value = !!stepState.value?.held; pendingStep = null; movePending.value = ''; initializing.value = false; clearTimeout(timer); clearTimeout(moveTimer); loopArmed = true }
    } else if (data.cm === 'playing' && data.a <= data.b && data.b <= duration.value) {
      if (pauseSync.value || movePending.value === 'seek') return
      completedHold.value = false; runActive = true; playing.value = true
      if (stepSeekConfirmed && pendingStep === step.value && data.a === metadata.value?.stepStart) {
        pendingStep = null; loopArmed = true
      }
    }
    else if (data.cm === 'stopped') { playing.value = false; if (pauseSync.value === 'waiting-stop') { pauseSync.value = 'waiting-time'; send('time') } }
  }
}
watch([() => motionEntryRevision(props.entry), () => props.sourceKey], () => reset(), { immediate: true, flush: 'sync' })
watch(visible, active => {
  pointerStart = null
  if (active) {
    suspended = false
    if (failed.value) reset()
    else nextTick(() => { measureCanvas(); startWhenComplete(); if (ready.value && visible.value) send('time') })
  } else suspend()
}, { flush: 'post' })
watch(busy, value => { if (!value && !visible.value) suspend() }, { flush: 'post' })
watch([layoutViewport, canvas, sceneViewport, controlDock], ([host, outer, scene, dock]) => {
  observer?.disconnect()
  if (host) observer?.observe(host)
  if (outer) observer?.observe(outer)
  if (scene) observer?.observe(scene)
  if (dock) observer?.observe(dock)
  nextTick(measureCanvas)
}, { flush: 'post' })
onMounted(() => {
  window.addEventListener('message', receive)
  document.addEventListener('visibilitychange', visibilityChanged)
  poll = setInterval(() => { if (ready.value && visible.value) send('time') }, 500)
  observer = new ResizeObserver(measureCanvas)
  if (layoutViewport.value) observer.observe(layoutViewport.value)
  if (canvas.value) observer.observe(canvas.value)
  if (sceneViewport.value) observer.observe(sceneViewport.value)
  if (controlDock.value) observer.observe(controlDock.value)
  measureCanvas()
})
onBeforeUnmount(() => {
  presentationEpoch++; presentationAbort?.abort()
  mounted = false; loopArmed = false; pendingStep = null
  send('stop'); clearTimeout(viewportTimer); clearTimeout(timer); clearTimeout(pauseTimer); clearTimeout(moveTimer); clearInterval(poll); observer?.disconnect()
  window.removeEventListener('message', receive)
  document.removeEventListener('visibilitychange', visibilityChanged)
})
</script>

<template>
  <section ref="layoutViewport" class="dynamic-motion" :class="{compact, 'shared-copy':sharedCopy, 'single-row-pilot':singleRowPilot}" :data-failure-code="failureCode">
    <div v-if="failed || !validEntry" role="status" class="dynamic-error">
      <p>动画暂时无法播放。请切换到其它顶部页签，再返回动画重新加载；官方解读仍可完整阅读。</p>
    </div>
    <template v-else>
      <div class="motion-content" :class="{'has-supplement':supplementaryCopy}">
      <nav v-if="sharedCopy" class="motion-directory" aria-label="动画步骤目录">
        <select v-if="compact" aria-label="选择动画步骤" :value="step" :disabled="!ready || busy" @change="changeStep(Number($event.target.value))"><option v-for="(item,index) in presentation.steps" :key="item.id" :value="index">{{ index + 1 }}. {{ item.title }}</option></select>
        <template v-else><button v-for="(item,index) in presentation.steps" :key="item.id" :aria-current="index === step ? 'step' : undefined" :class="{current:index === step}" :disabled="!ready || busy" @click="changeStep(index)"><span class="step-number">{{ index + 1 }}</span><span>{{ item.title }}</span></button></template>
      </nav>
      <div ref="canvas" class="dynamic-stage">
        <div class="dynamic-canvas" :style="canvasStyle" @pointerdown="canvasPointerDown" @pointermove="canvasPointerMove" @pointerup="canvasPointerUp" @pointercancel="canvasPointerCancel" @lostpointercapture="canvasPointerCancel"><div ref="sceneViewport" class="scene-viewport" :class="{ 'panzoom-2d': panzoom2d }" aria-label="动画画面" :tabindex="sceneScrollable && !nativeSvgViewport ? 0 : undefined"><div class="scene-surface" :style="surfaceStyle"><iframe v-if="src" :style="frameStyle" :key="nonce" ref="frame" :src="src" sandbox="allow-scripts allow-same-origin" referrerpolicy="no-referrer" :title="`分步动画：${entry.title}`" :aria-busy="!ready || initializing" @error="fail" /></div></div>
        <span v-if="sceneScrollable || nativeSvgViewport && compact" class="scene-scroll-hint">{{ sceneScrollable ? '滑动画面查看完整图示' : '\u00a0' }}</span>
        <div v-if="inspectAvailable && !singleRowPilot" ref="controlDock" class="control-dock" :style="dockStyle" role="group" aria-label="3D浏览操作">
          <div class="inspect-controls">
            <button aria-label="左转" title="左转" :disabled="!inspectEnabled || busy" @click="send('inspectRotate', { dx: -.22, dy: 0 })">左转</button>
            <button aria-label="右转" title="右转" :disabled="!inspectEnabled || busy" @click="send('inspectRotate', { dx: .22, dy: 0 })">右转</button>
            <button aria-label="放大" title="放大" :disabled="!inspectEnabled || busy" @click="send('inspectZoom', { factor: .89 })">放大</button>
            <button aria-label="缩小" title="缩小" :disabled="!inspectEnabled || busy" @click="send('inspectZoom', { factor: 1.12 })">缩小</button>
            <button aria-label="复位" title="复位" :disabled="!inspectEnabled || busy" @click="send('inspectReset')">复位</button>
          </div>
        </div>
        </div>
      </div>
      <details v-if="sharedCopy || supplementaryCopy" class="motion-copy" :class="{'fallback-copy':supplementaryCopy}" aria-label="当前步骤说明" aria-live="polite" :aria-busy="busy" :open="sharedCopy && !compact">
        <summary>{{ supplementaryCopy ? '说明与原文' : '本步说明' }}</summary>
        <template v-if="currentContent"><p v-if="inlineQuote"><span v-if="!inlineQuote.before && !inlineQuote.after" class="quote-label">对应原文</span>{{ inlineQuote.before }}<q title="对应原文">{{ inlineQuote.quote }}</q>{{ inlineQuote.after }}</p><p v-else-if="!quoteRepeatsText">{{ currentContent.text }}</p><blockquote v-if="currentContent.sourceQuote && !inlineQuote"><span class="quote-label">对应原文</span>{{ currentContent.sourceQuote }}</blockquote></template>
        <p v-else>{{ busy ? '正在切换步骤…' : '正在确认当前步骤…' }}</p>
      </details>
      </div>
      <div v-if="singleRowPilot" class="pilot-playback" :class="{'compact-base':compactPilotControls}" aria-label="动画播放与三维查看">
        <button class="pilot-base" aria-label="上一页" :disabled="!ready || busy || !stepCount || step === 0" @click="changeStep(step - 1)">←<span class="pilot-word"> 上一页</span></button>
        <div class="pilot-middle" tabindex="0" role="group" aria-label="步数、重播、进度与三维操作；窄屏可横向滑动">
          <span class="pilot-step" role="status">{{ !ready || initializing ? '…' : compactPilotControls ? `${step + 1}/${stepCount || 1}` : `第 ${step + 1} / ${stepCount || 1} 步` }}</span>
          <button class="pilot-base" aria-label="重播" title="重播" :disabled="!ready || busy" @click="replay"><span class="pilot-symbol">↺</span><span class="pilot-word">重播</span></button>
          <progress aria-label="当前步进度" :max="displayLength || 1" :value="stepProgress"></progress>
          <template v-if="inspectAvailable">
            <button aria-label="左转" title="左转" :disabled="!inspectEnabled || busy" @click="send('inspectRotate',{dx:-.22,dy:0})">↶</button>
            <button aria-label="右转" title="右转" :disabled="!inspectEnabled || busy" @click="send('inspectRotate',{dx:.22,dy:0})">↷</button>
            <button aria-label="向上转" title="向上转" :disabled="!inspectEnabled || busy" @click="send('inspectRotate',{dx:0,dy:-.18})">↑</button>
            <button aria-label="向下转" title="向下转" :disabled="!inspectEnabled || busy" @click="send('inspectRotate',{dx:0,dy:.18})">↓</button>
            <button aria-label="放大" title="放大" :disabled="!inspectEnabled || busy" @click="send('inspectZoom',{factor:.89})">＋</button>
            <button aria-label="缩小" title="缩小" :disabled="!inspectEnabled || busy" @click="send('inspectZoom',{factor:1.12})">−</button>
            <button aria-label="复位" title="复位视角" :disabled="!inspectEnabled || busy" @click="send('inspectReset')">⟲</button>
          </template>
        </div>
        <button class="pilot-base" aria-label="下一页" :disabled="!ready || busy || !stepCount || step + 1 >= stepCount" @click="changeStep(step + 1)"><span class="pilot-word">下一页 </span>→</button>
      </div>
      <div v-else class="playback-row" aria-label="动画播放">
        <button aria-label="上一页" :disabled="!ready || busy || !stepCount || step === 0" @click="changeStep(step - 1)">← <span class="nav-word">上一页</span></button>
        <div class="playback-center"><span role="status">{{ !ready || initializing ? '加载中…' : `第 ${step + 1} / ${stepCount || 1} 步` }}</span>
          <button :disabled="!ready || busy" @click="replay">重播</button>
          <progress aria-label="当前步进度" :max="displayLength || 1" :value="stepProgress" :title="!timing.known ? '真实演示终点未知' : !stepLength ? '本步为静态画面' : '当前步演示进度'"></progress>
        </div>
        <button aria-label="下一页" :disabled="!ready || busy || !stepCount || step + 1 >= stepCount" @click="changeStep(step + 1)"><span class="nav-word">下一页</span> →</button>
      </div>
      <p class="motion-status" role="status" aria-live="polite">{{ completedHold ? '本步已结束，可重播' : inspectEnabled ? '可旋转缩放3D画面' : '' }}</p>
    </template>
  </section>
</template>

<style scoped>
.dynamic-motion{--line:var(--paper-line);--surface:var(--paper-card);--t2:var(--paper-secondary);--t1:var(--paper-text);--blue:var(--paper-link);width:100%;height:100%;display:flex;flex-direction:column;min-width:0;min-height:0}
.motion-content{position:relative;flex:1;min-width:0;min-height:0;display:grid;grid-template-columns:minmax(0,1fr);overflow:hidden}
.shared-copy .motion-content{grid-template-columns:minmax(128px,16%) minmax(0,1fr) minmax(180px,24%)}
.dynamic-stage{min-height:0;min-width:0;width:100%}
.dynamic-canvas,.scene-viewport{width:100%;height:100%;min-width:0;min-height:0}
.dynamic-canvas{position:relative;overflow:hidden}.scene-viewport{position:relative;overflow:auto;overscroll-behavior:contain;scrollbar-width:thin}
.scene-surface{position:relative;overflow:hidden;flex:none}.scene-scroll-hint{flex:none;font-size:11px;text-align:center;color:var(--t2,#536570);line-height:18px}
.scene-viewport.panzoom-2d{overscroll-behavior:auto}
.scene-viewport:focus-visible{outline:2px solid var(--blue,#548d78);outline-offset:-2px}
.dynamic-canvas{display:flex;flex-direction:column;gap:4px}
.scene-viewport{flex:1;height:0}
iframe{position:absolute;left:0;top:0;transform-origin:0 0;border:0;display:block}
.control-dock{position:relative;z-index:2;flex:none;width:max-content;margin:0 auto 4px;display:flex;flex-wrap:wrap;justify-content:center;align-items:center;gap:4px;padding:3px;box-sizing:border-box;border:1px solid #81958c40;border-radius:7px;background:var(--paper-nav, #ffffffbd);color:var(--paper-text, #33443b)}
.control-dock button{width:auto;min-width:42px;min-height:30px;white-space:nowrap;border:1px solid #6d827c50;border-radius:5px;background:var(--paper-nav, #ffffffe0);color:var(--paper-text, #33443b);font:12px/1.2 sans-serif;cursor:pointer;padding:5px 7px;flex-shrink:0}
.control-dock button:disabled{opacity:.4;cursor:default}.inspect-controls{display:contents}
.motion-status{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap;border:0}
.dynamic-error{padding:12px;font-size:.8125rem}
</style>

<style scoped>
.pilot-playback{display:flex;flex:none;align-items:center;justify-content:space-between;gap:4px;min-height:38px;padding:4px 6px;background:var(--ui-card, #fff);color:var(--paper-secondary, #536570);box-sizing:border-box}
.pilot-middle{display:flex;align-items:center;gap:3px;min-width:0;overflow-x:auto;overflow-y:hidden;scrollbar-width:thin;scrollbar-color:var(--paper-soft, #a3b4ac) transparent;overscroll-behavior-x:contain;touch-action:pan-x;white-space:nowrap}
.pilot-playback button{flex:none;width:28px;min-width:28px;height:28px;padding:0;border:1px solid var(--paper-line-strong, #c8d2da);border-radius:6px;background:var(--ui-card, #fff);color:var(--paper-text, #33443b);font:16px/1 sans-serif;cursor:pointer}
.pilot-playback button:disabled{opacity:.4;cursor:default}.pilot-step{flex:none;font:11px/1.2 sans-serif;min-width:22px;text-align:center}
.pilot-middle progress{flex:none;width:70px;height:5px;accent-color:var(--paper-success, #548d78);margin:0 1px}
.pilot-playback .pilot-base{width:auto;padding:5px 9px;font:12px/1.2 sans-serif}.pilot-symbol{display:none}
.compact-base .pilot-base{width:28px;padding:0;font:16px/1 sans-serif}.compact-base .pilot-word{display:none}.compact-base .pilot-symbol{display:inline}
.pilot-middle:focus-visible{outline:2px solid var(--paper-success, #548d78);outline-offset:-2px}
.single-row-pilot .scene-viewport{overflow:hidden}
.compact .pilot-playback{padding:4px;gap:2px}.compact .pilot-middle{gap:1px}
.compact-base .pilot-step{min-width:20px}.compact-base .pilot-middle progress{width:16px}
@media(max-width:350px){.pilot-middle{border-bottom:2px solid var(--paper-line-strong, #c8d2da);padding-bottom:2px;mask-image:linear-gradient(to right,#000 calc(100% - 10px),transparent)}}
</style>

<style scoped>
.playback-row{display:flex;align-items:center;justify-content:space-between;gap:8px;flex:none;padding:5px 8px;min-height:36px;background:var(--ui-card, #fff);color:var(--paper-secondary, #536570);box-sizing:border-box}
.playback-center{display:flex;align-items:center;gap:8px;min-width:0}
.playback-row button{font:12px/1.2 sans-serif;border:1px solid var(--paper-line-strong, #c8d2da);border-radius:6px;background:var(--ui-card, #fff);color:var(--paper-text, #33443b);padding:5px 9px;cursor:pointer;white-space:nowrap}
.playback-row button:disabled{opacity:.4;cursor:default}.playback-center span{font-size:11px;white-space:nowrap}.playback-center progress{width:70px;height:5px;accent-color:var(--paper-success, #548d78)}
@media(max-width:400px){.playback-row{gap:4px;padding:4px}.playback-center{gap:4px}.playback-center progress{width:32px}.playback-row button{padding:5px}.nav-word{display:none}}
</style>

<style scoped>
.motion-directory{display:flex;flex-direction:column;gap:5px;overflow:auto;min-width:0;min-height:0;padding:8px;border-right:1px solid var(--line,#e3e5e7);background:var(--surface,#fff)}
.motion-directory button{display:flex;align-items:flex-start;gap:7px;flex:none;text-align:left;white-space:normal;border:1px solid transparent;border-radius:6px;padding:8px 6px;background:var(--surface,#fff);color:var(--t2,#536570);font-size:12px;line-height:1.55;cursor:pointer;overflow-wrap:anywhere}
.step-number{flex:none;min-width:16px;font-variant-numeric:tabular-nums}
.motion-directory select{width:100%;min-width:0;border:1px solid var(--line,#d9dfdf);border-radius:5px;background:var(--surface,#fff);color:var(--t1,#33443b);padding:7px;font:13px/1.4 sans-serif}
.motion-directory button.current{border-color:var(--blue,#548d78);color:var(--blue,#548d78)}.motion-directory button:disabled{opacity:.55;cursor:default}
.motion-copy{min-height:0;overflow:auto;border-left:1px solid var(--line,#e3e5e7);padding:10px;font-size:13px;line-height:1.7;color:var(--t2,#536570);background:var(--surface,#fff);box-sizing:border-box;overflow-wrap:anywhere}
.motion-copy summary{display:none;cursor:pointer;font-size:12px;color:var(--t1,#33443b)}.motion-copy p{margin:0;white-space:pre-wrap}.motion-copy blockquote{margin:8px 0 0;padding-left:8px;border-left:2px solid #81958c60;white-space:pre-wrap}.quote-label{display:block;font-size:11px;opacity:.7}
.motion-copy q{quotes:none;text-decoration:underline dotted;text-underline-offset:3px}
.compact.shared-copy .motion-content{grid-template-columns:minmax(0,1fr);grid-template-rows:auto minmax(0,1fr) auto}
.compact .motion-directory{border-right:0;border-bottom:1px solid var(--line,#e3e5e7);padding:5px 7px;overflow:visible}
.compact .motion-copy{border-left:0;border-top:1px solid var(--line,#e3e5e7);max-height:min(160px,26vh);padding:6px 9px}
.compact .motion-copy summary{display:list-item;padding:2px 0}.compact .motion-copy[open] summary{margin-bottom:6px}
.has-supplement{padding-top:34px;box-sizing:border-box}
.motion-copy.fallback-copy{position:absolute;right:6px;top:4px;z-index:3;max-width:calc(100% - 12px);max-height:calc(100% - 8px);padding:5px 9px;border:1px solid var(--line,#e3e5e7);border-radius:6px;box-shadow:0 2px 8px var(--paper-shadow, #243a4010)}
.motion-copy.fallback-copy[open]{width:min(320px,calc(100% - 12px));height:auto}
.motion-copy.fallback-copy summary{display:list-item;margin:0}.motion-copy.fallback-copy[open] summary{margin-bottom:7px}
</style>
