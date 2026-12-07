import { get, put } from './client.js'

export function getPublicConfig() {
  return get('/config/public')
}

export function updateFeatures(features) {
  return put('/config/features', features)
}

export function getLlmConfig() {
  return get('/config/llm')
}

export function updateLlmConfig(config) {
  return put('/config/llm', { config })
}

export function getSystemPrompts() {
  return get('/config/system-prompts')
}

export function updateSystemPrompts(prompts) {
  return put('/config/system-prompts', { prompts })
}
