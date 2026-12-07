// 与共享合同.md一致；旧metadata不添字段，新能力单独声明。
export const MOTION_PHASES = Object.freeze([
  'seek-start', 'timeline-wait', 'timeline-done', 'media-wait', 'media-done',
  'fonts-wait', 'fonts-done', 'buildReady-wait', 'buildReady-done',
  'images-wait', 'images-done', 'raf-wait', 'raf-done', 'seek-resolve',
  'seek-reject', 'command-dispatch', 'command-resolve', 'command-reject', 'command-stale',
])
// 固定观察引擎9141/observer-v1的原等待来源：settled每轮三个15s等待，
// 仅上一轮耗时<=15s才会重入，最后一轮最多45s；另有原5s绘制等待。
// 用于本轮已核无视频作品的首次定位；不是按日志无限续命或媒体包时长承诺。
export const MOTION_INITIAL_PREPARATION_MS = 15000 + 3 * 15000 + 5000
export const MOTION_ENGINE_SOURCE = '9141fecc75dead2c4f6a1cefd8282144eaaecc5d3418ce6f567dbddb573693ab'
const exact = (data, fields) => Object.keys(data).sort().join(',') === ['cm', 'nonce', ...fields].sort().join(',')
const finite = (n, max = 86400) => typeof n === 'number' && Number.isFinite(n) && n >= 0 && n <= max
const integer = (n, max) => Number.isInteger(n) && n >= 0 && n <= max

export function validMotionExtra(data) {
  if (!data || typeof data !== 'object' || Array.isArray(data) || !/^[a-f0-9]{32}$/.test(data.nonce || '')) return false
  if (data.cm === 'jumpSection') return exact(data, ['section']) && typeof data.section === 'string' && data.section.length > 0 && data.section.length <= 60 && data.section === data.section.trim() && !/[\x00-\x1f\x7f]/.test(data.section)
  if (data.cm === 'inspect') return exact(data, ['available', 'enabled']) && typeof data.available === 'boolean' && typeof data.enabled === 'boolean' && (!data.enabled || data.available)
  if (data.cm === 'stepState') {
    return exact(data, ['version', 'step', 'start', 'boundaryEnd', 'motionEnd', 'timeSource', 'held', 'holdReason'])
      && data.version === 1 && integer(data.step, 255) && finite(data.start) && finite(data.boundaryEnd) && data.start <= data.boundaryEnd
      && (data.timeSource === 'unknown' ? data.motionEnd === null : ['authored', 'timeline'].includes(data.timeSource) && finite(data.motionEnd) && data.motionEnd >= data.start && data.motionEnd <= data.boundaryEnd)
      && typeof data.held === 'boolean' && ['none', 'natural', 'finish'].includes(data.holdReason) && data.held === (data.holdReason !== 'none')
  }
  if (data.cm === 'runtimeProfile') {
    return exact(data, ['version', 'commandEpoch', 'seekId', 'profile', 'sourceSha256', 'startedAt', 'settleMs', 'paintMs', 'mediaFree'])
      && data.version === 1 && integer(data.commandEpoch, 1e9) && integer(data.seekId, 1e9) && data.seekId > 0
      && data.profile === 'om-9141-observer-v1' && data.sourceSha256 === MOTION_ENGINE_SOURCE
      && finite(data.startedAt, 1e15) && finite(data.settleMs, 60000) && data.settleMs > 0 && data.paintMs === 5000 && typeof data.mediaFree === 'boolean'
  }
  if (data.cm === 'diagnostic') {
    return exact(data, ['version', 'seq', 'commandEpoch', 'seekId', 'phase', 'at', 'elapsed', 'step', 't', 'outcome'])
      && data.version === 1 && ['seq', 'commandEpoch', 'seekId'].every(key => integer(data[key], 1e9)) && integer(data.step, 255)
      && MOTION_PHASES.includes(data.phase) && ['wait', 'ok', 'error'].includes(data.outcome)
      && finite(data.at, 864e5) && finite(data.elapsed, 864e5) && finite(data.t)
  }
  return data.cm === 'metadata' && exact(data, ['version', 'duration', 'width', 'height', 'steps', 'step', 'stepStart', 'stepEnd', 'canTheme', 'canAccent', 'theme', 'accent'])
    && data.version === 1 && finite(data.duration) && data.duration > 0
    && integer(data.width, 8192) && integer(data.height, 8192) && ((data.width === 0 && data.height === 0) || (data.width > 0 && data.height > 0))
    && integer(data.steps, 256) && integer(data.step, 255) && (data.steps ? data.step < data.steps : data.step === 0)
    && finite(data.stepStart) && finite(data.stepEnd) && data.stepStart <= data.stepEnd && data.stepEnd <= data.duration
    && typeof data.canTheme === 'boolean' && typeof data.canAccent === 'boolean' && ['light', 'dark'].includes(data.theme) && integer(data.accent, 2)
}

export function initialPreparationProfile(data, sentAt, now, timeOrigin) {
  if (!validMotionExtra(data) || data.cm !== 'runtimeProfile' || !data.mediaFree || data.settleMs !== 15000 || !Number.isFinite(timeOrigin)) return null
  const start = data.startedAt - timeOrigin
  if (start < sentAt - 10 || start > now + 10) return null
  // 统一源时钟的绝对起点，不能按迟到消息的接收时刻重新给一段预算。
  const origin = Math.min(start, now)
  return { seekId: data.seekId, start: origin, deadline: origin + 4 * data.settleMs + data.paintMs }
}

export function matchesMotionStep(state, metadata) {
  if (!state || !metadata || state.step !== metadata.step) return false
  const start = metadata.steps ? metadata.stepStart : 0
  const end = metadata.steps ? metadata.stepEnd : metadata.duration
  return state.start === start && state.boundaryEnd === end
}

// 只有实际播放位置达到已知演示终点才满条；停驻/inspect/定位回执不造进度。
export function motionProgress(state, time) {
  if (!state || state.motionEnd === null) return { known: false, length: 0, value: 0 }
  // 消除32.2-28之类二进制尾数；精度到纳秒，不改变原时间线或按停驻补进度。
  const length = Number((state.motionEnd - state.start).toFixed(9))
  return { known: true, length, value: Math.max(0, Math.min(length, Number((time - state.start).toFixed(9)))) }
}
