import { ref, computed } from 'vue'
import { defineStore } from 'pinia'
import { getJob, listJobs } from '@/api/jobs.js'
import { useAuthStore } from '@/stores/auth.js'

const ACTIVE_STATUSES = new Set(['queued', 'running'])
const DONE_STATUSES = new Set(['completed', 'succeeded', 'failed', 'cancelled'])

export const useJobStore = defineStore('jobs', () => {
  const items = ref(new Map())
  const polling = ref(false)
  // 轮询失败只是浏览器暂时看不到任务，不等于后台任务失败；保留这个可恢复错误，
  // 下一轮仍会继续查服务端的真实终态。
  const pollingError = ref('')
  let timer = null
  const auth = useAuthStore()
  const currentUserId = computed(() => auth.user?.id || null)

  const rawJobs = computed(() =>
    Array.from(items.value.values()).sort((a, b) => {
      const byTime = String(b.created_at || '').localeCompare(String(a.created_at || ''))
      return byTime || String(b.id).localeCompare(String(a.id))
    }),
  )
  const jobs = computed(() => {
    const uid = currentUserId.value
    if (!uid) return rawJobs.value
    return rawJobs.value.filter((j) => j.user_id == null || String(j.user_id) === String(uid))
  })
  const activeJobs = computed(() => jobs.value.filter((j) => ACTIVE_STATUSES.has(j.status)))
  const hasRunning = computed(() => activeJobs.value.length > 0)
  const failedJobs = computed(() =>
    jobs.value.filter((j) => j.status === 'failed' || j.status === 'cancelled'),
  )

  function normalizeId(jobId) {
    return String(jobId || '').trim()
  }

  function isActive(status) {
    return ACTIVE_STATUSES.has(status)
  }

  function isDone(status) {
    return DONE_STATUSES.has(status)
  }

  function upsert(job, opts = {}) {
    const id = normalizeId(job.id)
    if (!id) return
    const existing = items.value.get(id) || {}
    const record = {
      ...existing,
      ...job,
      ...opts,
      id,
      video_id: job.video_id || opts.video_id || opts.videoId || existing.video_id,
      // 保留任务所属视频的 bvid，用于详情页隔离"分析中"状态
      target_bvid: job.target_bvid || opts.target_bvid || opts.videoId || existing.target_bvid,
    }
    if (!record.status) record.status = 'queued'
    items.value.set(id, record)
  }

  function startJob(jobId, opts = {}) {
    const id = normalizeId(jobId)
    if (!id) return
    const existing = items.value.get(id)
    if (existing && isActive(existing.status)) {
      // merge options in case caller adds onDone / label
      Object.assign(existing, opts, {
        video_id: opts.video_id || opts.videoId || existing.video_id,
        target_bvid: opts.target_bvid || opts.videoId || existing.target_bvid,
      })
      return
    }
    upsert({ id, status: 'queued' }, opts)
    startPolling()
  }

  function dismissJob(jobId) {
    const id = normalizeId(jobId)
    if (id) items.value.delete(id)
  }

  function clearFinished() {
    for (const [id, job] of items.value) {
      if (isDone(job.status)) items.value.delete(id)
    }
  }

  function startPolling() {
    if (timer) return
    polling.value = true
    timer = setInterval(poll, 2000)
  }

  function stopPolling() {
    if (timer) {
      clearInterval(timer)
      timer = null
    }
    polling.value = false
  }

  async function poll() {
    if (!items.value.size) {
      stopPolling()
      return
    }
    let anyActive = false
    const ids = Array.from(items.value.keys())
    await Promise.all(
      ids.map(async (id) => {
        const rec = items.value.get(id)
        if (!rec || !isActive(rec.status)) return
        anyActive = true
        try {
          const job = await getJob(id)
          Object.assign(rec, job)
          delete rec.poll_error
          delete rec.poll_error_at
          if (job.status === 'completed' || job.status === 'succeeded') {
            if (rec.onDone && !rec._doneCalled) {
              rec._doneCalled = true
              try {
                rec.onDone(job)
              } catch (e) {
                console.error('job onDone error', e)
              }
            }
          } else if (job.status === 'failed' || job.status === 'cancelled' || job.status === 'partial') {
            if (rec.onFailed && !rec._failedCalled) {
              rec._failedCalled = true
              try { rec.onFailed(job) } catch (e) { console.error('job onFailed error', e) }
            }
          }
        } catch (e) {
          // 网络错误、502、超时都不改服务端最后已知状态。只有 getJob 返回
          // status=failed 才会把任务标记成失败。
          const message = e.message || '轮询失败，稍后会自动重试'
          rec.poll_error = message
          rec.poll_error_at = new Date().toISOString()
          pollingError.value = message
        }
      }),
    )
    const pendingError = Array.from(items.value.values()).find((job) => isActive(job.status) && job.poll_error)
    pollingError.value = pendingError?.poll_error || ''
    if (!anyActive || !Array.from(items.value.values()).some((job) => isActive(job.status))) stopPolling()
  }

  async function restore() {
    if (auth.accountsClosed) {
      stopPolling()
      pollingError.value = ''
      return
    }
    try {
      const data = await listJobs(30)
      const arr = Array.isArray(data) ? data : data.items || []
      for (const j of arr) {
        const id = normalizeId(j?.id)
        if (!id) continue
        // 已在任务栏里的记录一律以服务端为准：无论它是活跃还是终态，
        // 都要刷新状态并清掉这次浏览器本地留下的轮询错误。
        const existing = items.value.get(id)
        if (existing) {
          delete existing.poll_error
          delete existing.poll_error_at
          upsert(j)
          continue
        }
        // 初次恢复不把服务端的历史终态全部塞进任务栏；只补回仍需观察的任务。
        if (isActive(j?.status)) upsert(j)
      }
      pollingError.value = ''
      if (Array.from(items.value.values()).some((job) => isActive(job.status))) startPolling()
    } catch (e) {
      pollingError.value = e.message || '恢复任务状态失败，稍后可重试'
      console.error('restore jobs failed', e)
    }
  }

  return {
    items,
    polling,
    pollingError,
    jobs,
    activeJobs,
    failedJobs,
    hasRunning,
    startJob,
    dismissJob,
    clearFinished,
    restore,
  }
})
