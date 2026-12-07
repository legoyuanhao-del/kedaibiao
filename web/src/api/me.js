import { get, post, put, del } from './client.js'

export function getMyResources() {
  return get('/me/resources')
}

export function updateDisplayPref(displayPref) {
  return put('/me/display-pref', { display_pref: displayPref })
}

export function updateNickname(nickname) {
  return put('/me/nickname', { nickname })
}

export function getMyJobs(limit = 50) {
  return get('/me/jobs', { limit })
}
