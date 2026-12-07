import { reactive, computed } from 'vue'
import { getPublicConfig } from '@/api/config.js'

// 功能开关（reactive 单例）
// - 一次会话只自动拉一次 /config/public 的 features
// - 拉取失败默认全部 false（旧读取）
// - 管理端切换后调 refresh() 重新拉取
const state = reactive({
  loaded: false,
  features: {},
})
let inflight = null

export function refreshFeatureFlags() {
  if (inflight) return inflight
  inflight = getPublicConfig()
    .then((res) => {
      state.features = (res && res.features) || {}
    })
    .catch(() => {
      // 拉取失败保持默认 false（旧读取）
      state.features = {}
    })
    .finally(() => {
      state.loaded = true
      inflight = null
    })
  return inflight
}

function ensureLoaded() {
  if (!state.loaded && !inflight) refreshFeatureFlags()
}

export const knowledgeV2Read = computed(() => !!state.features.knowledge_v2_read)

export const promptV2Shadow = computed(() => !!state.features.prompt_v2_shadow)

export function useFeatureFlags() {
  ensureLoaded()
  return {
    features: computed(() => state.features),
    knowledgeV2Read,
    promptV2Shadow,
    refresh: refreshFeatureFlags,
  }
}
