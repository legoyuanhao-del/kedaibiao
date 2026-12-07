import { get, post, put } from './client.js'

export function listPromptTemplates() {
  return get('/prompt-templates')
}

export function getPromptTemplate(id) {
  return get(`/prompt-templates/${encodeURIComponent(id)}`)
}

export function updatePromptTemplate(id, payload) {
  return put(`/prompt-templates/${encodeURIComponent(id)}`, payload)
}

export function setDefaultTemplate(id) {
  return post(`/prompt-templates/${encodeURIComponent(id)}/set-default`)
}
