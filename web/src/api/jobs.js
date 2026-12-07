import { get } from './client.js'

export function listJobs(limit = 50) {
  return get('/me/jobs', { limit })
}

export function getJob(jobId) {
  return get(`/jobs/${jobId}`)
}
