import { videoKey } from '../utils/videoLinks.js'

export async function submitVideoFeedback(video, message, contact) {
  const key = videoKey(video)
  if (!key) throw new Error('未能确认视频 BV 号和分 P，请刷新页面。')

  const response = await fetch('/api/feedback', {
    method: 'POST',
    credentials: 'omit',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ video_key: key, message: message.trim(), contact: contact.trim(), source: 'web' }),
    signal: AbortSignal.timeout(15_000),
  })
  const result = await response.json().catch(() => null)
  if (!response.ok || result?.ok !== true) {
    throw new Error(result?.detail?.message || '留言暂未确认送达，请稍后查看或重试。')
  }
  return result
}
