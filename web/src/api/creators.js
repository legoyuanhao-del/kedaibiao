import { get, post, put } from './client.js'

export function updateCreatorTypePreference(creatorKey, videoType) {
  return put(`/creators/${creatorKey}/type-preference`, { video_type: videoType })
}

export function listCreators(params) {
  return get('/creators', params)
}

export function getCreatorHome(creatorKey) {
  return get(`/creators/${creatorKey}/home`)
}

export function getCreatorHomeByMid(mid) {
  return get(`/creators/by-mid/${mid}/home`)
}

export function reclassifyCreator(creatorKey) {
  return post(`/admin/creators/${creatorKey}/reclassify`)
}
