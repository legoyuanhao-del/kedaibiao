import { videoKey } from '../utils/videoLinks.js'

export function motionVideoKey(value) {
  const key = videoKey(value) || (/^[1-9]\d*$/.test(String(value)) ? String(value) : '')
  if (!key) throw new Error('无效的视频业务键')
  return encodeURIComponent(key)
}
import { request, get, post } from './client.js'

// Optional reading branch: bounded independently from the article request.
export async function listVideoMotions(videoId, { signal, timeoutMs = 6000 } = {}) {
  const key = motionVideoKey(videoId)
  const controller = new AbortController()
  const abort = () => controller.abort()
  if (signal?.aborted) abort()
  else signal?.addEventListener('abort', abort, { once: true })
  const timer = setTimeout(abort, timeoutMs)
  try {
    return await request(`/videos/${key}/motions`, { method: 'GET', signal: controller.signal })
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', abort)
  }
}

export function getMotionRequest(videoId) {
  return get(`/videos/${motionVideoKey(videoId)}/motion-request`)
}

export function applyMotionRequest(videoId, quoteKey) {
  return post(`/videos/${motionVideoKey(videoId)}/motion-request`, { quote_key: quoteKey })
}
